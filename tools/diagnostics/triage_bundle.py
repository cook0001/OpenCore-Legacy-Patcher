#!/usr/bin/env python3
"""Maintainer triage CLI for OpenCore Legacy Patcher diagnostic bundles."""

import argparse
import json
import plistlib
import re
import sys
import zipfile
from pathlib import Path
from typing import Any, Iterator, Optional


TEXT_EXTENSIONS = {
    ".txt",
    ".log",
    ".md",
    ".json",
    ".plist",
    ".panic",
    ".ips",
    ".crash",
    ".diag",
    ".spin",
    ".hang",
    ".gpuRestart",
}

SENSITIVE_CONFIG_KEYS = (
    ("PlatformInfo", "Generic", "SystemSerialNumber"),
    ("PlatformInfo", "Generic", "MLB"),
    ("PlatformInfo", "Generic", "SystemUUID"),
    ("PlatformInfo", "Generic", "ROM"),
    ("PlatformInfo", "SMBIOS", "SystemSerialNumber"),
    ("PlatformInfo", "SMBIOS", "BoardSerialNumber"),
    ("PlatformInfo", "SMBIOS", "SystemUUID"),
)

REDACTION_AUDIT_PATTERNS = [
    ("serial_number", re.compile(r"Serial Number(?: \(system\))?:\s*(?!\[REDACTED\])[A-Z0-9]{8,16}\b")),
    ("hardware_uuid", re.compile(r"(?:Hardware UUID|Provisioning UDID|Platform UUID):\s*(?!\[REDACTED\])[0-9A-Fa-f-]{32,}")),
    ("ioplatform_serial", re.compile(r"<key>IOPlatformSerialNumber</key>\s*<string>(?!\[REDACTED\])[^<]+</string>")),
    ("ioplatform_uuid", re.compile(r"<key>IOPlatformUUID</key>\s*<string>(?!\[REDACTED\])[^<]+</string>")),
    ("mac_address", re.compile(r"\b(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}\b")),
    ("email", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9][A-Za-z0-9-]*\.[A-Za-z0-9.-]*[A-Za-z]{2,}\b")),
    ("user_home_path", re.compile(r"/Users/(?!Shared\b|\[REDACTED\]|Deleted\b)[A-Za-z0-9._-]+")),
]

OCLP_ERROR_RE = re.compile(
    r"(Traceback \(most recent call last\)|\bERROR\b|\bCRITICAL\b|Exception:|Failed to |Cannot patch|not supported|kmutil.*error|bless.*failed)"
)

SYSTEM_SIGNAL_RE = re.compile(
    r"(panic\(cpu|GPU Reset|GPU Hang|watchdog timeout|WindowServer.*\b(?:crash|fault|abort|timeout)\b|Setup Assistant.*\b(?:hang|freeze|crash|error|timeout|stall)\b|AMFI.*\b(?:kill|reject|invalid)\b|Code Signature Invalid|IO80211.*\b(?:fail|error|timeout)\b|kdk.*\b(?:fail|error|missing)\b|Sandbox:.*deny)",
    re.IGNORECASE,
)

TIMESTAMP_PREFIX_RE = re.compile(r"^\[?\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?\]?\s*")

OPENCORE_SIGNAL_RE = re.compile(
    r"(OC:.*(?:Failure|Error|Invalid|Not Found|Halting)|OCS:|Lilu:.*(?:err|fail)|panic)",
    re.IGNORECASE,
)


class BundleReader:
    """Unified read-only view across one or more diagnostic .zip parts or an extracted directory."""

    def __init__(self, sources: list[Path]) -> None:
        self.sources = [Path(s) for s in sources]
        self._zips: list[zipfile.ZipFile] = []
        self._index: dict[str, tuple[str, Any, str, int]] = {}
        self.bundle_root: str = ""
        self._load()

    def _normalize_rel(self, raw_path: str) -> str:
        clean = raw_path.strip("/")
        parts = clean.split("/")
        if len(parts) > 1 and (parts[0].startswith("oclp-diag-") or parts[0].startswith("2018-mac-diag-")):
            if not self.bundle_root:
                self.bundle_root = parts[0]
            return "/".join(parts[1:])
        return clean

    def _load(self) -> None:
        for src in self.sources:
            if not src.exists():
                raise FileNotFoundError(f"Bundle path does not exist: {src}")
            if src.is_dir():
                if not self.bundle_root:
                    self.bundle_root = src.name
                for file_path in sorted(src.rglob("*")):
                    if not file_path.is_file():
                        continue
                    rel = file_path.relative_to(src).as_posix()
                    self._index[rel] = ("dir", file_path, rel, file_path.stat().st_size)
            elif zipfile.is_zipfile(src):
                zf = zipfile.ZipFile(src, "r")
                self._zips.append(zf)
                for info in zf.infolist():
                    if info.is_dir():
                        continue
                    rel = self._normalize_rel(info.filename)
                    if not rel or rel.startswith("__MACOSX/"):
                        continue
                    self._index[rel] = ("zip", zf, info.filename, info.file_size)
            else:
                raise ValueError(f"Unsupported bundle source (expected .zip or directory): {src}")

    def close(self) -> None:
        for zf in self._zips:
            zf.close()
        self._zips.clear()

    def __enter__(self) -> "BundleReader":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def list_files(self, prefix: str = "") -> list[str]:
        if not prefix:
            return sorted(self._index.keys())
        return sorted(k for k in self._index if k.startswith(prefix))

    def file_size(self, rel: str) -> int:
        entry = self._index.get(rel)
        return entry[3] if entry else 0

    def read_bytes(self, rel: str) -> Optional[bytes]:
        entry = self._index.get(rel)
        if not entry:
            return None
        kind, handle, member, _ = entry
        if kind == "dir":
            return handle.read_bytes()
        return handle.read(member)

    def read_text(self, rel: str) -> str:
        raw = self.read_bytes(rel)
        if raw is None:
            return ""
        return raw.decode("utf-8", errors="replace")

    def read_plist(self, rel: str) -> Optional[Any]:
        raw = self.read_bytes(rel)
        if not raw:
            return None
        try:
            return plistlib.loads(raw)
        except Exception:
            return None

    def extract_merged(self, dest_dir: Path) -> Path:
        root_name = self.bundle_root or "oclp-diag-extracted"
        out_root = dest_dir / root_name
        out_root.mkdir(parents=True, exist_ok=True)
        for rel in self.list_files():
            target = (out_root / rel).resolve()
            if out_root.resolve() not in target.parents and target != out_root.resolve():
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            data = self.read_bytes(rel)
            if data is not None:
                target.write_bytes(data)
        return out_root

    def iter_text_files(self) -> Iterator[tuple[str, str]]:
        for rel in self.list_files():
            suffix = Path(rel).suffix
            if suffix in TEXT_EXTENSIONS or rel.endswith("inventory.txt"):
                yield rel, self.read_text(rel)


def _format_pci_id_le(raw: Any) -> str:
    if isinstance(raw, (bytes, bytearray)) and len(raw) >= 2:
        val = int.from_bytes(raw[:2], "little")
        return f"{val:04X}"
    return ""


def _format_pci_class_le(raw: Any) -> str:
    if isinstance(raw, (bytes, bytearray)) and len(raw) >= 3:
        val = int.from_bytes(raw[:3], "little")
        return f"{val:06X}"
    return ""


def _walk_ioreg_nodes(node: Any) -> Iterator[dict[str, Any]]:
    if isinstance(node, list):
        for item in node:
            yield from _walk_ioreg_nodes(item)
    elif isinstance(node, dict):
        yield node
        for child in node.get("IORegistryEntryChildren", []):
            yield from _walk_ioreg_nodes(child)


def _extract_pci_devices(bundle: BundleReader) -> list[dict[str, str]]:
    pci_plist = bundle.read_plist("hardware/ioreg_pci.plist")
    devices: list[dict[str, str]] = []
    seen: set[tuple[str, str, str]] = set()
    if pci_plist is not None:
        for node in _walk_ioreg_nodes(pci_plist):
            vid = _format_pci_id_le(node.get("vendor-id"))
            did = _format_pci_id_le(node.get("device-id"))
            if not vid or not did:
                continue
            cls = _format_pci_class_le(node.get("class-code"))
            name = str(node.get("IORegistryEntryName", ""))
            ioname = str(node.get("IOName", ""))
            # Focus on display (03xxxx), network (02xxxx), audio (04xxxx), storage (01xxxx), USB (0C03xx)
            if not (cls.startswith(("03", "02", "04", "01")) or cls.startswith("0C03")):
                continue
            key = (name, vid, did)
            if key in seen:
                continue
            seen.add(key)
            devices.append(
                {
                    "name": name,
                    "vendor_device": f"{vid}:{did}",
                    "class": cls,
                    "ioname": ioname,
                }
            )
    return devices


def _extract_gpus_from_sp(sp_text: str) -> list[dict[str, str]]:
    gpus: list[dict[str, str]] = []
    in_graphics = False
    current: Optional[dict[str, str]] = None
    for line in sp_text.splitlines():
        if line.startswith("Graphics/Displays:"):
            in_graphics = True
            continue
        if in_graphics and line and not line[0].isspace():
            break
        if not in_graphics:
            continue
        stripped = line.strip()
        if not stripped:
            continue
        if line.startswith("    ") and not line.startswith("      ") and stripped.endswith(":"):
            if current:
                gpus.append(current)
            current = {"name": stripped[:-1]}
            continue
        if current is None:
            continue
        for field_label, key in (
            ("Chipset Model:", "chipset"),
            ("VRAM (Total):", "vram"),
            ("VRAM (Dynamic, Max):", "vram"),
            ("Vendor:", "vendor"),
            ("Device ID:", "device_id"),
            ("Metal Support:", "metal"),
            ("Metal Family:", "metal"),
        ):
            if stripped.startswith(field_label):
                current[key] = stripped.split(":", 1)[1].strip()
    if current:
        gpus.append(current)
    return gpus


def _extract_os_security(text: str) -> dict[str, str]:
    info: dict[str, str] = {}
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("System Integrity Protection status:"):
            info["sip"] = s.split(":", 1)[1].strip()
        elif s.startswith("Authenticated Root status:"):
            info["authenticated_root"] = s.split(":", 1)[1].strip()
        elif s.startswith("FileVault is "):
            info["filevault"] = s
        elif s.startswith("boot-args:"):
            info["boot_args"] = s.split(":", 1)[1].strip()
        elif s.startswith("csr-active-config:"):
            info["csr_active_config"] = s.split(":", 1)[1].strip()
        elif s.startswith("OCLP-Settings:"):
            info["oclp_settings"] = s.split(":", 1)[1].strip()
    return info


def _summarize_efi(bundle: BundleReader) -> list[dict[str, Any]]:
    summaries: list[dict[str, Any]] = []
    efi_dirs: set[str] = set()
    for rel in bundle.list_files("efi/"):
        parts = rel.split("/")
        if len(parts) >= 3:
            efi_dirs.add(parts[1])

    for tag in sorted(efi_dirs):
        prefix = f"efi/{tag}/"
        entry: dict[str, Any] = {"tag": tag, "has_config": False, "opencore_logs": [], "opencore_signals": []}
        cfg = bundle.read_plist(f"{prefix}config.plist")
        if isinstance(cfg, dict):
            entry["has_config"] = True
            generic = cfg.get("PlatformInfo", {}).get("Generic", {})
            security = cfg.get("Misc", {}).get("Security", {})
            nvram_add = cfg.get("NVRAM", {}).get("Add", {})
            apple_nvram = nvram_add.get("7C436110-AB2A-4BBB-A880-FE41995C9F82", {})
            csr_raw = apple_nvram.get("csr-active-config")
            csr_hex = csr_raw.hex() if isinstance(csr_raw, (bytes, bytearray)) else str(csr_raw or "")

            kexts = [
                Path(k.get("BundlePath", "")).name
                for k in cfg.get("Kernel", {}).get("Add", [])
                if isinstance(k, dict) and k.get("Enabled", True)
            ]
            acpis = [
                a.get("Path", "")
                for a in cfg.get("ACPI", {}).get("Add", [])
                if isinstance(a, dict) and a.get("Enabled", True)
            ]
            entry["smbios_product"] = generic.get("SystemProductName", "")
            entry["secure_boot_model"] = security.get("SecureBootModel", "")
            entry["boot_args"] = apple_nvram.get("boot-args", "")
            entry["csr_active_config_hex"] = csr_hex
            entry["enabled_kexts"] = kexts
            entry["enabled_acpi"] = acpis

        for rel in bundle.list_files(prefix):
            name = Path(rel).name
            if name.startswith(("opencore-", "Lilu_")) and name.endswith(".txt"):
                entry["opencore_logs"].append(name)
                for line in bundle.read_text(rel).splitlines():
                    if OPENCORE_SIGNAL_RE.search(line):
                        entry["opencore_signals"].append(line.strip())
                        if len(entry["opencore_signals"]) >= 12:
                            break
        summaries.append(entry)
    return summaries


def _summarize_diagnostic_reports(bundle: BundleReader, prefix: str) -> list[dict[str, str]]:
    reports: list[dict[str, str]] = []
    for rel in bundle.list_files(prefix):
        name = Path(rel).name
        text = bundle.read_text(rel)
        summary = ""
        proc = ""
        first_line = text.splitlines()[0].strip() if text else ""
        if first_line.startswith("{") and first_line.endswith("}"):
            try:
                hdr = json.loads(first_line)
                proc = str(hdr.get("app_name", "") or hdr.get("procName", "") or hdr.get("bug_type", ""))
            except Exception:
                pass
        for line in text.splitlines()[:120]:
            s = line.strip()
            if not proc and s.startswith("Process:"):
                proc = s.split(":", 1)[1].strip()
            if "panic(cpu" in s or '"panicString"' in s or s.startswith("Exception Type:"):
                summary = s[:180]
                break
        reports.append(
            {
                "file": name,
                "process": proc or "unknown",
                "summary": summary or first_line[:140],
            }
        )
    return reports


def _collect_log_signals(bundle: BundleReader) -> dict[str, list[str]]:
    oclp_errors: list[str] = []
    system_signals: list[str] = []
    seen_oclp: set[str] = set()
    seen_sys: set[str] = set()

    for prefix in ("oclp/logs/", "offline_target/oclp_logs/"):
        for rel in bundle.list_files(prefix):
            for line in bundle.read_text(rel).splitlines():
                s = line.strip()
                norm = TIMESTAMP_PREFIX_RE.sub("", s)
                if s and OCLP_ERROR_RE.search(s) and norm not in seen_oclp:
                    seen_oclp.add(norm)
                    oclp_errors.append(f"[{Path(rel).name}] {s[:200]}")
                    if len(oclp_errors) >= 20:
                        break

    sys_files = (
        bundle.list_files("logs/unified_filtered/")
        + [
            "system/dmesg.txt",
            "offline_target/unified_logs/target_boot_kernel.log",
            "offline_target/unified_logs/target_setup_graphics_hid.log",
        ]
    )
    for rel in sys_files:
        text = bundle.read_text(rel)
        if not text:
            continue
        for line in text.splitlines():
            s = line.strip()
            norm = TIMESTAMP_PREFIX_RE.sub("", s)
            if s and SYSTEM_SIGNAL_RE.search(s) and norm not in seen_sys:
                seen_sys.add(norm)
                system_signals.append(f"[{Path(rel).name}] {s[:200]}")
                if len(system_signals) >= 20:
                    break

    return {"oclp_errors": oclp_errors, "system_signals": system_signals}


def audit_redaction(bundle: BundleReader) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []

    for rel in bundle.list_files("efi/"):
        if rel.endswith("config.plist"):
            cfg = bundle.read_plist(rel)
            if isinstance(cfg, dict):
                for key_path in SENSITIVE_CONFIG_KEYS:
                    cur: Any = cfg
                    for part in key_path:
                        if isinstance(cur, dict) and part in cur:
                            cur = cur[part]
                        else:
                            cur = None
                            break
                    if cur not in (None, "", b"", "[REDACTED]"):
                        findings.append(
                            {
                                "file": rel,
                                "rule": "config_plist_key",
                                "detail": ":".join(key_path),
                            }
                        )

    for rel, text in bundle.iter_text_files():
        if rel.startswith("sysdiagnose/"):
            continue
        for rule_name, pattern in REDACTION_AUDIT_PATTERNS:
            for m in pattern.finditer(text):
                # Allow Apple/Dortania documentation links or copyright emails if any
                val = m.group(0)
                if rule_name == "email" and val.lower().endswith(("patchcraft.dev", "example.com")):
                    continue
                findings.append(
                    {
                        "file": rel,
                        "rule": rule_name,
                        "detail": val[:80],
                    }
                )
                if len(findings) >= 50:
                    return findings
    return findings


def build_triage_report(bundle: BundleReader) -> dict[str, Any]:
    manifest_raw = bundle.read_text("manifest.json")
    manifest: dict[str, Any] = {}
    if manifest_raw:
        try:
            manifest = json.loads(manifest_raw)
        except json.JSONDecodeError:
            manifest = {"parse_error": "manifest.json is not valid JSON"}

    sp_text = bundle.read_text("hardware/system_profiler.txt")
    hw_summary = bundle.read_text("hardware/hardware_summary.txt")
    os_sec = _extract_os_security(bundle.read_text("system/os_and_security.txt"))
    root_patch_plist = bundle.read_plist("oclp/root_patch_manifest.plist")
    root_patch_info: dict[str, Any] = {}
    if isinstance(root_patch_plist, dict):
        root_patch_info = {
            "oclp_version": root_patch_plist.get("OpenCore Legacy Patcher", ""),
            "time_patched": root_patch_plist.get("Time Patched", ""),
            "commit_url": root_patch_plist.get("Commit URL", ""),
            "applied_patchsets": sorted(
                k
                for k, v in root_patch_plist.items()
                if isinstance(v, bool) and v
            ),
        }

    kdks: list[str] = []
    oclp_state_text = bundle.read_text("oclp/oclp_state.txt")
    in_kdks = False
    for line in oclp_state_text.splitlines():
        if line.strip() == "=== /Library/Developer/KDKs ===":
            in_kdks = True
            continue
        if in_kdks and line.strip().startswith("==="):
            break
        if in_kdks and ".kdk" in line:
            kdks.append(line.strip().split()[-1])

    screenshots = [
        {"file": Path(rel).name, "bytes": bundle.file_size(rel)}
        for rel in bundle.list_files("screenshots/")
        if not rel.endswith("screenshots_info.txt")
    ]

    offline_info: Optional[dict[str, Any]] = None
    if bundle.list_files("offline_target/"):
        target_info_text = bundle.read_text("offline_target/target_info.txt")
        setup_done: Optional[bool] = None
        if "Present (Setup Assistant completed)" in target_info_text:
            setup_done = True
        elif "MISSING (Setup Assistant" in target_info_text:
            setup_done = False

        offline_unified = [
            {"file": Path(r).name, "bytes": bundle.file_size(r)}
            for r in bundle.list_files("offline_target/unified_logs/")
        ]
        offline_info = {
            "target_info_present": bool(target_info_text),
            "setup_assistant_done": setup_done,
            "oclp_logs": [Path(r).name for r in bundle.list_files("offline_target/oclp_logs/")],
            "diagnostic_reports": _summarize_diagnostic_reports(bundle, "offline_target/diagnostic_reports/"),
            "unified_logs": offline_unified,
        }

    cpu_line = ""
    mem_line = ""
    for line in hw_summary.splitlines():
        if line.startswith("CPU:"):
            cpu_line = line.split(":", 1)[1].strip()
        elif line.startswith("Memory:"):
            mem_line = line.split(":", 1)[1].strip()

    return {
        "bundle_root": bundle.bundle_root,
        "file_count": len(bundle.list_files()),
        "manifest": manifest,
        "hardware": {
            "cpu": cpu_line,
            "memory": mem_line,
            "gpus": _extract_gpus_from_sp(sp_text),
            "pci_devices": _extract_pci_devices(bundle),
        },
        "security": os_sec,
        "root_patches": root_patch_info,
        "kdks": kdks,
        "efis": _summarize_efi(bundle),
        "diagnostic_reports": _summarize_diagnostic_reports(bundle, "logs/diagnostic_reports/"),
        "signals": _collect_log_signals(bundle),
        "screenshots": screenshots,
        "offline_target": offline_info,
    }


def render_text_report(report: dict[str, Any]) -> str:
    manifest = report.get("manifest", {})
    host = manifest.get("host", {})
    env = manifest.get("environment", {})
    issue = manifest.get("issue", {})
    sec = report.get("security", {})
    rp = report.get("root_patches", {})
    hw = report.get("hardware", {})

    lines: list[str] = []
    lines.append(f"Bundle: {report['bundle_root']} ({report['file_count']} files)")
    if manifest.get("captured_utc"):
        lines.append(
            f"Captured: {manifest['captured_utc']} | Collector v{manifest.get('collector_version', '?')} "
            f"| Recovery={env.get('is_recovery')} | Elevated={env.get('elevation_method', 'none')}"
        )
    if issue.get("stage") or issue.get("note"):
        lines.append(f"Issue Stage: {issue.get('stage') or '(none)'}")
        if issue.get("note"):
            lines.append(f"User Note:   {issue['note']}")
    if manifest.get("warnings"):
        lines.append("Warnings:")
        for w in manifest["warnings"]:
            lines.append(f"  - {w}")

    lines.append("")
    lines.append("Host & OS:")
    lines.append(
        f"  Model:   {host.get('real_model', '?')} "
        f"(SMBIOS: {host.get('reported_model', '?')}, OCLP Build: {host.get('build_model', '?')})"
    )
    lines.append(
        f"  macOS:   {host.get('macos_version', '?')} ({host.get('macos_build', '?')}) "
        f"| XNU {host.get('xnu_release', '?')}"
    )
    if hw.get("cpu"):
        lines.append(f"  CPU/RAM: {hw['cpu']} | {hw.get('memory', '?')}")

    lines.append("")
    lines.append("OCLP & Boot Security:")
    lines.append(
        f"  Booted OC/OCLP: {host.get('opencore_nvram_version', '?')} / {host.get('oclp_nvram_version', '?')}"
    )
    if rp:
        patchsets = ", ".join(rp.get("applied_patchsets", [])) or "none listed"
        lines.append(f"  Root Patches:   OCLP {rp.get('oclp_version', '?')} ({rp.get('time_patched', '?')}) -> {patchsets}")
    else:
        lines.append(f"  Root Patches:   {host.get('root_patch_status', 'Not present')}")
    lines.append(
        f"  SIP:            {sec.get('sip', '?')} | AuthRoot: {sec.get('authenticated_root', '?')} "
        f"| FileVault: {sec.get('filevault', '?')}"
    )
    lines.append(f"  boot-args:      {sec.get('boot_args', '(not set)')}")
    lines.append(f"  KDKs:           {', '.join(report.get('kdks', [])) or 'None found'}")

    lines.append("")
    lines.append("Graphics & Key PCI Hardware:")
    gpus = hw.get("gpus", [])
    if gpus:
        for gpu in gpus:
            parts = [gpu.get("chipset") or gpu.get("name", "GPU")]
            if gpu.get("vram"):
                parts.append(gpu["vram"])
            if gpu.get("metal"):
                parts.append(gpu["metal"])
            lines.append("  GPU: " + " | ".join(parts))
    else:
        lines.append("  GPU: (none parsed from system_profiler)")
    for dev in hw.get("pci_devices", [])[:20]:
        lines.append(f"  PCI: {dev['name']} [{dev['vendor_device']}] class={dev['class']} ({dev['ioname']})")

    lines.append("")
    lines.append("EFI / OpenCore Configs:")
    efis = report.get("efis", [])
    if not efis:
        lines.append("  None captured")
    for efi in efis:
        if efi["has_config"]:
            lines.append(
                f"  [{efi['tag']}] SMBIOS={efi.get('smbios_product')} "
                f"SBM={efi.get('secure_boot_model')} csr={efi.get('csr_active_config_hex')}"
            )
            lines.append(f"    boot-args: {efi.get('boot_args') or '(none)'}")
            lines.append(f"    kexts ({len(efi.get('enabled_kexts', []))}): {', '.join(efi.get('enabled_kexts', []))}")
            if efi.get("enabled_acpi"):
                lines.append(f"    acpi: {', '.join(efi['enabled_acpi'])}")
        else:
            lines.append(f"  [{efi['tag']}] logs only: {', '.join(efi.get('opencore_logs', []))}")
        for sig in efi.get("opencore_signals", [])[:5]:
            lines.append(f"    OC log: {sig}")

    lines.append("")
    diags = report.get("diagnostic_reports", [])
    lines.append(f"Panics & Crash Reports ({len(diags)}):")
    for rep in diags[:15]:
        lines.append(f"  - {rep['file']} ({rep['process']}): {rep['summary']}")

    signals = report.get("signals", {})
    if signals.get("oclp_errors"):
        lines.append("")
        lines.append(f"OCLP Log Errors ({len(signals['oclp_errors'])}):")
        for sig in signals["oclp_errors"][:15]:
            lines.append(f"  - {sig}")

    if signals.get("system_signals"):
        lines.append("")
        lines.append(f"System / Kernel / GPU Signals ({len(signals['system_signals'])}):")
        for sig in signals["system_signals"][:15]:
            lines.append(f"  - {sig}")

    if report.get("offline_target"):
        off = report["offline_target"]
        lines.append("")
        setup_str = (
            "done"
            if off.get("setup_assistant_done") is True
            else ("MISSING (.AppleSetupDone absent)" if off.get("setup_assistant_done") is False else "unknown")
        )
        lines.append(
            f"Offline Target Volume: SetupAssistant={setup_str} | "
            f"{len(off['oclp_logs'])} OCLP logs, {len(off['diagnostic_reports'])} diagnostic reports"
        )
        for rep in off.get("diagnostic_reports", [])[:10]:
            lines.append(f"  - {rep['file']} ({rep['process']}): {rep['summary']}")
        for ul in off.get("unified_logs", []):
            lines.append(f"  - unified: {ul['file']} ({ul['bytes'] // 1024} KB)")

    shots = report.get("screenshots", [])
    lines.append("")
    if shots:
        lines.append(f"Screenshots & Attached Photos ({len(shots)}):")
        for s in shots:
            lines.append(f"  - {s['file']} ({s['bytes'] // 1024} KB)")
    else:
        lines.append("Screenshots & Attached Photos: none")

    return "\n".join(lines)


def grep_bundle(bundle: BundleReader, pattern_str: str, ignore_case: bool, max_matches: int) -> list[str]:
    flags = re.IGNORECASE if ignore_case else 0
    pattern = re.compile(pattern_str, flags)
    matches: list[str] = []
    for rel, text in bundle.iter_text_files():
        for lineno, line in enumerate(text.splitlines(), 1):
            if pattern.search(line):
                matches.append(f"{rel}:{lineno}: {line}")
                if len(matches) >= max_matches:
                    return matches
    return matches


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Inspect and triage OpenCore Legacy Patcher diagnostic bundles (.zip or directory)."
    )
    parser.add_argument(
        "paths",
        nargs="+",
        help="One or more oclp-diag-*.zip files (including split parts) or an extracted bundle directory.",
    )
    parser.add_argument("--json", action="store_true", help="Print triage summary as JSON.")
    parser.add_argument("--grep", type=str, default=None, help="Regex search across all text logs in the bundle.")
    parser.add_argument("-i", "--ignore-case", action="store_true", help="Case-insensitive --grep search.")
    parser.add_argument("--max-matches", type=int, default=100, help="Maximum lines returned by --grep (default: 100).")
    parser.add_argument("--extract", type=str, default=None, help="Extract and merge bundle part(s) into directory.")
    parser.add_argument(
        "--check-redaction",
        action="store_true",
        help="Audit bundle for unredacted serials, UUIDs, MACs, emails, or home paths (exits non-zero if found).",
    )

    args = parser.parse_args(argv)

    with BundleReader([Path(p) for p in args.paths]) as bundle:
        if args.extract:
            extracted = bundle.extract_merged(Path(args.extract))
            print(f"Extracted merged bundle to: {extracted}")

        if args.check_redaction:
            findings = audit_redaction(bundle)
            if args.json:
                print(json.dumps({"clean": len(findings) == 0, "findings": findings}, indent=2))
            elif findings:
                print(f"Redaction audit found {len(findings)} potential leak(s):", file=sys.stderr)
                for f in findings:
                    print(f"  - [{f['rule']}] {f['file']}: {f['detail']}", file=sys.stderr)
            else:
                print("Redaction audit passed: no sensitive identifiers detected.")
            return 1 if findings else 0

        if args.grep:
            hits = grep_bundle(bundle, args.grep, args.ignore_case, args.max_matches)
            for hit in hits:
                print(hit)
            return 0 if hits else 1

        report = build_triage_report(bundle)
        if args.json:
            print(json.dumps(report, indent=2))
        else:
            print(render_text_report(report))
        return 0


if __name__ == "__main__":
    sys.exit(main())
