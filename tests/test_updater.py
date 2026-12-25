import importlib.machinery
import importlib.util
import plistlib
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import requests
from packaging import version

try:
    from tests._linux_stubs import install_linux_stubs_if_needed, install_wx_stubs_if_needed
except ModuleNotFoundError:
    from _linux_stubs import install_linux_stubs_if_needed, install_wx_stubs_if_needed

install_linux_stubs_if_needed()
install_wx_stubs_if_needed()

from opencore_legacy_patcher import constants
from opencore_legacy_patcher.support import global_settings, updates
from opencore_legacy_patcher.sys_patch.auto_patcher import start as auto_patch_start
from opencore_legacy_patcher.sys_patch.patchsets import HardwarePatchsetValidation
from opencore_legacy_patcher.wx_gui import gui_main_menu, gui_support, gui_update


def _make_constants(patcher_version: str = "3.0.0", ocpbp: bool = False) -> constants.Constants:
    c = constants.Constants()
    c.patcher_version = patcher_version
    c.commit_info = (f"refs/tags/{patcher_version}", "2026-11-18", "")
    c.ocpbp_bundled_build = ocpbp
    c.computer = types.SimpleNamespace(real_model="MacBookPro11,1", build_model=None, oclp_version=patcher_version)
    return c


class CheckBinaryUpdatesTests(unittest.TestCase):
    def test_single_get_and_changelog_extraction(self) -> None:
        c = _make_constants()
        payload = {
            "tag_name": "3.1.0",
            "body": "## Release Notes\n- Fixed updater\n\n## Asset Information\nSHA256: abc",
            "assets": [
                {
                    "name": "OpenCore-Patcher.pkg",
                    "browser_download_url": "https://example.com/OpenCore-Patcher.pkg",
                }
            ],
        }
        resp = mock.MagicMock()
        resp.status_code = 200
        resp.json.return_value = payload

        with mock.patch.object(updates.network_handler.NetworkUtilities, "verify_network_connection", side_effect=AssertionError("should not be called")), \
             mock.patch.object(updates.network_handler.NetworkUtilities, "get", return_value=resp) as mock_get:
            checker = updates.CheckBinaryUpdates(c)
            details = checker.check_binary_updates()

        self.assertIsNotNone(details)
        self.assertEqual(details["Version"], version.parse("3.1.0"))
        self.assertEqual(details["Changelog"], "## Release Notes\n- Fixed updater")
        self.assertIsNone(checker.last_error)
        mock_get.assert_called_once_with(
            c.updates_proxy_latest_api,
            headers={"Accept": "application/vnd.github+json", "User-Agent": "OpenCore-Legacy-Patcher/3.0.0"},
        )

    def test_handles_empty_response_invalid_json_and_http_errors(self) -> None:
        c = _make_constants()

        with mock.patch.object(updates.network_handler.NetworkUtilities, "get", return_value=requests.Response()):
            checker = updates.CheckBinaryUpdates(c)
            self.assertIsNone(checker.check_binary_updates())
            self.assertIsNotNone(checker.last_error)

        bad_http = mock.MagicMock(status_code=403)
        with mock.patch.object(updates.network_handler.NetworkUtilities, "get", return_value=bad_http):
            checker = updates.CheckBinaryUpdates(c)
            self.assertIsNone(checker.check_binary_updates())
            self.assertEqual(checker.last_error, "HTTP 403")

        bad_json = mock.MagicMock(status_code=200)
        bad_json.json.side_effect = ValueError("not json")
        with mock.patch.object(updates.network_handler.NetworkUtilities, "get", return_value=bad_json):
            checker = updates.CheckBinaryUpdates(c)
            self.assertIsNone(checker.check_binary_updates())
            self.assertIn("not json", checker.last_error)

    def test_up_to_date_has_no_error_and_force_refreshes_cache(self) -> None:
        c = _make_constants("3.1.0")
        resp_same = mock.MagicMock(status_code=200)
        resp_same.json.return_value = {"tag_name": "3.1.0", "assets": []}

        with mock.patch.object(updates.network_handler.NetworkUtilities, "get", return_value=resp_same):
            checker = updates.CheckBinaryUpdates(c)
            self.assertIsNone(checker.check_binary_updates())
            self.assertIsNone(checker.last_error)

        c2 = _make_constants("3.0.0")
        resp_v1 = mock.MagicMock(status_code=200)
        resp_v1.json.return_value = {
            "tag_name": "3.1.0",
            "assets": [{"name": "OpenCore-Patcher.pkg", "browser_download_url": "https://example.com/3.1.0.pkg"}],
        }
        resp_v2 = mock.MagicMock(status_code=200)
        resp_v2.json.return_value = {
            "tag_name": "3.2.0",
            "assets": [{"name": "OpenCore-Patcher.pkg", "browser_download_url": "https://example.com/3.2.0.pkg"}],
        }
        checker2 = updates.CheckBinaryUpdates(c2)
        with mock.patch.object(updates.network_handler.NetworkUtilities, "get", side_effect=[resp_v1, resp_v2]) as mock_get:
            first = checker2.check_binary_updates()
            cached = checker2.check_binary_updates()
            forced = checker2.check_binary_updates(force=True)

        self.assertEqual(first["Version"], version.parse("3.1.0"))
        self.assertEqual(cached["Version"], version.parse("3.1.0"))
        self.assertEqual(forced["Version"], version.parse("3.2.0"))
        self.assertEqual(mock_get.call_count, 2)

    def test_commit_info_none_is_safe(self) -> None:
        c = _make_constants("3.0.0")
        c.commit_info = (None, None, None)
        checker = updates.CheckBinaryUpdates(c)
        self.assertTrue(checker.check_if_newer("3.0.0"))

    def test_update_policy_helpers(self) -> None:
        c = _make_constants()
        with tempfile.TemporaryDirectory() as tmp:
            settings = global_settings.GlobalEnviromentSettings(global_settings_folder=tmp)
            self.assertTrue(updates.CheckBinaryUpdates.should_auto_check(c, settings=settings))

            settings.write_property("IgnoreAppUpdates", True)
            self.assertFalse(updates.CheckBinaryUpdates.should_auto_check(c, settings=settings))

            settings.write_property("IgnoreAppUpdates", False)
            c.patcher_version = "custom-dev"
            self.assertFalse(updates.CheckBinaryUpdates.should_auto_check(c, settings=settings))

            updates.CheckBinaryUpdates.skip_version(version.parse("3.1.0"), settings=settings)
            self.assertTrue(updates.CheckBinaryUpdates.is_version_skipped("3.1.0", settings=settings))
            self.assertFalse(updates.CheckBinaryUpdates.is_version_skipped("3.2.0", settings=settings))

            updates.CheckBinaryUpdates.clear_skipped_version(settings=settings)
            self.assertFalse(updates.CheckBinaryUpdates.is_version_skipped("3.1.0", settings=settings))

    def test_patchcraft_release_tag_parsing_ordering_and_test_filtering(self) -> None:
        ordered = [
            "2.5.1",
            "3.0.0-rc.5",
            "3.0.0",
            "3.0.0-rc.5-patchcraft.1",
            "3.0.0-rc.5-patchcraft.1-ocpbp.1",
            "3.0.0-rc.5-patchcraft.6-ocpbp.1",
            "3.0.0-patchcraft.7",
            "3.0.0-patchcraft.8",
            "3.0.1",
            "3.1.0",
        ]
        parsed = [updates.parse_release_version(tag) for tag in ordered]
        self.assertTrue(all(key is not None for key in parsed))
        for earlier, later in zip(parsed, parsed[1:]):
            self.assertLess(earlier, later)

        self.assertTrue(updates.is_test_release_tag("3.0.0-angle-test.3"))
        self.assertTrue(updates.is_test_release_tag("3.0.0-rc.5-patchcraft.6-ocpbp.1-angle-test.2"))
        self.assertFalse(updates.is_test_release_tag("3.0.0-patchcraft.7"))
        self.assertIsNone(updates.parse_release_version("3.0.0-angle-test.3"))
        self.assertIsNotNone(updates.parse_release_version("3.0.0-angle-test.3", allow_test_tag=True))

    def test_prerelease_fallback_upgrades_legacy_tag_to_simplified_patchcraft_and_skips_test_tags(self) -> None:
        latest_404 = mock.MagicMock(status_code=404)
        releases_ok = mock.MagicMock(status_code=200)
        releases_ok.json.return_value = [
            {
                "tag_name": "3.0.0-angle-test.3",
                "draft": False,
                "prerelease": True,
                "body": "Experimental ANGLE build",
                "assets": [
                    {"name": "OpenCore-Patcher.pkg", "browser_download_url": "https://example.com/angle.pkg"},
                    {"name": "OpenCore-Patcher-OCPBP.pkg", "browser_download_url": "https://example.com/angle-ocpbp.pkg"},
                ],
            },
            {
                "tag_name": "3.0.0-patchcraft.8",
                "draft": True,
                "prerelease": True,
                "assets": [{"name": "OpenCore-Patcher.pkg", "browser_download_url": "https://example.com/draft.pkg"}],
            },
            {
                "tag_name": "3.0.0-patchcraft.7",
                "draft": False,
                "prerelease": True,
                "body": "## Highlights\n- Simplified release tags\n\n## Asset Information\nSHA256: xyz",
                "assets": [
                    {"name": "OpenCore-Patcher.pkg", "browser_download_url": "https://example.com/pc7.pkg"},
                    {"name": "OpenCore-Patcher-OCPBP.pkg", "browser_download_url": "https://example.com/pc7-ocpbp.pkg"},
                ],
            },
            {
                "tag_name": "3.0.0-rc.5-patchcraft.6-ocpbp.1",
                "draft": False,
                "prerelease": True,
                "assets": [
                    {"name": "OpenCore-Patcher.pkg", "browser_download_url": "https://example.com/pc6.pkg"},
                    {"name": "OpenCore-Patcher-OCPBP.pkg", "browser_download_url": "https://example.com/pc6-ocpbp.pkg"},
                ],
            },
        ]

        # Legacy fork tag upgrades to 3.0.0-patchcraft.7 and OCPBP picks OCPBP asset without -ocpbp in tag
        c_old = _make_constants("3.0.0", ocpbp=True)
        c_old.commit_info = ("refs/tags/3.0.0-rc.5-patchcraft.6-ocpbp.1", "2026-12-13", "")
        with mock.patch.object(updates.network_handler.NetworkUtilities, "get", side_effect=[latest_404, releases_ok]):
            checker = updates.CheckBinaryUpdates(c_old)
            details = checker.check_binary_updates()

        self.assertIsNotNone(details)
        self.assertEqual(details["Name"], "OpenCore-Patcher-OCPBP.pkg")
        self.assertEqual(details["Version"], "3.0.0-patchcraft.7")
        self.assertEqual(details["Link"], "https://example.com/pc7-ocpbp.pkg")
        self.assertEqual(
            details["Github Link"],
            f"{c_old.repo_link}/releases/tag/3.0.0-patchcraft.7",
        )
        self.assertEqual(details["Changelog"], "## Highlights\n- Simplified release tags")
        self.assertIsNone(checker.last_error)

        # Already on 3.0.0-patchcraft.7 -> up to date (ignores 3.0.0-angle-test.3)
        c_cur = _make_constants("3.0.0")
        c_cur.commit_info = ("refs/tags/3.0.0-patchcraft.7", "2026-12-16", "")
        with mock.patch.object(updates.network_handler.NetworkUtilities, "get", side_effect=[latest_404, releases_ok]):
            checker_cur = updates.CheckBinaryUpdates(c_cur)
            self.assertIsNone(checker_cur.check_binary_updates())
            self.assertIsNone(checker_cur.last_error)

        # Local experimental -test build is not downgraded to same-base 3.0.0-patchcraft.7,
        # but is notified if a higher base release (3.1.0) ships.
        c_test = _make_constants("3.0.0")
        c_test.commit_info = ("refs/tags/3.0.0-angle-test.3", "2026-12-16", "")
        with mock.patch.object(updates.network_handler.NetworkUtilities, "get", side_effect=[latest_404, releases_ok]):
            checker_test = updates.CheckBinaryUpdates(c_test)
            self.assertIsNone(checker_test.check_binary_updates())
            self.assertIsNone(checker_test.last_error)
            self.assertTrue(checker_test.check_if_newer("3.1.0"))
            self.assertFalse(checker_test.check_if_newer("3.0.0-patchcraft.7"))

    def test_bare_patchcraft_tag_and_pr_branch_do_not_self_update_or_downgrade(self) -> None:
        release_pc9 = {
            "tag_name": "3.0.0-patchcraft.9",
            "published_at": "2026-12-23T04:48:37Z",
            "target_commitish": "d33b108cedf49da158b3baf7db7ef9e7d672ea48",
            "assets": [{"name": "OpenCore-Patcher.pkg", "browser_download_url": "https://example.com/pc9.pkg"}],
        }
        release_pc10 = {
            "tag_name": "3.0.0-patchcraft.10",
            "published_at": "2026-12-24T04:48:37Z",
            "assets": [{"name": "OpenCore-Patcher.pkg", "browser_download_url": "https://example.com/pc10.pkg"}],
        }
        release_310 = {
            "tag_name": "3.1.0",
            "published_at": "2027-01-01T00:00:00Z",
            "assets": [{"name": "OpenCore-Patcher.pkg", "browser_download_url": "https://example.com/310.pkg"}],
        }

        # Bare PatchCraft tag (missing refs/tags/ prefix) suppresses self-update, upgrades to pc10
        c_bare = _make_constants("3.0.0")
        c_bare.commit_info = ("3.0.0-patchcraft.9", "2026-12-23T04:00:00Z", "")
        resp_pc9 = mock.MagicMock(status_code=200)
        resp_pc9.json.return_value = release_pc9
        with mock.patch.object(updates.network_handler.NetworkUtilities, "get", return_value=resp_pc9):
            checker_bare = updates.CheckBinaryUpdates(c_bare)
            self.assertEqual(checker_bare.local_version, "3.0.0-patchcraft.9")
            self.assertFalse(checker_bare.check_if_newer("3.0.0-patchcraft.9"))
            self.assertTrue(checker_bare.check_if_newer("3.0.0-patchcraft.10"))
            self.assertIsNone(checker_bare.check_binary_updates())

        resp_pc10 = mock.MagicMock(status_code=200)
        resp_pc10.json.return_value = release_pc10
        with mock.patch.object(updates.network_handler.NetworkUtilities, "get", return_value=resp_pc10):
            checker_bare_up = updates.CheckBinaryUpdates(c_bare)
            details = checker_bare_up.check_binary_updates()
            self.assertIsNotNone(details)
            self.assertEqual(details["Version"], "3.0.0-patchcraft.10")

        # Bare PatchCraft tag with Commit Date >= newer release published_at still upgrades
        c_bare_late = _make_constants("3.0.0")
        c_bare_late.commit_info = ("3.0.0-patchcraft.9", "2026-12-25T00:00:00Z", "")
        with mock.patch.object(updates.network_handler.NetworkUtilities, "get", return_value=resp_pc10):
            details = updates.CheckBinaryUpdates(c_bare_late).check_binary_updates()
            self.assertIsNotNone(details)
            self.assertEqual(details["Version"], "3.0.0-patchcraft.10")

        # PR build (refs/pull/9/merge) is not downgraded to same-base 3.0.0-patchcraft.9,
        # but is notified for higher base release 3.1.0.
        c_pr = _make_constants("3.0.0")
        c_pr.commit_info = (
            "refs/pull/9/merge",
            "2026-12-23 11:27:06 +0000",
            "https://github.com/cook0001/OpenCore-Legacy-Patcher/commit/39c0fdd4ddbf915a549354b46bcf70fbc02fc70a",
        )
        with mock.patch.object(updates.network_handler.NetworkUtilities, "get", return_value=resp_pc9):
            checker_pr = updates.CheckBinaryUpdates(c_pr)
            self.assertIsNone(checker_pr.check_binary_updates())
            self.assertFalse(checker_pr.check_if_newer("3.0.0-patchcraft.9"))
            self.assertTrue(checker_pr.check_if_newer("3.1.0"))

        resp_310 = mock.MagicMock(status_code=200)
        resp_310.json.return_value = release_310
        with mock.patch.object(updates.network_handler.NetworkUtilities, "get", return_value=resp_310):
            checker_pr_up = updates.CheckBinaryUpdates(c_pr)
            self.assertEqual(checker_pr_up.check_binary_updates()["Version"], version.parse("3.1.0"))

    def test_untagged_main_build_commit_date_and_sha_suppression(self) -> None:
        release_pc9 = {
            "tag_name": "3.0.0-patchcraft.9",
            "published_at": "2026-12-23T04:48:37Z",
            "target_commitish": "d33b108cedf49da158b3baf7db7ef9e7d672ea48",
            "assets": [{"name": "OpenCore-Patcher.pkg", "browser_download_url": "https://example.com/pc9.pkg"}],
        }
        release_310 = {
            "tag_name": "3.1.0",
            "published_at": "2026-12-20T00:00:00Z",
            "assets": [{"name": "OpenCore-Patcher.pkg", "browser_download_url": "https://example.com/310.pkg"}],
        }
        resp_pc9 = mock.MagicMock(status_code=200)
        resp_pc9.json.return_value = release_pc9
        resp_310 = mock.MagicMock(status_code=200)
        resp_310.json.return_value = release_310

        # Newer untagged main commit -> skip older same-base release
        c_newer = _make_constants("3.0.0")
        c_newer.commit_info = (
            "main",
            "2026-12-23T11:10:38Z",
            "https://github.com/cook0001/OpenCore-Legacy-Patcher/commit/41b40c4830000000000000000000000000000000",
        )
        with mock.patch.object(updates.network_handler.NetworkUtilities, "get", return_value=resp_pc9):
            self.assertIsNone(updates.CheckBinaryUpdates(c_newer).check_binary_updates())

        # Higher base release (3.1.0) is ALWAYS offered regardless of commit date
        with mock.patch.object(updates.network_handler.NetworkUtilities, "get", return_value=resp_310):
            self.assertEqual(updates.CheckBinaryUpdates(c_newer).check_binary_updates()["Version"], version.parse("3.1.0"))

        # Older untagged main commit -> still upgrades to newer 3.0.0-patchcraft.9
        c_older = _make_constants("3.0.0")
        c_older.commit_info = (
            "main",
            "2026-12-18T10:00:00Z",
            "https://github.com/cook0001/OpenCore-Legacy-Patcher/commit/1111111111111111111111111111111111111111",
        )
        with mock.patch.object(updates.network_handler.NetworkUtilities, "get", return_value=resp_pc9):
            details = updates.CheckBinaryUpdates(c_older).check_binary_updates()
            self.assertIsNotNone(details)
            self.assertEqual(details["Version"], "3.0.0-patchcraft.9")

        # Matching commit SHA with older timestamp -> suppresses self-update
        c_same_sha = _make_constants("3.0.0")
        c_same_sha.commit_info = (
            "main",
            "2026-12-22T20:25:36-06:00",
            "https://github.com/cook0001/OpenCore-Legacy-Patcher/commit/d33b108cedf49da158b3baf7db7ef9e7d672ea48",
        )
        with mock.patch.object(updates.network_handler.NetworkUtilities, "get", return_value=resp_pc9):
            self.assertIsNone(updates.CheckBinaryUpdates(c_same_sha).check_binary_updates())

        # Also applies to prerelease list fallback path
        latest_404 = mock.MagicMock(status_code=404)
        list_ok = mock.MagicMock(status_code=200)
        list_ok.json.return_value = [release_pc9]
        with mock.patch.object(updates.network_handler.NetworkUtilities, "get", side_effect=[latest_404, list_ok]):
            self.assertIsNone(updates.CheckBinaryUpdates(c_newer).check_binary_updates())


class UpdatePanelTests(unittest.TestCase):
    def _make_panel_stub(self, ocpbp: bool = False):
        c = _make_constants(ocpbp=ocpbp)
        tmp = tempfile.TemporaryDirectory()
        c.current_path = Path(tmp.name)
        c.payload_path = Path(tmp.name) / "payloads"
        c.payload_path.mkdir(parents=True)

        panel = gui_update.UpdatePanel.__new__(gui_update.UpdatePanel)
        panel.constants = c
        panel.app = mock.MagicMock()
        panel.update_staging_dir = c.payload_path / "update_staging"
        panel.downloaded_file_path = None
        panel.pkg_download_path = None
        panel._step_notice = None
        panel.url = ""
        panel.version_label = ""
        panel.active_step = None
        panel._set_step = mock.MagicMock()
        panel._show_complete = mock.MagicMock()
        panel._run_bg = lambda fn: fn()
        return panel, tmp

    def test_resolve_download_filename_and_extracted_pkg(self) -> None:
        panel_std, tmp1 = self._make_panel_stub(ocpbp=False)
        panel_ocpbp, tmp2 = self._make_panel_stub(ocpbp=True)
        try:
            self.assertEqual(
                panel_std._resolve_download_filename("https://nightly.link/foo/OpenCore-Patcher.pkg.zip"),
                "OpenCore-Patcher.pkg.zip",
            )
            self.assertEqual(
                panel_ocpbp._resolve_download_filename("https://nightly.link/foo/OpenCore-Patcher-OCPBP.pkg.zip"),
                "OpenCore-Patcher-OCPBP.pkg.zip",
            )

            staging_std = panel_std._prepare_staging_dir()
            (staging_std / "__MACOSX").mkdir()
            (staging_std / "__MACOSX" / "._OpenCore-Patcher.pkg").write_bytes(b"meta")
            (staging_std / "OpenCore-Patcher.pkg").write_bytes(b"std")
            (staging_std / "OpenCore-Patcher-OCPBP.pkg").write_bytes(b"ocpbp")
            self.assertEqual(panel_std._resolve_extracted_pkg(staging_std).name, "OpenCore-Patcher.pkg")

            staging_ocpbp = panel_ocpbp._prepare_staging_dir()
            (staging_ocpbp / "OpenCore-Patcher-OCPBP.pkg").write_bytes(b"ocpbp")
            (staging_ocpbp / "OpenCore-Patcher.pkg").write_bytes(b"std")
            self.assertEqual(panel_ocpbp._resolve_extracted_pkg(staging_ocpbp).name, "OpenCore-Patcher-OCPBP.pkg")

            staging_empty = panel_ocpbp._prepare_staging_dir()
            self.assertIsNone(panel_ocpbp._resolve_extracted_pkg(staging_empty))
        finally:
            tmp1.cleanup()
            tmp2.cleanup()

    def test_start_returns_home_without_exit_on_download_cancel_and_errors(self) -> None:
        panel, tmp = self._make_panel_stub()
        try:
            panel.url = "https://example.com/OpenCore-Patcher.pkg"
            panel.version_label = "3.1.0"
            panel.app.show_download.return_value = False

            with mock.patch("opencore_legacy_patcher.wx_gui.gui_update.gui_support.IndeterminateProgressPanel"), \
                 mock.patch("opencore_legacy_patcher.wx_gui.gui_update.network_handler.DownloadObject"), \
                 mock.patch("opencore_legacy_patcher.wx_gui.gui_update.wx.MessageBox") as mock_msg, \
                 mock.patch("opencore_legacy_patcher.wx_gui.gui_update.sys.exit", side_effect=AssertionError("must not exit")):
                panel.start()

            panel.app.set_busy.assert_any_call(True, "updating application")
            panel.app.set_busy.assert_any_call(False)
            panel.app.go_home.assert_called_once()
            mock_msg.assert_not_called()

            # Install cancelled by user -> shows notice on main thread and returns home
            panel2, tmp2 = self._make_panel_stub()
            try:
                panel2.url = "https://example.com/OpenCore-Patcher.pkg"
                panel2.version_label = "3.1.0"

                def _fake_show_download(dl_obj, *args, **kwargs):
                    panel2.downloaded_file_path.write_bytes(b"pkg")
                    return True

                panel2.app.show_download.side_effect = _fake_show_download
                cancelled_proc = types.SimpleNamespace(returncode=1, stdout=b"", stderr=b"User cancelled.")

                with mock.patch("opencore_legacy_patcher.wx_gui.gui_update.gui_support.IndeterminateProgressPanel"), \
                     mock.patch("opencore_legacy_patcher.wx_gui.gui_update.network_handler.DownloadObject"), \
                     mock.patch("opencore_legacy_patcher.wx_gui.gui_update.subprocess_wrapper.run_as_root_streaming", return_value=cancelled_proc) as mock_install_stream, \
                     mock.patch("opencore_legacy_patcher.wx_gui.gui_update.wx.Yield"), \
                     mock.patch("opencore_legacy_patcher.wx_gui.gui_update.wx.MessageBox") as mock_msg2, \
                     mock.patch("opencore_legacy_patcher.wx_gui.gui_update.sys.exit", side_effect=AssertionError("must not exit")):
                    panel2.start()

                mock_install_stream.assert_called_once()
                self.assertIn("-verboseR", mock_install_stream.call_args[0][0])
                mock_msg2.assert_called_once()
                self.assertIn("User cancelled update", mock_msg2.call_args[0][0])
                panel2.app.go_home.assert_called_once()
            finally:
                tmp2.cleanup()
        finally:
            tmp.cleanup()


class FakeBook:
    def __init__(self, home_panel) -> None:
        self.pages = [(home_panel, "home")]
        self.selection = 0
        self.destroyed = []

    def GetPageCount(self) -> int:
        return len(self.pages)

    def GetPage(self, idx: int):
        return self.pages[idx][0]

    def GetCurrentPage(self):
        return self.pages[self.selection][0]

    def GetSelection(self) -> int:
        return self.selection

    def SetSelection(self, idx: int) -> None:
        self.selection = idx

    def AddPage(self, page, name: str) -> None:
        self.pages.append((page, name))

    def FindPage(self, page) -> int:
        for i, (p, _) in enumerate(self.pages):
            if p is page:
                return i
        return -1

    def RemovePage(self, idx: int) -> None:
        self.pages.pop(idx)


class FakePage:
    def __init__(self) -> None:
        self.destroyed = False

    def Destroy(self) -> None:
        self.destroyed = True


class MainFrameLifecycleTests(unittest.TestCase):
    def _make_frame_stub(self):
        frame = gui_main_menu.MainFrame.__new__(gui_main_menu.MainFrame)
        frame.constants = _make_constants()
        frame.constants.update_stage = gui_support.AutoUpdateStages.INACTIVE
        frame._busy_stack = []
        frame._busy_reason = ""
        frame._available_update_info = None
        frame._manual_update_check_running = False
        frame.home_panel = mock.MagicMock()
        frame.book = FakeBook(frame.home_panel)
        frame.Layout = mock.MagicMock()
        return frame

    def test_set_busy_stack_preserves_outer_lock(self) -> None:
        frame = self._make_frame_stub()
        frame.set_busy(True, "updating application")
        frame.set_busy(True, "Downloading OpenCore")
        self.assertEqual(frame._busy_reason, "Downloading OpenCore")
        frame.set_busy(False)
        self.assertEqual(frame._busy_reason, "updating application")
        frame.set_busy(False)
        self.assertEqual(frame._busy_reason, "")

    def test_show_download_preserves_calling_page_and_restores_selection(self) -> None:
        frame = self._make_frame_stub()
        caller_page = FakePage()
        frame.book.AddPage(caller_page, "update")
        frame.book.SetSelection(1)

        created_panels = []

        class FakeDownloadPanel(FakePage):
            def __init__(self, parent, **kwargs) -> None:
                super().__init__()
                self.kwargs = kwargs
                created_panels.append(self)

            def run(self) -> bool:
                self.kwargs["app"].set_busy(True, "Downloading")
                self.kwargs["app"].set_busy(False)
                return True

        frame.set_busy(True, "updating application")
        with mock.patch("opencore_legacy_patcher.wx_gui.gui_main_menu.gui_download.DownloadPanel", FakeDownloadPanel):
            ok = frame.show_download(object(), "OpenCore Patcher 3.1.0")

        self.assertTrue(ok)
        self.assertFalse(caller_page.destroyed)
        self.assertEqual(frame.book.GetCurrentPage(), caller_page)
        self.assertEqual(frame.book.GetPageCount(), 2)
        self.assertTrue(created_panels[0].destroyed)
        self.assertEqual(frame._busy_reason, "updating application")

    def test_go_home_resets_update_stage(self) -> None:
        frame = self._make_frame_stub()
        frame.constants.update_stage = gui_support.AutoUpdateStages.INSTALLING
        frame.book.AddPage(FakePage(), "build")
        frame.book.SetSelection(1)
        frame.go_home()
        self.assertEqual(frame.constants.update_stage, gui_support.AutoUpdateStages.INACTIVE)
        self.assertEqual(frame.book.GetSelection(), 0)
        self.assertEqual(frame.book.GetPageCount(), 1)

    def test_present_available_update_respects_active_view_and_busy_state(self) -> None:
        frame = self._make_frame_stub()
        frame.navigate = mock.MagicMock()
        info = {
            "Version": version.parse("3.1.0"),
            "Link": "https://example.com/pkg",
            "Github Link": "https://example.com/tag",
            "Changelog": "notes",
        }

        # Active workflow page -> does not hijack, still updates Home badge
        frame.book.AddPage(FakePage(), "build")
        frame.book.SetSelection(1)
        frame._present_available_update(info, manual=False)
        frame.home_panel.set_available_update.assert_called_with(info)
        frame.navigate.assert_not_called()

        # On home and idle -> navigates to changelog
        frame.book.SetSelection(0)
        frame._present_available_update(info, manual=False)
        frame.navigate.assert_called_once()

    def test_manual_update_check_outcomes(self) -> None:
        frame = self._make_frame_stub()
        frame.navigate = mock.MagicMock()

        # Special build notice
        frame.constants.patcher_version = "custom"
        with mock.patch("opencore_legacy_patcher.wx_gui.gui_main_menu.wx.MessageBox") as mock_msg:
            frame.check_for_updates_manual()
        mock_msg.assert_called_once()

        # Error vs up-to-date
        frame.constants.patcher_version = "3.0.0"
        with mock.patch("opencore_legacy_patcher.wx_gui.gui_main_menu.wx.MessageBox") as mock_msg:
            frame._on_manual_update_check_done(None, "HTTP 403")
        self.assertIn("Unable to check", mock_msg.call_args[0][0])

        with mock.patch("opencore_legacy_patcher.wx_gui.gui_main_menu.wx.MessageBox") as mock_msg:
            frame._on_manual_update_check_done(None, None)
        self.assertIn("up to date", mock_msg.call_args[0][0])


class AutoPatchStartTests(unittest.TestCase):
    def test_auto_patch_honors_ignore_and_skip_without_blocking_root_patch_checks(self) -> None:
        c = _make_constants("3.0.0")
        runner = auto_patch_start.StartAutomaticPatching(c)

        # 1. IgnoreAppUpdates=True skips update check completely and continues to check_seal()
        with mock.patch.object(updates.CheckBinaryUpdates, "should_auto_check", return_value=False), \
             mock.patch.object(updates.CheckBinaryUpdates, "check_binary_updates", side_effect=AssertionError("should not check")), \
             mock.patch("opencore_legacy_patcher.sys_patch.auto_patcher.start.utilities.check_seal", return_value=False), \
             mock.patch.object(runner, "_determine_if_versions_match", return_value=False) as mock_ver:
            runner.start_auto_patch()
        mock_ver.assert_called_once()

        # 2. Clicking "ignore" falls through to root-patch detection with newer-version note
        info = {
            "Version": version.parse("3.1.0"),
            "Link": "https://example.com/pkg",
            "Github Link": "https://example.com/tag",
            "Changelog": "notes",
        }
        patches = {"Graphics: Intel Haswell": True, HardwarePatchsetValidation.PATCHING_NOT_POSSIBLE: False}
        with mock.patch.object(updates.CheckBinaryUpdates, "should_auto_check", return_value=True), \
             mock.patch.object(updates.CheckBinaryUpdates, "is_version_skipped", return_value=False), \
             mock.patch.object(updates.CheckBinaryUpdates, "check_binary_updates", return_value=info), \
             mock.patch.object(runner, "_prompt_update_dialog", return_value="ignore"), \
             mock.patch("opencore_legacy_patcher.sys_patch.auto_patcher.start.utilities.check_seal", return_value=True), \
             mock.patch("opencore_legacy_patcher.sys_patch.auto_patcher.start.HardwarePatchsetDetection", return_value=types.SimpleNamespace(device_properties=patches)), \
             mock.patch("opencore_legacy_patcher.sys_patch.auto_patcher.start.subprocess.run", return_value=types.SimpleNamespace(returncode=1)) as mock_osa:
            runner.start_auto_patch()

        self.assertTrue(mock_osa.called)
        self.assertIn("3.1.0 is available on GitHub", mock_osa.call_args[0][0][2])

        # 3. Clicking "skip" persists skipped version and still falls through
        with mock.patch.object(updates.CheckBinaryUpdates, "should_auto_check", return_value=True), \
             mock.patch.object(updates.CheckBinaryUpdates, "is_version_skipped", return_value=False), \
             mock.patch.object(updates.CheckBinaryUpdates, "check_binary_updates", return_value=info), \
             mock.patch.object(updates.CheckBinaryUpdates, "skip_version") as mock_skip, \
             mock.patch.object(runner, "_prompt_update_dialog", return_value="skip"), \
             mock.patch("opencore_legacy_patcher.sys_patch.auto_patcher.start.utilities.check_seal", return_value=False), \
             mock.patch.object(runner, "_determine_if_versions_match", return_value=False):
            runner.start_auto_patch()
        mock_skip.assert_called_once_with(info["Version"])

        # 4. Clicking "update" launches UPDATE_APP with update_info and stops without root-patch checks
        with mock.patch.object(updates.CheckBinaryUpdates, "should_auto_check", return_value=True), \
             mock.patch.object(updates.CheckBinaryUpdates, "is_version_skipped", return_value=False), \
             mock.patch.object(updates.CheckBinaryUpdates, "check_binary_updates", return_value=info), \
             mock.patch.object(runner, "_prompt_update_dialog", return_value="update"), \
             mock.patch("opencore_legacy_patcher.wx_gui.gui_entry.EntryPoint") as mock_entry, \
             mock.patch("opencore_legacy_patcher.sys_patch.auto_patcher.start.utilities.check_seal", side_effect=AssertionError("should stop")):
            runner.start_auto_patch()
        mock_entry.return_value.start.assert_called_once()
        self.assertEqual(mock_entry.return_value.start.call_args.kwargs.get("update_info"), info)

    def test_webview_nav_opens_only_http_urls_and_vetoes(self) -> None:
        c = _make_constants("3.0.0")
        runner = auto_patch_start.StartAutomaticPatching(c)

        http_event = mock.MagicMock()
        http_event.GetURL.return_value = "https://github.com/cook0001/OpenCore-Legacy-Patcher/compare/3.0.0-patchcraft.9...3.0.0-patchcraft.10"
        with mock.patch("opencore_legacy_patcher.sys_patch.auto_patcher.start.webbrowser.open") as mock_open:
            runner._onWebviewNav(http_event)
        http_event.Veto.assert_called_once()
        mock_open.assert_called_once_with(http_event.GetURL.return_value)

        blank_event = mock.MagicMock()
        blank_event.GetURL.return_value = "about:blank"
        with mock.patch("opencore_legacy_patcher.sys_patch.auto_patcher.start.webbrowser.open") as mock_open:
            runner._onWebviewNav(blank_event)
        blank_event.Veto.assert_not_called()
        mock_open.assert_not_called()


class VersionFormattingAndChangelogHtmlTests(unittest.TestCase):
    def test_format_current_version_and_is_tagged_release(self) -> None:
        c = _make_constants("3.0.0")

        c.commit_info = ("refs/tags/3.0.0-patchcraft.10", "2026-12-23", "")
        self.assertTrue(updates.is_tagged_release(c.commit_info))
        self.assertEqual(updates.format_current_version(c), "3.0.0-patchcraft.10")

        c.commit_info = ("refs/tags/3.0.0-patchcraft.10-angle-test.1", "2026-12-24", "")
        self.assertTrue(updates.is_tagged_release(c.commit_info))
        self.assertEqual(updates.format_current_version(c), "3.0.0-patchcraft.10-angle-test.1")

        c.commit_info = ("3.0.0-patchcraft.10", "2026-12-23", "")
        self.assertTrue(updates.is_tagged_release(c.commit_info))
        self.assertEqual(updates.format_current_version(c), "3.0.0-patchcraft.10")

        c.commit_info = ("refs/tags/3.0.0", "2026-12-01", "")
        self.assertTrue(updates.is_tagged_release(c.commit_info))
        self.assertEqual(updates.format_current_version(c), "3.0.0")

        for untagged in ("refs/heads/main", "refs/pull/19/merge", "Running from source", "Built from source", None):
            c.commit_info = (untagged, "2026-12-23", "")
            self.assertFalse(updates.is_tagged_release(c.commit_info))
            self.assertEqual(updates.format_current_version(c), "3.0.0 (Nightly)")

    def test_render_changelog_html_linkifies_bare_urls_without_corrupting_html_or_code(self) -> None:
        md = (
            "**Full Changelog**: https://github.com/cook0001/OpenCore-Legacy-Patcher/compare/3.0.0-patchcraft.9...3.0.0-patchcraft.10\n\n"
            "- Issue (https://github.com/dortania/OpenCore-Legacy-Patcher/issues/1192).\n"
            "- Wiki https://en.wikipedia.org/wiki/Mac_(computer).\n"
            "- Markdown [Repo](https://github.com/cook0001/OpenCore-Legacy-Patcher)\n"
            '- Raw <a href="https://example.com/raw">raw link</a>\n'
            "- Inline code `https://code.example.com/raw`\n\n"
            "```text\n"
            "https://fenced.example.com/block\n"
            "```\n"
        )
        html = updates.render_changelog_html(md, css="body { margin: 0; }")
        self.assertIn("<meta charset='utf-8'>", html)
        self.assertIn("<meta name='color-scheme' content='light dark'>", html)
        self.assertIn(
            '<a target="_blank" rel="noopener noreferrer" href="https://github.com/cook0001/OpenCore-Legacy-Patcher/compare/3.0.0-patchcraft.9...3.0.0-patchcraft.10">'
            "https://github.com/cook0001/OpenCore-Legacy-Patcher/compare/3.0.0-patchcraft.9...3.0.0-patchcraft.10</a>",
            html,
        )
        self.assertIn(
            '(<a target="_blank" rel="noopener noreferrer" href="https://github.com/dortania/OpenCore-Legacy-Patcher/issues/1192">'
            "https://github.com/dortania/OpenCore-Legacy-Patcher/issues/1192</a>).",
            html,
        )
        self.assertIn(
            '<a target="_blank" rel="noopener noreferrer" href="https://en.wikipedia.org/wiki/Mac_(computer)">'
            "https://en.wikipedia.org/wiki/Mac_(computer)</a>.",
            html,
        )
        self.assertIn('<a target="_blank" rel="noopener noreferrer" href="https://github.com/cook0001/OpenCore-Legacy-Patcher">Repo</a>', html)
        self.assertIn('<a target="_blank" rel="noopener noreferrer" href="https://example.com/raw">raw link</a>', html)
        self.assertNotIn('href="<a ', html)
        self.assertIn("<code>https://code.example.com/raw</code>", html)
        self.assertNotIn('href="https://code.example.com/raw"', html)
        self.assertNotIn('href="https://fenced.example.com/block"', html)

    def test_prerelease_latest_match_avoids_redundant_releases_list_call(self) -> None:
        c = _make_constants("3.0.0")
        c.commit_info = ("refs/tags/3.0.0-patchcraft.10", "2026-12-23", "")

        proxy_resp = mock.MagicMock(status_code=200)
        proxy_resp.json.return_value = {
            "tag_name": "3.0.0-patchcraft.10",
            "prerelease": True,
            "assets": [{"name": "OpenCore-Patcher.pkg", "browser_download_url": "https://example.com/pc10.pkg"}],
        }
        with mock.patch.object(updates.network_handler.NetworkUtilities, "get", return_value=proxy_resp) as mock_get:
            checker = updates.CheckBinaryUpdates(c)
            self.assertIsNone(checker.check_binary_updates())
        mock_get.assert_called_once()

        # Non-prerelease older /releases/latest still falls back to /releases list for fork prereleases
        c_old = _make_constants("3.0.0")
        c_old.commit_info = ("refs/tags/3.0.0-patchcraft.9", "2026-12-22", "")
        stable_resp = mock.MagicMock(status_code=200)
        stable_resp.json.return_value = {
            "tag_name": "2.4.1",
            "prerelease": False,
            "assets": [{"name": "OpenCore-Patcher.pkg", "browser_download_url": "https://example.com/241.pkg"}],
        }
        list_resp = mock.MagicMock(status_code=200)
        list_resp.json.return_value = [
            {
                "tag_name": "3.0.0-patchcraft.10",
                "draft": False,
                "prerelease": True,
                "assets": [{"name": "OpenCore-Patcher.pkg", "browser_download_url": "https://example.com/pc10.pkg"}],
            }
        ]
        with mock.patch.object(updates.network_handler.NetworkUtilities, "get", side_effect=[stable_resp, list_resp]) as mock_get2:
            details = updates.CheckBinaryUpdates(c_old).check_binary_updates()
        self.assertIsNotNone(details)
        self.assertEqual(details["Version"], "3.0.0-patchcraft.10")
        self.assertEqual(mock_get2.call_count, 2)

    def test_entry_point_forwards_update_info_and_uses_tag_in_window_title(self) -> None:
        from opencore_legacy_patcher.wx_gui import gui_entry

        c = _make_constants("3.0.0")
        c.commit_info = ("refs/tags/3.0.0-patchcraft.9", "2026-12-22", "")
        ep = gui_entry.EntryPoint(c)
        ep._generate_base_data = lambda: setattr(ep, "app", mock.MagicMock())
        ep.OnCloseFrame = lambda event=None: None
        info = {"Version": "3.0.0-patchcraft.10", "Link": "https://example.com/pc10.pkg"}

        with (
            mock.patch("opencore_legacy_patcher.wx_gui.gui_entry.gui_main_menu.MainFrame") as mock_frame,
            mock.patch("opencore_legacy_patcher.wx_gui.gui_entry.atexit.register"),
        ):
            ep.start(entry=gui_entry.SupportedEntryPoints.UPDATE_APP, update_info=info)

        mock_frame.assert_called_once()
        kwargs = mock_frame.call_args.kwargs
        self.assertEqual(kwargs["title"], "OpenCore Legacy Patcher 3.0.0-patchcraft.9")
        self.assertEqual(kwargs["initial_view"], gui_entry.SupportedEntryPoints.UPDATE_APP)
        self.assertEqual(kwargs["url"], "https://example.com/pc10.pkg")
        self.assertEqual(kwargs["version_label"], "3.0.0-patchcraft.10")

    def test_solarium_and_nightly_branch_guards_handle_none_and_tags(self) -> None:
        from opencore_legacy_patcher.wx_gui import gui_settings

        c = _make_constants("3.0.0")
        c.detected_os = 25
        c.commit_info = (None, None, None)
        self.assertTrue(gui_support.CheckProperties(c).host_is_solarium())

        c.commit_info = ("refs/tags/3.0.0-patchcraft.10", "2026-12-23", "")
        self.assertFalse(gui_support.CheckProperties(c).host_is_solarium())

        c.commit_info = ("3.0.0-patchcraft.10", "2026-12-23", "")
        self.assertFalse(gui_support.CheckProperties(c).host_is_solarium())

        for commit_ref, expected_branch in [
            (None, "main"),
            ("refs/tags/3.0.0-patchcraft.10", "main"),
            ("refs/pull/19/merge", "main"),
            ("refs/heads/feature/test", "feature/test"),
        ]:
            panel = gui_settings.SettingsPanel.__new__(gui_settings.SettingsPanel)
            panel.constants = _make_constants("3.0.0")
            panel.constants.commit_info = (commit_ref, None, None)
            panel._fetching_nightly_branches = False
            captured = {}

            def _fake_finish(btn, branches, fetched):
                captured["branches"] = branches

            panel._finish_nightly_selection = _fake_finish

            class _ImmediateThread:
                def __init__(self, target, daemon=True):
                    self._target = target

                def start(self):
                    self._target()

            with (
                mock.patch("opencore_legacy_patcher.wx_gui.gui_settings.threading.Thread", _ImmediateThread),
                mock.patch("opencore_legacy_patcher.wx_gui.gui_settings.network_handler.NetworkUtilities.get", return_value=None),
                mock.patch("opencore_legacy_patcher.wx_gui.gui_settings.wx.CallAfter", side_effect=lambda fn, *a: fn(*a)),
            ):
                panel.on_nightly(None)

            self.assertEqual(captured["branches"], [expected_branch])

    def test_build_project_resolve_git_branch_prefers_release_tag_and_tz_aware_commit_date(self) -> None:
        from ci_tooling.build_modules import application

        script_path = Path(__file__).resolve().parent.parent / "Build-Project.command"
        loader = importlib.machinery.SourceFileLoader("build_project_cmd_test", str(script_path))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)

        self.assertEqual(mod.resolve_git_branch("refs/heads/main", release_tag="3.0.0-patchcraft.11"), "refs/tags/3.0.0-patchcraft.11")

        tags_output = types.SimpleNamespace(
            returncode=0,
            stdout="3.0.0-patchcraft.10-angle-test.1\n3.0.0-patchcraft.10\n",
        )
        with mock.patch.object(mod.subprocess, "run", return_value=tags_output):
            self.assertEqual(mod.resolve_git_branch("refs/heads/main"), "refs/tags/3.0.0-patchcraft.10")

        with tempfile.TemporaryDirectory() as tmp:
            app_dir = Path(tmp) / "OpenCore-Patcher.app" / "Contents"
            app_dir.mkdir(parents=True)
            with (app_dir / "Info.plist").open("wb") as handle:
                plistlib.dump({"CFBundleName": "OpenCore Legacy Patcher"}, handle)

            gen = application.GenerateApplication(git_branch="refs/heads/main", output_dir=Path(tmp))
            gen._embed_git_data()
            data = plistlib.loads((app_dir / "Info.plist").read_bytes())
            self.assertIsNotNone(updates._parse_iso_datetime(data["Github"]["Commit Date"]))


if __name__ == "__main__":
    unittest.main()
