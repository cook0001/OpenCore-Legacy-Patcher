"""
acpi_builder.py: Pure-Python ACPI SSDT (AML) builder for PCIe-bridged Mac Pro GPUs
"""

import re
import struct
from dataclasses import dataclass, field
from typing import Optional


GPU_BRIDGE_SSDT_FILENAME = "SSDT-GPU-BRIDGE.aml"

_NAME_SEG_RE = re.compile(r"^[A-Z_][A-Z0-9_]{0,3}$")
_GENERATED_SEG_RE = re.compile(r"^(?:OBR|OGX)[0-9A-Z]$")
_PCI_ROOT_RE = re.compile(r"^PciRoot\(0x([0-9a-fA-F]+)\)$")
_PCI_HOP_RE = re.compile(r"^Pci\(0x([0-9a-fA-F]+),0x([0-9a-fA-F]+)\)$")
_BASE36 = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"

# Verified Mac Pro DSDT PCIe slot ACPI roots used as fallback when live
# ancestor acpi-path probing is unavailable (e.g. saved hardware dumps).
MACPRO_KNOWN_ACPI_SLOTS: dict[str, dict[str, tuple[str, ...]]] = {
    "MacPro4,1": {
        "PciRoot(0x0)/Pci(0x3,0x0)/Pci(0x0,0x0)": ("_SB", "PCI0", "IOU0", "PXS1"),
        "PciRoot(0x0)/Pci(0x7,0x0)/Pci(0x0,0x0)": ("_SB", "PCI0", "IOU1", "PXS2"),
    },
    "MacPro5,1": {
        "PciRoot(0x0)/Pci(0x3,0x0)/Pci(0x0,0x0)": ("_SB", "PCI0", "IOU0", "PXS1"),
        "PciRoot(0x0)/Pci(0x7,0x0)/Pci(0x0,0x0)": ("_SB", "PCI0", "IOU1", "PXS2"),
    },
    "MacPro6,1": {
        "PciRoot(0x0)/Pci(0x2,0x0)/Pci(0x0,0x0)": ("_SB", "PCI0", "GFXA", "GFX1"),
        "PciRoot(0x0)/Pci(0x3,0x0)/Pci(0x0,0x0)": ("_SB", "PCI0", "GFXB", "GFX2"),
    },
}


def parse_acpi_plane_path(acpi_path: Optional[str]) -> Optional[tuple[str, ...]]:
    """
    Parse an IOKit IOACPIPlane path (e.g. 'IOACPIPlane:/_SB/PCI0@0/IOU0@30000/PXS1@ffff')
    into validated ACPI namespace segments ('_SB', 'PCI0', 'IOU0', 'PXS1').
    """
    if not acpi_path or not isinstance(acpi_path, str):
        return None
    cleaned = acpi_path.strip()
    if cleaned.startswith("IOACPIPlane:"):
        cleaned = cleaned[len("IOACPIPlane:"):]
    cleaned = cleaned.strip("/")
    if not cleaned:
        return None

    segments: list[str] = []
    for raw_part in cleaned.split("/"):
        name = raw_part.split("@", 1)[0].strip().upper()
        if not _NAME_SEG_RE.fullmatch(name):
            return None
        segments.append(name)

    if len(segments) < 2:
        return None
    return tuple(segments)


def parse_pci_path(pci_path: Optional[str]) -> Optional[tuple[int, list[tuple[int, int]]]]:
    """
    Parse an EFI PCI device path string into (root_uid, [(dev, func), ...]).
    """
    if not pci_path or not isinstance(pci_path, str):
        return None
    parts = [p.strip() for p in pci_path.strip().split("/") if p.strip()]
    if len(parts) < 2:
        return None

    root_match = _PCI_ROOT_RE.fullmatch(parts[0])
    if not root_match:
        return None
    root_uid = int(root_match.group(1), 16)

    hops: list[tuple[int, int]] = []
    for part in parts[1:]:
        hop_match = _PCI_HOP_RE.fullmatch(part)
        if not hop_match:
            return None
        dev = int(hop_match.group(1), 16)
        func = int(hop_match.group(2), 16)
        if not (0 <= dev <= 0x1F and 0 <= func <= 0x7):
            return None
        hops.append((dev, func))

    return (root_uid, hops)


def resolve_gpu_bridge_spec(
    model: str,
    device,
) -> Optional[tuple[tuple[str, ...], list[tuple[int, int]]]]:
    """
    Determine whether a Mac Pro GPU requires generated ACPI bridge/endpoint nodes
    in SSDT-GPU-BRIDGE.aml and return (parent_scope_segments, missing_hops).

    Returns None when the device already has a native DSDT acpi-path or when its
    ACPI ancestor cannot be resolved safely.
    """
    parsed_pci = parse_pci_path(getattr(device, "pci_path", None))
    if parsed_pci is None:
        return None
    root_uid, full_hops = parsed_pci

    acpi_path = getattr(device, "acpi_path", None)
    if acpi_path:
        acpi_segs = parse_acpi_plane_path(acpi_path)
        if not acpi_segs:
            return None
        # Boot-2 idempotency: if this GPU's acpi-path was provided by a previously
        # generated SSDT-GPU-BRIDGE.aml (OBR*/OGX* node), recover the native DSDT
        # anchor so rebuilding OpenCore preserves the SSDT.
        gen_idx = next(
            (idx for idx, seg in enumerate(acpi_segs) if _GENERATED_SEG_RE.fullmatch(seg)),
            None,
        )
        if gen_idx is None or gen_idx < 2:
            return None
        num_generated = len(acpi_segs) - gen_idx
        if num_generated <= 0 or len(full_hops) < num_generated:
            return None
        return (acpi_segs[:gen_idx], list(full_hops[-num_generated:]))

    parent_acpi = getattr(device, "acpi_parent_path", None)
    missing_hops = getattr(device, "acpi_missing_hops", None)
    if parent_acpi and missing_hops:
        anchor = parse_acpi_plane_path(parent_acpi)
        if anchor and all(
            isinstance(h, (tuple, list)) and len(h) == 2 and 0 <= h[0] <= 0x1F and 0 <= h[1] <= 0x7
            for h in missing_hops
        ):
            return (anchor, [(int(h[0]), int(h[1])) for h in missing_hops])

    known_slots = MACPRO_KNOWN_ACPI_SLOTS.get(model)
    if not known_slots:
        return None

    best_match: Optional[tuple[int, tuple[str, ...]]] = None
    for slot_pci, slot_acpi in known_slots.items():
        parsed_slot = parse_pci_path(slot_pci)
        if parsed_slot is None:
            continue
        slot_root, slot_hops = parsed_slot
        if slot_root != root_uid:
            continue
        if len(full_hops) > len(slot_hops) and full_hops[:len(slot_hops)] == slot_hops:
            if best_match is None or len(slot_hops) > best_match[0]:
                best_match = (len(slot_hops), slot_acpi)

    if best_match is not None:
        prefix_len, anchor = best_match
        return (anchor, list(full_hops[prefix_len:]))

    return None


def _encode_nameseg(seg: str) -> bytes:
    upper = seg.upper()
    if not _NAME_SEG_RE.fullmatch(upper):
        raise ValueError(f"Invalid ACPI NameSeg: {seg!r}")
    return upper.ljust(4, "_").encode("ascii")


def _encode_namestring(segments: tuple[str, ...]) -> bytes:
    if not segments:
        raise ValueError("ACPI NameString requires at least one segment")
    encoded = [_encode_nameseg(s) for s in segments]
    if len(encoded) == 1:
        return b"\\" + encoded[0]
    if len(encoded) == 2:
        return b"\\\x2e" + encoded[0] + encoded[1]
    if len(encoded) > 255:
        raise ValueError("ACPI NameString exceeds 255 segments")
    return b"\\\x2f" + bytes([len(encoded)]) + b"".join(encoded)


def _encode_pkg_length(payload_len: int) -> bytes:
    if payload_len < 0:
        raise ValueError("Negative AML PkgLength payload")
    if payload_len + 1 <= 0x3F:
        return bytes([payload_len + 1])
    if payload_len + 2 <= 0x0FFF:
        total = payload_len + 2
        return bytes([(1 << 6) | (total & 0x0F), (total >> 4) & 0xFF])
    if payload_len + 3 <= 0x0FFFFF:
        total = payload_len + 3
        return bytes([(2 << 6) | (total & 0x0F), (total >> 4) & 0xFF, (total >> 12) & 0xFF])
    if payload_len + 4 <= 0x0FFFFFFF:
        total = payload_len + 4
        return bytes([
            (3 << 6) | (total & 0x0F),
            (total >> 4) & 0xFF,
            (total >> 12) & 0xFF,
            (total >> 20) & 0xFF,
        ])
    raise ValueError(f"AML PkgLength overflow: {payload_len}")


def _encode_integer(value: int) -> bytes:
    if value < 0 or value > 0xFFFFFFFF:
        raise ValueError(f"ACPI integer out of 32-bit range: {value}")
    if value == 0:
        return b"\x00"
    if value == 1:
        return b"\x01"
    if value <= 0xFF:
        return b"\x0a" + bytes([value])
    if value <= 0xFFFF:
        return b"\x0b" + struct.pack("<H", value)
    return b"\x0c" + struct.pack("<I", value)


def _encode_adr(dev: int, func: int) -> bytes:
    adr = ((dev & 0xFFFF) << 16) | (func & 0xFFFF)
    return b"\x08" + b"_ADR" + _encode_integer(adr)


def _encode_darwin_sta_method() -> bytes:
    """
    Method (_STA, 0, NotSerialized) {
        If (_OSI ("Darwin")) { Return (0x0F) }
        Else { Return (Zero) }
    }
    """
    if_body = b"_OSI" + b"\x0dDarwin\x00" + b"\xa4" + _encode_integer(0x0F)
    if_op = b"\xa0" + _encode_pkg_length(len(if_body)) + if_body

    else_body = b"\xa4\x00"
    else_op = b"\xa1" + _encode_pkg_length(len(else_body)) + else_body

    method_body = b"_STA\x00" + if_op + else_op
    return b"\x14" + _encode_pkg_length(len(method_body)) + method_body


def _encode_device(name: str, body: bytes) -> bytes:
    payload = _encode_nameseg(name) + body
    return b"\x5b\x82" + _encode_pkg_length(len(payload)) + payload


def _encode_scope(scope_segments: tuple[str, ...], body: bytes) -> bytes:
    name_bytes = _encode_namestring(scope_segments)
    payload = name_bytes + body
    return b"\x10" + _encode_pkg_length(len(payload)) + payload


@dataclass
class _BridgeNode:
    adr: tuple[int, int]
    children: dict[tuple[int, int], "_BridgeNode"] = field(default_factory=dict)
    is_gpu: bool = False


def _format_node_name(prefix: str, index: int) -> str:
    if index >= len(_BASE36):
        raise ValueError(f"Exceeded maximum sibling ACPI devices under scope ({index})")
    return f"{prefix}{_BASE36[index]}"


def _encode_bridge_subtree(nodes: dict[tuple[int, int], _BridgeNode], depth: int) -> bytes:
    out = bytearray()
    bridge_idx = 0
    gpu_idx = 0

    for adr in sorted(nodes.keys()):
        node = nodes[adr]
        is_bridge = bool(node.children)
        if is_bridge:
            name = _format_node_name("OBR", bridge_idx)
            bridge_idx += 1
        elif depth == 0:
            name = _format_node_name("OGX", gpu_idx)
            gpu_idx += 1
        else:
            name = _format_node_name("GFX", gpu_idx)
            gpu_idx += 1

        body = bytearray()
        body += _encode_adr(node.adr[0], node.adr[1])
        if depth == 0:
            body += _encode_darwin_sta_method()
        if node.children:
            body += _encode_bridge_subtree(node.children, depth + 1)
        out += _encode_device(name, bytes(body))

    return bytes(out)


def build_gpu_bridge_ssdt(
    entries: list[tuple[tuple[str, ...], list[tuple[int, int]]]],
) -> bytes:
    """
    Build a complete ACPI 2.0 SSDT AML binary declaring missing PCIe bridge and
    GPU device nodes under their native DSDT ancestor scopes.
    """
    if not entries:
        raise ValueError("At least one GPU bridge entry is required")

    scopes: dict[tuple[str, ...], dict[tuple[int, int], _BridgeNode]] = {}
    for scope_segments, hops in entries:
        if len(scope_segments) < 2 or not hops:
            raise ValueError(f"Invalid GPU bridge entry: {scope_segments!r} -> {hops!r}")
        root_children = scopes.setdefault(scope_segments, {})
        current = root_children
        for idx, hop in enumerate(hops):
            dev, func = int(hop[0]), int(hop[1])
            if not (0 <= dev <= 0x1F and 0 <= func <= 0x7):
                raise ValueError(f"Invalid PCI hop address: {hop!r}")
            node = current.get((dev, func))
            if node is None:
                node = _BridgeNode(adr=(dev, func))
                current[(dev, func)] = node
            if idx == len(hops) - 1:
                node.is_gpu = True
            current = node.children

    aml_body = bytearray()
    for scope_segments in sorted(scopes.keys()):
        scope_body = _encode_bridge_subtree(scopes[scope_segments], depth=0)
        aml_body += _encode_scope(scope_segments, scope_body)

    total_length = 36 + len(aml_body)
    header = bytearray(
        struct.pack(
            "<4sIBB6s8sI4sI",
            b"SSDT",
            total_length,
            2,
            0,
            b"DRTNIA",
            b"GPUBRG\x00\x00",
            0x00001000,
            b"OCLP",
            0x00000001,
        )
    )
    table = header + aml_body
    table[9] = (-sum(table)) & 0xFF
    return bytes(table)
