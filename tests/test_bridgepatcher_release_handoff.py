"""Tests for .github/scripts/bridgepatcher_release_handoff.py."""

import importlib.util
import pathlib
import sys
import unittest

REPO = pathlib.Path(__file__).resolve().parent.parent
SCRIPT = REPO / ".github" / "scripts" / "bridgepatcher_release_handoff.py"
_spec = importlib.util.spec_from_file_location("bridgepatcher_release_handoff", SCRIPT)
assert _spec is not None and _spec.loader is not None
mod = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = mod
_spec.loader.exec_module(mod)


class BridgePatcherReleaseHandoffTests(unittest.TestCase):
    def test_parse_bp_constants_reads_pinned_versions(self):
        sample = '''
        self.patcher_support_pkg_version: str = "0.0.6"
        self.t2tahoefixup_version: str = "1.2.0"
        self.anglemetalfixup_version: str = "0.1.3"
        self.kepler_fixup_version: str = "0.1.0"
        self.coretrust_anchor_version: str = "0.1.0"
        '''
        parsed = mod.parse_bp_constants(sample)
        self.assertEqual(parsed["PatcherSupportPkg"], "0.0.6")
        self.assertEqual(parsed["T2TahoeFixup"], "1.2.0")
        self.assertEqual(parsed["AngleMetalFixup"], "0.1.3")

    def test_select_latest_stable_release_ignores_prereleases_and_drafts(self):
        t2_comp = next(c for c in mod.COMPONENTS if c.name == "T2TahoeFixup")
        picked = mod.select_latest_stable_release(
            [
                {"tag_name": "v1.2.2-rc.1", "draft": False, "prerelease": True},
                {"tag_name": "v1.2.2", "draft": True, "prerelease": False},
                {"tag_name": "v1.2.1", "draft": False, "prerelease": False, "html_url": "https://example.test/v1.2.1"},
            ],
            t2_comp,
        )
        self.assertIsNotNone(picked)
        self.assertEqual(picked["version"], "1.2.1")
        self.assertTrue(mod.is_newer_version("1.2.1", "1.2.0"))
        self.assertFalse(mod.is_newer_version("1.2.0", "1.2.0"))
        self.assertFalse(mod.is_newer_version("0.1.3", "0.1.3"))

    def test_sync_handoff_issue_opens_and_closes(self):
        calls = []

        def fake_req(method, url, token, payload=None):
            calls.append((method, url, payload))
            if method == "GET":
                return 200, []
            return 201, {"number": 55}

        action = mod.sync_handoff_issue(
            "cook0001/OpenCore-Legacy-Patcher",
            "tok",
            [
                {
                    "component": "PatcherSupportPkg",
                    "source_repo": "cook0001/PatcherSupportPkg",
                    "bp_version": "0.0.6",
                    "version": "0.0.7",
                    "tag": "0.0.7",
                    "url": "https://github.com/cook0001/PatcherSupportPkg/releases/tag/0.0.7",
                    "published_at": "2026-12-29T00:00:00Z",
                    "checksums": "abc123  Universal-Binaries.dmg",
                    "excerpt": "Added KeplerAIRFix",
                }
            ],
            bp_ref="deadbeef1234",
            request_fn=fake_req,
        )
        self.assertEqual(action, "opened #55")
        self.assertIn(mod.HANDOFF_MARKER, calls[-1][2]["body"])


if __name__ == "__main__":
    unittest.main()
