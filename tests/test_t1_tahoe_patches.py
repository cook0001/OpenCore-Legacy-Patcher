import copy
import plistlib
import struct
import tempfile
import types
import unittest
import zipfile
from pathlib import Path

try:
    from tests._linux_stubs import install_linux_stubs_if_needed
except ModuleNotFoundError:
    from _linux_stubs import install_linux_stubs_if_needed


install_linux_stubs_if_needed()

from opencore_legacy_patcher import constants  # noqa: E402
from opencore_legacy_patcher.datasets import os_data  # noqa: E402
from opencore_legacy_patcher.efi_builder import misc  # noqa: E402
from opencore_legacy_patcher.sys_patch.patchsets.base import PatchType  # noqa: E402
from opencore_legacy_patcher.sys_patch.patchsets.hardware.misc import t1_security  # noqa: E402


REPO_ROOT = Path(__file__).resolve().parent.parent

AKS_PATCH_COMMENTS = (
    "Route AppleKeyStore-Tahoe 1.3.0 booted volume (-6) in get_device_state to local SKS",
    "Route AppleKeyStore-Tahoe 1.3.0 booted volume (-6) in get_device_state_gated to local SKS",
    "Route AppleKeyStore-Tahoe 1.3.0 booted volume (-6) in change_lock_state to local SKS",
    "Allow AppleKeyStore-Tahoe 1.3.0 sel 0x0c (unlock_bag) Tahoe 5-scalar input",
    "Allow AppleKeyStore-Tahoe 1.3.0 sel 0x0f (change_secret) Tahoe 12-scalar input",
    "Pad AppleKeyStore-Tahoe 1.3.0 sel 0x39 (remote_peer_get_state) Tahoe DER hook",
    "Pad AppleKeyStore-Tahoe 1.3.0 sel 0x39 (remote_peer_get_state) Tahoe DER helper",
    "Notify lock state change after AppleKeyStore-Tahoe 1.3.0 unlock_the_device",
)
ACM_PATCH_COMMENTS = (
    "Allow AppleCredentialManager 1.0.0 Tahoe param 0x0e (transport encryption version)",
)

REGISTERED_KEYS_CMD = (
    "/usr/bin/defaults write /Library/Preferences/FeatureFlags/Domain/MessageProtection.plist "
    "KyberInTheSEPRegisteredKeys -dict Enabled -bool false"
)
RATCHETING_KEYS_CMD = (
    "/usr/bin/defaults write /Library/Preferences/FeatureFlags/Domain/MessageProtection.plist "
    "KyberInTheSEPRatchetingKeys -dict Enabled -bool false"
)


def _extract_x86_64_slice(raw: bytes) -> bytes:
    if len(raw) >= 8 and struct.unpack(">I", raw[:4])[0] == 0xCAFEBABE:
        nfat = struct.unpack(">I", raw[4:8])[0]
        for i in range(nfat):
            cputype, _, off, size, _ = struct.unpack(">IIIII", raw[8 + i * 20 : 28 + i * 20])
            if cputype == 0x01000007:
                return raw[off : off + size]
        raise AssertionError("No x86_64 slice in fat Mach-O")
    return raw


def _find_masked_matches(blob: bytes, pattern: bytes, mask: bytes) -> list[int]:
    """Return all byte offsets matching OpenCore's DataPatcher masked find."""
    pat_len = len(pattern)
    if pat_len == 0 or len(mask) != pat_len or pat_len > len(blob):
        return []

    masked_pat = bytes(p & m for p, m in zip(pattern, mask))
    best_start, best_len = -1, 0
    cur_start, cur_len = -1, 0
    for idx, m in enumerate(mask):
        if m == 0xFF:
            if cur_start < 0:
                cur_start = idx
            cur_len += 1
            if cur_len > best_len:
                best_start, best_len = cur_start, cur_len
        else:
            cur_start, cur_len = -1, 0

    hits: list[int] = []
    if best_len >= 4:
        anchor = masked_pat[best_start : best_start + best_len]
        pos = 0
        while True:
            found = blob.find(anchor, pos)
            if found < 0:
                break
            start = found - best_start
            if 0 <= start and start + pat_len <= len(blob):
                if all((blob[start + i] & mask[i]) == masked_pat[i] for i in range(pat_len)):
                    hits.append(start)
            pos = found + 1
    else:
        for start in range(len(blob) - pat_len + 1):
            if all((blob[start + i] & mask[i]) == masked_pat[i] for i in range(pat_len)):
                hits.append(start)
    return hits


def _setup_temp_build_tree(tmp: str) -> tuple[constants.Constants, dict]:
    c = constants.Constants()
    c.current_path = Path(tmp)
    c.oc_folder.mkdir(parents=True, exist_ok=True)
    c.acpi_path.mkdir(parents=True, exist_ok=True)
    c.drivers_path.mkdir(parents=True, exist_ok=True)
    c.kexts_path.mkdir(parents=True, exist_ok=True)
    with c.plist_template.open("rb") as f:
        config = copy.deepcopy(plistlib.load(f))
    return c, config


class TestT1TahoeKernelPatches(unittest.TestCase):
    def _verify_kext_patch_group(
        self,
        *,
        version: str,
        expected_version: str,
        zip_path: Path,
        exec_suffix: str,
        identifier: str,
        comments: tuple[str, ...],
        stock_path: Path,
    ) -> None:
        self.assertEqual(version, expected_version)
        self.assertTrue(zip_path.is_file(), f"Missing bundled kext zip: {zip_path}")

        cfg = plistlib.loads((REPO_ROOT / "payloads" / "Config" / "config.plist").read_bytes())
        all_patches = [p for p in cfg["Kernel"]["Patch"] if isinstance(p, dict)]

        with zipfile.ZipFile(zip_path) as zf:
            members = [m for m in zf.namelist() if m.endswith(exec_suffix) and not m.startswith("__MACOSX/")]
            self.assertEqual(len(members), 1, f"Expected single executable ending in {exec_suffix}: {members}")
            patched_bin = bytearray(_extract_x86_64_slice(zf.read(members[0])))

        stock_bin = _extract_x86_64_slice(stock_path.read_bytes()) if stock_path.is_file() else None
        matched_spans: list[tuple[int, int, str]] = []

        for comment in comments:
            matches = [p for p in all_patches if p.get("Comment") == comment]
            self.assertEqual(len(matches), 1, f"Expected exactly 1 config.plist entry for {comment!r}")
            patch = matches[0]
            self.assertIs(patch.get("Enabled"), False)
            self.assertEqual(patch.get("Identifier"), identifier)
            self.assertEqual(patch.get("MinKernel"), "25.0.0")
            self.assertEqual(patch.get("Count"), 1)

            find_bytes = patch["Find"]
            mask_bytes = patch["Mask"]
            repl_bytes = patch["Replace"]
            rmask_bytes = patch["ReplaceMask"]
            self.assertTrue(find_bytes)
            self.assertEqual(
                {len(find_bytes), len(mask_bytes), len(repl_bytes), len(rmask_bytes)},
                {len(find_bytes)},
            )
            self.assertFalse(any((f & ~m) != 0 for f, m in zip(find_bytes, mask_bytes)))
            self.assertFalse(any((r & ~rm) != 0 for r, rm in zip(repl_bytes, rmask_bytes)))

            hits = _find_masked_matches(bytes(patched_bin), find_bytes, mask_bytes)
            self.assertEqual(
                len(hits),
                1,
                f"Expected exactly 1 binary match for {comment!r}, got {[hex(h) for h in hits]}",
            )
            start = hits[0]
            end = start + len(find_bytes)
            for prev_start, prev_end, prev_comment in matched_spans:
                self.assertFalse(
                    start < prev_end and prev_start < end,
                    f"{comment!r} ({hex(start)}..{hex(end - 1)}) overlaps {prev_comment!r}",
                )
            matched_spans.append((start, end, comment))
            for i in range(len(find_bytes)):
                patched_bin[start + i] = (patched_bin[start + i] & ~rmask_bytes[i]) | (repl_bytes[i] & rmask_bytes[i])

            if stock_bin is not None:
                stock_hits = _find_masked_matches(stock_bin, find_bytes, mask_bytes)
                self.assertEqual(stock_hits, [], f"{comment!r} unexpectedly matched stock kext {stock_path}")

    def test_applekeystore_tahoe_1_3_0_patches_match_bundled_binary(self):
        c = constants.Constants()
        self._verify_kext_patch_group(
            version=c.t1_key_store_tahoe_version,
            expected_version="1.3.0",
            zip_path=c.t1_key_store_tahoe_path,
            exec_suffix="/Contents/MacOS/AppleKeyStore",
            identifier="com.apple.driver.AppleKeyStore",
            comments=AKS_PATCH_COMMENTS,
            stock_path=Path("/System/Library/Extensions/AppleKeyStore.kext/Contents/MacOS/AppleKeyStore"),
        )

    def test_applecredentialmanager_1_0_0_patch_matches_bundled_binary(self):
        c = constants.Constants()
        self._verify_kext_patch_group(
            version=c.t1_credential_version,
            expected_version="1.0.0",
            zip_path=c.t1_credential_path,
            exec_suffix="/Contents/MacOS/AppleCredentialManager",
            identifier="com.apple.driver.AppleCredentialManager",
            comments=ACM_PATCH_COMMENTS,
            stock_path=Path("/System/Library/Extensions/AppleCredentialManager.kext/Contents/MacOS/AppleCredentialManager"),
        )

    def test_misc_version_gates_match_constants(self):
        c = constants.Constants()
        misc_src = (REPO_ROOT / "opencore_legacy_patcher" / "efi_builder" / "misc.py").read_text(encoding="utf-8")
        self.assertIn(f't1_key_store_tahoe_version == "{c.t1_key_store_tahoe_version}"', misc_src)
        self.assertIn(f't1_credential_version == "{c.t1_credential_version}"', misc_src)

    def test_t1_models_enable_all_tahoe_aks_and_acm_patches(self):
        expected_comments = set(AKS_PATCH_COMMENTS + ACM_PATCH_COMMENTS)
        for model in ("MacBookPro13,2", "MacBookPro13,3", "MacBookPro14,2", "MacBookPro14,3"):
            with tempfile.TemporaryDirectory() as tmp:
                c, config = _setup_temp_build_tree(tmp)
                c.custom_model = model
                c.computer = types.SimpleNamespace(
                    internal_keyboard_type="",
                    trackpad_type="",
                    pcie_webcam=False,
                )
                misc.BuildMiscellaneous(model, c, config)
                enabled = {
                    p["Comment"]
                    for p in config["Kernel"]["Patch"]
                    if p.get("Comment") in expected_comments and p.get("Enabled") is True
                }
                self.assertEqual(enabled, expected_comments, f"Missing enabled T1 Tahoe patches for {model}")
                enabled_kexts = {k["BundlePath"] for k in config["Kernel"]["Add"] if k.get("Enabled") is True}
                self.assertIn("AppleKeyStore-Tahoe.kext", enabled_kexts)
                self.assertIn("AppleCredentialManager.kext", enabled_kexts)
                self.assertTrue((c.kexts_path / c.t1_key_store_tahoe_path.name).is_file())
                self.assertTrue((c.kexts_path / c.t1_credential_path.name).is_file())

    def test_non_t1_models_leave_tahoe_aks_and_acm_patches_disabled(self):
        t1_comments = set(AKS_PATCH_COMMENTS + ACM_PATCH_COMMENTS)
        for model in ("MacBookPro14,1", "MacPro6,1"):
            with tempfile.TemporaryDirectory() as tmp:
                c, config = _setup_temp_build_tree(tmp)
                c.custom_model = model
                c.computer = types.SimpleNamespace(
                    internal_keyboard_type="",
                    trackpad_type="",
                    pcie_webcam=False,
                )
                misc.BuildMiscellaneous(model, c, config)
                enabled = [
                    p["Comment"]
                    for p in config["Kernel"]["Patch"]
                    if p.get("Comment") in t1_comments and p.get("Enabled") is True
                ]
                self.assertEqual(enabled, [], f"Non-T1 model {model} unexpectedly enabled T1 patches")


class TestT1SecurityPatchset(unittest.TestCase):
    def setUp(self):
        self.fake_constants = types.SimpleNamespace(computer=types.SimpleNamespace(t1_chip=True))

    def test_tahoe_disables_both_kyber_sep_feature_flags(self):
        patchset = t1_security.T1SecurityChip(os_data.os_data.tahoe.value, 7, "25G429", self.fake_constants)
        patches = patchset.patches()["T1 Security Chip"]
        self.assertEqual(
            patches[PatchType.EXECUTE],
            {
                REGISTERED_KEYS_CMD: True,
                RATCHETING_KEYS_CMD: True,
            },
        )

    def test_sequoia_does_not_emit_tahoe_kyber_feature_flags(self):
        patchset = t1_security.T1SecurityChip(os_data.os_data.sequoia.value, 8, "24H326", self.fake_constants)
        patches = patchset.patches()["T1 Security Chip"]
        self.assertNotIn(PatchType.EXECUTE, patches)

    def test_ventura_native_os_returns_empty_patches(self):
        patchset = t1_security.T1SecurityChip(os_data.os_data.ventura.value, 6, "22G120", self.fake_constants)
        self.assertEqual(patchset.patches(), {})


if __name__ == "__main__":
    unittest.main()
