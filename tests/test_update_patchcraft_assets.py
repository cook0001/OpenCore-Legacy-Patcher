"""Tests for .github/scripts/update_patchcraft_assets.py."""

import importlib.util
import io
import pathlib
import sys
import tempfile
import unittest
import zipfile

REPO = pathlib.Path(__file__).resolve().parent.parent
SCRIPT = REPO / ".github" / "scripts" / "update_patchcraft_assets.py"
_spec = importlib.util.spec_from_file_location("update_patchcraft_assets", SCRIPT)
assert _spec is not None and _spec.loader is not None
mod = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = mod
_spec.loader.exec_module(mod)


class UpdatePatchCraftAssetsTests(unittest.TestCase):
    def test_verify_asset_sha256_enforces_sums_and_github_digest(self):
        data = b"hello-kext"
        digest = mod.sha256_bytes(data)
        self.assertEqual(
            mod.verify_asset_sha256("A.zip", data, {"A.zip": digest}, f"sha256:{digest}"),
            digest,
        )
        with self.assertRaises(ValueError):
            mod.verify_asset_sha256("A.zip", data, {"A.zip": "0" * 64})
        with self.assertRaises(ValueError):
            mod.verify_asset_sha256("A.zip", data, {"A.zip": digest}, "sha256:" + "f" * 64)

    def test_repackage_kext_zip_strips_userspace_files_and_rejects_traversal(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("AngleMetalFixup.kext/Contents/Info.plist", "<plist/>")
            zf.writestr("AngleMetalFixup.kext/Contents/MacOS/AngleMetalFixup", b"\xcf\xfa\xed\xfe")
            zf.writestr("libAngleMetalCompat.dylib", b"userspace")
            zf.writestr("LICENSE", "BSD")

        with tempfile.TemporaryDirectory() as td:
            out_zip = pathlib.Path(td) / "AngleMetalFixup-v0.1.4-RELEASE.zip"
            mod.repackage_kext_zip(buf.getvalue(), "AngleMetalFixup.kext", out_zip)
            with zipfile.ZipFile(out_zip, "r") as zout:
                names = zout.namelist()
                self.assertTrue(all(n.startswith("AngleMetalFixup.kext/") for n in names))
                self.assertNotIn("libAngleMetalCompat.dylib", names)

        bad_buf = io.BytesIO()
        with zipfile.ZipFile(bad_buf, "w") as zf:
            zf.writestr("../evil.txt", "nope")
        with tempfile.TemporaryDirectory() as td, self.assertRaises(ValueError):
            mod.repackage_kext_zip(bad_buf.getvalue(), "AngleMetalFixup.kext", pathlib.Path(td) / "x.zip")

    def test_replace_constant_version_updates_target_only(self):
        src = 'self.patcher_support_pkg_version: str = "0.0.7"\nself.kepler_fixup_version: str = "0.1.0"\n'
        updated = mod.replace_constant_version(src, "patcher_support_pkg_version", "0.0.7", "0.0.8")
        self.assertIn('"0.0.8"', updated)
        self.assertIn('"0.1.0"', updated)


if __name__ == "__main__":
    unittest.main()
