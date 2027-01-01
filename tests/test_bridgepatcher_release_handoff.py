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
    def test_parse_bp_constants_reads_pinned_versions_and_aliases(self):
        sample = '''
        # self.airplay_fixup_version: str = "9.9.9"
        self.patcher_support_pkg_version: str = "0.0.7"
        self.t2tahoefixup_version: str = "1.2.0"
        self.anglemetalfixup_version: str = "0.1.3"
        self.kepler_fixup_version: str = "0.1.0"
        self.coretrust_anchor_version: str = "0.1.0"
        self.lilu_version: str = "1.7.3-DTFix"
        self.restrictevents_version: str = "1.1.7"
        self.airplayfixup_version: str = "0.1.0"
        self.setup_assistant_fixup_version: str = "0.1.0"
        '''
        parsed = mod.parse_bp_constants(sample)
        self.assertEqual(parsed["PatcherSupportPkg"], "0.0.7")
        self.assertEqual(parsed["T2TahoeFixup"], "1.2.0")
        self.assertEqual(parsed["AngleMetalFixup"], "0.1.3")
        self.assertEqual(parsed["Lilu"], "1.7.3-DTFix")
        self.assertEqual(parsed["RestrictEvents"], "1.1.7")
        self.assertEqual(parsed["AirPlayFixup"], "0.1.0")
        self.assertEqual(parsed["SetupAssistantFixup"], "0.1.0")

    def test_select_latest_stable_release_ignores_prereleases_drafts_and_retracted(self):
        t2_comp = next(c for c in mod.COMPONENTS if c.name == "T2TahoeFixup")
        picked = mod.select_latest_stable_release(
            [
                {"tag_name": "v1.2.2-rc.1", "draft": False, "prerelease": True},
                {"tag_name": "v1.2.2", "draft": True, "prerelease": False},
                {"tag_name": "v1.2.1", "draft": False, "prerelease": False, "html_url": "https://example.test/v1.2.1"},
                {"tag_name": "v1.2.0", "draft": False, "prerelease": False, "html_url": "https://example.test/v1.2.0"},
                {"tag_name": "v1.1.9", "draft": False, "prerelease": False, "html_url": "https://example.test/v1.1.9"},
            ],
            t2_comp,
        )
        self.assertIsNotNone(picked)
        self.assertEqual(picked["version"], "1.2.0")
        self.assertFalse(mod.is_newer_version(picked["version"], "1.2.0"))

        picked_next = mod.select_latest_stable_release(
            [
                {"tag_name": "v1.1.10", "draft": False, "prerelease": False},
                {"tag_name": "v1.2.2", "draft": False, "prerelease": False},
                {"tag_name": "v1.2.1", "draft": False, "prerelease": False},
                {"tag_name": "v1.2.0", "draft": False, "prerelease": False},
            ],
            t2_comp,
        )
        self.assertIsNotNone(picked_next)
        self.assertEqual(picked_next["version"], "1.2.2")
        self.assertTrue(mod.is_newer_version("1.2.2", "1.2.0"))
        self.assertFalse(mod.is_newer_version("0.1.3", "0.1.3"))

    def test_patchcraft_suffix_releases_for_lilu_and_restrictevents(self):
        lilu_comp = next(c for c in mod.COMPONENTS if c.name == "Lilu")
        self.assertIsNone(
            mod.select_latest_stable_release(
                [{"tag_name": "1.7.3-patchcraft.1-rc.1", "draft": False, "prerelease": True}],
                lilu_comp,
            )
        )
        self.assertFalse(mod.is_stable_release_tag("1.7.3-patchcraft.1-rc.1"))
        self.assertFalse(mod.is_stable_release_tag("1.7.3-patchcraft.0"))
        self.assertTrue(mod.is_stable_release_tag("1.7.3-patchcraft.1"))

        picked = mod.select_latest_stable_release(
            [
                {"tag_name": "1.7.3-patchcraft.1", "draft": False, "prerelease": False},
                {"tag_name": "1.7.3-patchcraft.2", "draft": False, "prerelease": False},
                {"tag_name": "1.7.3", "draft": False, "prerelease": False},
            ],
            lilu_comp,
        )
        self.assertIsNotNone(picked)
        self.assertEqual(picked["version"], "1.7.3-patchcraft.2")
        self.assertTrue(mod.is_newer_version("1.7.3-patchcraft.1", "1.7.3"))
        self.assertTrue(mod.is_newer_version("1.7.3-patchcraft.1", "1.7.3-DTFix"))
        self.assertTrue(mod.is_newer_version("1.7.3-patchcraft.1", "1.7.3-PatchCraft"))
        self.assertTrue(mod.is_newer_version("1.7.3-patchcraft.10", "1.7.3-patchcraft.2"))
        self.assertFalse(mod.is_newer_version("1.7.3-patchcraft.1", "1.7.3-patchcraft.1"))
        self.assertFalse(mod.is_newer_version("1.7.3", "1.7.3-patchcraft.1"))
        self.assertFalse(mod.is_newer_version("1.7.3-patchcraft.1", "1.7.4"))
        self.assertTrue(mod.is_newer_version("1.7.4", "1.7.3-patchcraft.1"))

    def test_new_legacymackexts_and_metal3compat_isolation(self):
        psp_comp = next(c for c in mod.COMPONENTS if c.name == "PatcherSupportPkg")
        psp_picked = mod.select_latest_stable_release(
            [
                {"tag_name": "Metal3Compat-v0.1.0", "draft": False, "prerelease": False},
                {"tag_name": "Metal3Compat-v0.1.0-rc.1", "draft": False, "prerelease": True},
                {"tag_name": "0.0.7", "draft": False, "prerelease": False},
            ],
            psp_comp,
        )
        self.assertIsNotNone(psp_picked)
        self.assertEqual(psp_picked["version"], "0.0.7")

        airplay_comp = next(c for c in mod.COMPONENTS if c.name == "AirPlayFixup")
        setup_comp = next(c for c in mod.COMPONENTS if c.name == "SetupAssistantFixup")
        releases = [
            {"tag_name": "AirPlayFixup-v0.1.0-rc.2", "draft": False, "prerelease": True},
            {"tag_name": "SetupAssistantFixup-v0.1.0-rc.1", "draft": False, "prerelease": True},
            {"tag_name": "AngleMetalFixup-v0.1.3", "draft": False, "prerelease": False},
        ]
        self.assertIsNone(mod.select_latest_stable_release(releases, airplay_comp))
        self.assertIsNone(mod.select_latest_stable_release(releases, setup_comp))

        releases_stable = [
            {"tag_name": "AirPlayFixup-v0.1.0", "draft": False, "prerelease": False},
            {"tag_name": "SetupAssistantFixup-v0.1.0", "draft": False, "prerelease": False},
        ]
        self.assertEqual(mod.select_latest_stable_release(releases_stable, airplay_comp)["version"], "0.1.0")
        self.assertEqual(mod.select_latest_stable_release(releases_stable, setup_comp)["version"], "0.1.0")
        self.assertTrue(mod.is_newer_version("0.1.0", None))

    def test_sync_handoff_issue_opens_quotes_safely_and_closes(self):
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
        body = calls[-1][2]["body"]
        self.assertIn(mod.HANDOFF_MARKER, body)
        self.assertIn("--body 'New stable release available:", body)

        close_calls = []

        def fake_close_req(method, url, token, payload=None):
            close_calls.append((method, url, payload))
            if method == "GET":
                return 200, [{"number": 55, "body": mod.HANDOFF_MARKER}]
            return 200, {"number": 55}

        close_action = mod.sync_handoff_issue(
            "cook0001/OpenCore-Legacy-Patcher",
            "tok",
            [],
            bp_ref="deadbeef1234",
            request_fn=fake_close_req,
        )
        self.assertEqual(close_action, "closed #55")
        self.assertEqual(close_calls[-1][0], "PATCH")
        self.assertEqual(close_calls[-1][2], {"state": "closed"})


if __name__ == "__main__":
    unittest.main()
