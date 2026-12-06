import argparse
import os
import plistlib
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

try:
    from tests._linux_stubs import install_linux_stubs_if_needed, install_wx_stubs_if_needed
except ModuleNotFoundError:
    from _linux_stubs import install_linux_stubs_if_needed, install_wx_stubs_if_needed

install_linux_stubs_if_needed()
install_wx_stubs_if_needed()

from ci_tooling.build_modules import disk_images
from opencore_legacy_patcher import constants
from opencore_legacy_patcher.datasets import os_data
from opencore_legacy_patcher.ocpbp import tui
from opencore_legacy_patcher.support import arguments
from opencore_legacy_patcher.sys_patch import sys_patch
from opencore_legacy_patcher.sys_patch.patchsets import HardwarePatchsetSettings
from opencore_legacy_patcher.sys_patch.utilities.pending_update import (
    PendingUpdateClearResult,
    PendingUpdateHandler,
    PendingUpdateInfo,
)
from opencore_legacy_patcher.wx_gui import gui_strings, gui_sys_patch_start


def _make_constants(xnu_major: int = 23, version: str = "14.7.2", build: str = "23H311") -> constants.Constants:
    c = constants.Constants()
    c.detected_os = xnu_major
    c.detected_os_minor = 0
    c.detected_os_version = version
    c.detected_os_build = build
    c.computer = types.SimpleNamespace(real_model="MacBookPro11,1")
    return c


def _make_detection_result(can_patch: bool = True, patches: dict | None = None):
    if patches is None:
        patches = {"Graphics: Intel Haswell": True}
    return types.SimpleNamespace(
        device_properties={
            HardwarePatchsetSettings.KERNEL_DEBUG_KIT_REQUIRED: False,
            HardwarePatchsetSettings.METALLIB_SUPPORT_PKG_REQUIRED: False,
            "Graphics: Intel Haswell": True,
        },
        patches=patches,
        can_patch=can_patch,
        can_unpatch=True,
        detailed_errors=mock.Mock(),
    )


class PatchSysVolumePendingUpdateTests(unittest.TestCase):
    def _build_psv(
        self,
        mount_dir: Path,
        pending_update_prompt=None,
        root_supports_snapshot: bool = True,
    ) -> sys_patch.PatchSysVolume:
        c = _make_constants()
        det = _make_detection_result()
        with (
            mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.utilities.check_if_root_is_apfs_snapshot", return_value=root_supports_snapshot),
            mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.RootVolumeMount") as rvm_cls,
            mock.patch.object(sys_patch.PatchSysVolume, "_detect_hardware_details", return_value=det),
        ):
            mount_obj = mock.Mock()
            mount_obj.is_offline_target = False
            mount_obj.root_volume_identifier = "disk1s4"
            mount_obj.data_mount = ""
            mount_obj.preboot_mount = ""
            mount_obj.volume_group = None
            rvm_cls.return_value = mount_obj
            psv = sys_patch.PatchSysVolume(
                "MacBookPro11,1",
                c,
                pending_update_prompt=pending_update_prompt,
            )
            psv.mount_location = str(mount_dir)
            psv.root_supports_snapshot = root_supports_snapshot
            return psv

    def _write_sys_ver(self, mount_dir: Path, version: str, build: str) -> None:
        plist_path = mount_dir / "System/Library/CoreServices/SystemVersion.plist"
        plist_path.parent.mkdir(parents=True, exist_ok=True)
        with plist_path.open("wb") as f:
            plistlib.dump({"ProductVersion": version, "ProductBuildVersion": build}, f)

    def test_sanity_checks_detects_build_mismatch_and_populates_pending_info(self):
        with tempfile.TemporaryDirectory() as tmp:
            mount_dir = Path(tmp)
            self._write_sys_ver(mount_dir, "15.4", "24E247")
            psv = self._build_psv(mount_dir)

            ok = psv._run_sanity_checks()
            self.assertFalse(ok)
            self.assertIsNotNone(psv.pending_update_detected)
            self.assertEqual(psv.pending_update_detected.expected_version, "14.7.2")
            self.assertEqual(psv.pending_update_detected.expected_build, "23H311")
            self.assertEqual(psv.pending_update_detected.found_version, "15.4")
            self.assertEqual(psv.pending_update_detected.found_build, "24E247")
            self.assertEqual(psv.pending_update_detected.reason, "version_mismatch")

    def test_start_patch_without_prompt_or_when_declined_does_not_clear_or_patch(self):
        with tempfile.TemporaryDirectory() as tmp:
            mount_dir = Path(tmp)
            self._write_sys_ver(mount_dir, "15.4", "24E247")

            # Case 1: pending_update_prompt=None
            psv_none = self._build_psv(mount_dir, pending_update_prompt=None)
            det = _make_detection_result()
            with (
                mock.patch.object(psv_none, "_detect_hardware_details", return_value=det),
                mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.PatcherSupportPkgMount") as pkg_cls,
                mock.patch.object(psv_none, "_mount_root_vol", return_value=True),
                mock.patch.object(psv_none, "_unmount_root_vol") as unmount_mock,
                mock.patch.object(psv_none, "_patch_root_vol") as patch_mock,
                mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.PendingUpdateHandler.purge_with_tool") as purge_mock,
                mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.PendingUpdateHandler.clear") as clear_mock,
            ):
                pkg_cls.return_value.mount.return_value = True
                psv_none.start_patch()

            purge_mock.assert_not_called()
            clear_mock.assert_not_called()
            patch_mock.assert_not_called()
            unmount_mock.assert_called()
            self.assertFalse(psv_none.constants.root_patcher_succeeded)

            # Case 2: prompt declines
            prompts = []
            psv_decline = self._build_psv(mount_dir, pending_update_prompt=lambda info: prompts.append(info) or False)
            with (
                mock.patch.object(psv_decline, "_detect_hardware_details", return_value=det),
                mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.PatcherSupportPkgMount") as pkg_cls,
                mock.patch.object(psv_decline, "_mount_root_vol", return_value=True),
                mock.patch.object(psv_decline, "_unmount_root_vol") as unmount_mock,
                mock.patch.object(psv_decline, "_patch_root_vol") as patch_mock,
                mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.PendingUpdateHandler.purge_with_tool") as purge_mock,
                mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.PendingUpdateHandler.clear") as clear_mock,
            ):
                pkg_cls.return_value.mount.return_value = True
                psv_decline.start_patch()

            self.assertEqual(len(prompts), 1)
            purge_mock.assert_not_called()
            clear_mock.assert_not_called()
            patch_mock.assert_not_called()
            unmount_mock.assert_called()

    def test_start_patch_uses_purge_tool_first_and_skips_manual_clear_on_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            mount_dir = Path(tmp)
            self._write_sys_ver(mount_dir, "15.4", "24E247")
            psv = self._build_psv(mount_dir, pending_update_prompt=lambda _info: True)
            det = _make_detection_result()

            def _purge_side_effect():
                self._write_sys_ver(mount_dir, "14.7.2", "23H311")
                return True

            def _patch_side_effect():
                psv.constants.root_patcher_succeeded = True

            with (
                mock.patch.object(psv, "_detect_hardware_details", return_value=det),
                mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.PatcherSupportPkgMount") as pkg_cls,
                mock.patch.object(psv, "_mount_root_vol", return_value=True) as mount_mock,
                mock.patch.object(psv, "_unmount_root_vol") as unmount_mock,
                mock.patch.object(psv, "_patch_root_vol", side_effect=_patch_side_effect) as patch_mock,
                mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.PendingUpdateHandler.purge_with_tool", side_effect=_purge_side_effect) as purge_mock,
                mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.PendingUpdateHandler.clear") as clear_mock,
            ):
                pkg_cls.return_value.mount.return_value = True
                psv.start_patch()

            purge_mock.assert_called_once()
            clear_mock.assert_not_called()
            self.assertEqual(mount_mock.call_count, 2)
            unmount_mock.assert_called_once()
            patch_mock.assert_called_once()
            self.assertTrue(psv.constants.root_patcher_succeeded)
            self.assertFalse(psv.pending_update_requires_reboot)

    def test_start_patch_falls_back_to_manual_clear_when_mismatch_persists_after_purge_tool(self):
        with tempfile.TemporaryDirectory() as tmp:
            mount_dir = Path(tmp)
            self._write_sys_ver(mount_dir, "15.4", "24E247")
            psv = self._build_psv(mount_dir, pending_update_prompt=lambda _info: True)
            det = _make_detection_result()

            def _clear_side_effect():
                self._write_sys_ver(mount_dir, "14.7.2", "23H311")
                return PendingUpdateClearResult(cleared=True, revert_scheduled=True)

            def _patch_side_effect():
                psv.constants.root_patcher_succeeded = True

            with (
                mock.patch.object(psv, "_detect_hardware_details", return_value=det),
                mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.PatcherSupportPkgMount") as pkg_cls,
                mock.patch.object(psv, "_mount_root_vol", return_value=True) as mount_mock,
                mock.patch.object(psv, "_unmount_root_vol") as unmount_mock,
                mock.patch.object(psv, "_patch_root_vol", side_effect=_patch_side_effect) as patch_mock,
                mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.PendingUpdateHandler.purge_with_tool", return_value=True) as purge_mock,
                mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.PendingUpdateHandler.clear", side_effect=_clear_side_effect) as clear_mock,
            ):
                pkg_cls.return_value.mount.return_value = True
                psv.start_patch()

            purge_mock.assert_called_once()
            clear_mock.assert_called_once()
            self.assertEqual(mount_mock.call_count, 3)
            self.assertEqual(unmount_mock.call_count, 2)
            patch_mock.assert_called_once()
            self.assertTrue(psv.constants.root_patcher_succeeded)
            self.assertFalse(psv.pending_update_requires_reboot)

    def test_start_patch_clears_pending_update_and_continues_when_immediate_revert_succeeds(self):
        with tempfile.TemporaryDirectory() as tmp:
            mount_dir = Path(tmp)
            self._write_sys_ver(mount_dir, "15.4", "24E247")
            psv = self._build_psv(mount_dir, pending_update_prompt=lambda _info: True)
            det = _make_detection_result()

            def _clear_side_effect():
                self._write_sys_ver(mount_dir, "14.7.2", "23H311")
                return PendingUpdateClearResult(cleared=True, revert_scheduled=True)

            def _patch_side_effect():
                psv.constants.root_patcher_succeeded = True

            with (
                mock.patch.object(psv, "_detect_hardware_details", return_value=det),
                mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.PatcherSupportPkgMount") as pkg_cls,
                mock.patch.object(psv, "_mount_root_vol", return_value=True) as mount_mock,
                mock.patch.object(psv, "_unmount_root_vol") as unmount_mock,
                mock.patch.object(psv, "_patch_root_vol", side_effect=_patch_side_effect) as patch_mock,
                mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.PendingUpdateHandler.purge_with_tool", return_value=False) as purge_mock,
                mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.PendingUpdateHandler.clear", side_effect=_clear_side_effect) as clear_mock,
            ):
                pkg_cls.return_value.mount.return_value = True
                psv.start_patch()

            purge_mock.assert_called_once()
            clear_mock.assert_called_once()
            self.assertEqual(mount_mock.call_count, 2)
            unmount_mock.assert_called_once()
            patch_mock.assert_called_once()
            self.assertTrue(psv.constants.root_patcher_succeeded)
            self.assertFalse(psv.pending_update_requires_reboot)

    def test_start_patch_sets_requires_reboot_when_apfs_defers_revert(self):
        with tempfile.TemporaryDirectory() as tmp:
            mount_dir = Path(tmp)
            self._write_sys_ver(mount_dir, "15.4", "24E247")
            psv = self._build_psv(mount_dir, pending_update_prompt=lambda _info: True)
            det = _make_detection_result()

            with (
                mock.patch.object(psv, "_detect_hardware_details", return_value=det),
                mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.PatcherSupportPkgMount") as pkg_cls,
                mock.patch.object(psv, "_mount_root_vol", return_value=True),
                mock.patch.object(psv, "_unmount_root_vol") as unmount_mock,
                mock.patch.object(psv, "_patch_root_vol") as patch_mock,
                mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.PendingUpdateHandler.purge_with_tool", return_value=False),
                mock.patch(
                    "opencore_legacy_patcher.sys_patch.sys_patch.PendingUpdateHandler.clear",
                    return_value=PendingUpdateClearResult(cleared=True, revert_scheduled=True),
                ),
            ):
                pkg_cls.return_value.mount.return_value = True
                psv.start_patch()

            patch_mock.assert_not_called()
            self.assertFalse(psv.constants.root_patcher_succeeded)
            self.assertTrue(psv.pending_update_requires_reboot)
            self.assertGreaterEqual(unmount_mock.call_count, 2)

    def test_start_patch_mount_blocked_prompts_clears_and_continues(self):
        with tempfile.TemporaryDirectory() as tmp:
            mount_dir = Path(tmp)
            self._write_sys_ver(mount_dir, "14.7.2", "23H311")
            prompts = []
            psv = self._build_psv(mount_dir, pending_update_prompt=lambda info: prompts.append(info) or True)
            det = _make_detection_result()

            mount_results = iter([False, True])
            blocker = PendingUpdateInfo(
                expected_version="14.7.2",
                expected_build="23H311",
                found_version="15.4",
                found_build="24E247",
                reason="mount_blocked",
            )

            def _patch_side_effect():
                psv.constants.root_patcher_succeeded = True

            with (
                mock.patch.object(psv, "_detect_hardware_details", return_value=det),
                mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.PatcherSupportPkgMount") as pkg_cls,
                mock.patch.object(psv, "_mount_root_vol", side_effect=lambda: next(mount_results)),
                mock.patch.object(psv, "_unmount_root_vol"),
                mock.patch.object(psv, "_patch_root_vol", side_effect=_patch_side_effect) as patch_mock,
                mock.patch(
                    "opencore_legacy_patcher.sys_patch.sys_patch.PendingUpdateHandler.detect_mount_blocker_info",
                    return_value=blocker,
                ),
                mock.patch(
                    "opencore_legacy_patcher.sys_patch.sys_patch.PendingUpdateHandler.purge_with_tool",
                    return_value=False,
                ),
                mock.patch(
                    "opencore_legacy_patcher.sys_patch.sys_patch.PendingUpdateHandler.clear",
                    return_value=PendingUpdateClearResult(cleared=True, revert_scheduled=True),
                ) as clear_mock,
            ):
                pkg_cls.return_value.mount.return_value = True
                psv.start_patch()

            self.assertEqual(len(prompts), 1)
            self.assertEqual(prompts[0].reason, "mount_blocked")
            clear_mock.assert_called_once()
            patch_mock.assert_called_once()
            self.assertTrue(psv.constants.root_patcher_succeeded)


class PendingUpdateHandlerSafetyTests(unittest.TestCase):
    def test_rebless_and_selective_snapshot_deletion_never_deletes_booted_or_older_snapshots(self):
        handler = PendingUpdateHandler("disk1s4", os_data.os_data.sonoma.value)

        booted_snap = {
            "SnapshotName": "com.apple.bless.BOOTED",
            "SnapshotUUID": "11111111-1111-1111-1111-111111111111",
            "SnapshotXID": 200,
            "RootTo": False,
        }
        older_sealed = {
            "SnapshotName": "com.apple.os.update-SEALEDOLD",
            "SnapshotUUID": "22222222-2222-2222-2222-222222222222",
            "SnapshotXID": 100,
            "RootTo": False,
        }
        msu_prepare = {
            "SnapshotName": "com.apple.os.update-MSUPrepareUpdate",
            "SnapshotUUID": "33333333-3333-3333-3333-333333333333",
            "SnapshotXID": 250,
            "RootTo": False,
        }
        newer_update = {
            "SnapshotName": "com.apple.os.update-NEWERRUN",
            "SnapshotUUID": "44444444-4444-4444-4444-444444444444",
            "SnapshotXID": 300,
            "RootTo": True,
        }
        unrelated_tm = {
            "SnapshotName": "com.apple.TimeMachine.2026-01-01.local",
            "SnapshotUUID": "55555555-5555-5555-5555-555555555555",
            "SnapshotXID": 350,
            "RootTo": False,
        }
        snapshots = [older_sealed, booted_snap, msu_prepare, newer_update, unrelated_tm]

        executed = []

        def fake_rar(cmd, *args, **kwargs):
            executed.append([str(x) for x in cmd])
            return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

        with (
            mock.patch("opencore_legacy_patcher.sys_patch.utilities.pending_update.subprocess_wrapper.run_as_root", side_effect=fake_rar),
            mock.patch("opencore_legacy_patcher.sys_patch.utilities.pending_update.platform.machine", return_value="x86_64"),
            mock.patch.object(handler, "_rosetta_status", return_value=False),
        ):
            handler._ensure_boot_snapshot_and_delete_update_snapshots(booted_snap, snapshots)

        # Re-bless must happen BEFORE deleteSnapshot commands
        self.assertGreaterEqual(len(executed), 3)
        self.assertEqual(executed[0][:4], ["/usr/sbin/bless", "--mount", "/", "--bootefi"])
        self.assertEqual(executed[0][4:], ["--snapshot", booted_snap["SnapshotUUID"]])

        deleted_uuids = [cmd[-1] for cmd in executed[1:] if cmd[:3] == ["/usr/sbin/diskutil", "apfs", "deleteSnapshot"]]
        self.assertEqual(
            deleted_uuids,
            [msu_prepare["SnapshotUUID"], newer_update["SnapshotUUID"]],
        )
        self.assertNotIn(booted_snap["SnapshotUUID"], deleted_uuids)
        self.assertNotIn(older_sealed["SnapshotUUID"], deleted_uuids)
        self.assertNotIn(unrelated_tm["SnapshotUUID"], deleted_uuids)

    def test_schedule_snapshot_revert_falls_back_to_temp_mount_apfs_s_and_cleans_up(self):
        handler = PendingUpdateHandler("disk1s4", os_data.os_data.sonoma.value)
        booted_snap = {
            "SnapshotName": "com.apple.bless.BOOTED",
            "SnapshotUUID": "11111111-1111-1111-1111-111111111111",
            "SnapshotXID": 200,
        }

        cmds = []

        def fake_rar(cmd, *args, **kwargs):
            cmd_s = [str(x) for x in cmd]
            cmds.append(cmd_s)
            if cmd_s == [PendingUpdateHandler.APFS_UTIL_PATH, "-R", "/"]:
                return subprocess.CompletedProcess(cmd_s, 1, stdout=b"revert failed", stderr=b"")
            return subprocess.CompletedProcess(cmd_s, 0, stdout=b"", stderr=b"")

        orig_exists = Path.exists

        def fake_exists(path_obj: Path):
            if str(path_obj) == PendingUpdateHandler.APFS_UTIL_PATH:
                return True
            return orig_exists(path_obj)

        with (
            mock.patch("opencore_legacy_patcher.sys_patch.utilities.pending_update.Path.exists", fake_exists),
            mock.patch("opencore_legacy_patcher.sys_patch.utilities.pending_update.subprocess_wrapper.run_as_root", side_effect=fake_rar),
        ):
            ok = handler._schedule_snapshot_revert(booted_snap)

        self.assertTrue(ok)
        self.assertEqual(cmds[0], [PendingUpdateHandler.APFS_UTIL_PATH, "-R", "/"])
        self.assertEqual(cmds[1][:4], ["/sbin/mount_apfs", "-o", "nobrowse", "/dev/disk1s4"])
        self.assertEqual(cmds[2][:5], ["/sbin/mount_apfs", "-o", "nobrowse", "-s", "com.apple.bless.BOOTED"])
        self.assertEqual(cmds[3][:2], [PendingUpdateHandler.APFS_UTIL_PATH, "-R"])
        self.assertEqual(cmds[4][0], "/sbin/umount")
        self.assertEqual(cmds[5][0], "/sbin/umount")

    def test_remove_staged_update_files_preserves_mnt1_and_isolates_offline_targets(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            live_update = root / "System/Volumes/Update"
            mnt1 = live_update / "mnt1"
            firmware = live_update / "Firmware"
            bookmarks = live_update / "Bookmarks.plist"
            sfr = live_update / "SFR"
            update_plist = live_update / "Update.plist"
            staging = live_update / "MobileAsset/AssetsV2/staging"
            staged_item = staging / "asset_dir"
            unrelated_ma = live_update / "MobileAsset/AssetsV2/com_apple_MobileAsset_MobileAssetBrain"

            for d in (mnt1, firmware, sfr, staged_item, unrelated_ma):
                d.mkdir(parents=True, exist_ok=True)
            bookmarks.write_text("keep")
            update_plist.write_text("remove")

            target_data = root / "TargetData"
            (target_data / "System/Library/AssetsV2/com_apple_MobileAsset_MacSoftwareUpdate").mkdir(parents=True)
            (target_data / "Library/Updates/062-12345").mkdir(parents=True)
            (target_data / "Users/Shared/keep.txt").parent.mkdir(parents=True)
            (target_data / "Users/Shared/keep.txt").write_text("safe")

            def fake_rar(cmd, *args, **kwargs):
                cmd_s = [str(x) for x in cmd]
                if cmd_s[0] == "/bin/rm":
                    target = Path(cmd_s[-1])
                    if target.is_dir() and not target.is_symlink():
                        import shutil
                        shutil.rmtree(target, ignore_errors=True)
                    elif target.exists() or target.is_symlink():
                        target.unlink()
                elif cmd_s[0] == "/bin/mkdir":
                    Path(cmd_s[-1]).mkdir(parents=True, exist_ok=True)
                return subprocess.CompletedProcess(cmd_s, 0, stdout=b"", stderr=b"")

            live_handler = PendingUpdateHandler("disk1s4", os_data.os_data.sonoma.value, is_offline_target=False)
            with (
                mock.patch.object(PendingUpdateHandler, "LIVE_UPDATE_FILES", (update_plist,)),
                mock.patch.object(PendingUpdateHandler, "LIVE_UPDATE_DIRS", (sfr,)),
                mock.patch.object(PendingUpdateHandler, "LIVE_UPDATE_DIR_CONTENTS", (staging,)),
                mock.patch.object(PendingUpdateHandler, "LIVE_UPDATE_MNT1_DIR", mnt1),
                mock.patch.object(PendingUpdateHandler, "DATA_UPDATE_FILES", ()),
                mock.patch.object(PendingUpdateHandler, "DATA_UPDATE_DIRS", ()),
                mock.patch.object(PendingUpdateHandler, "DATA_UPDATE_DIR_CONTENTS", ()),
                mock.patch("opencore_legacy_patcher.sys_patch.utilities.pending_update.subprocess_wrapper.run_as_root", side_effect=fake_rar),
            ):
                live_handler._remove_staged_update_files()

            self.assertFalse(update_plist.exists())
            self.assertFalse(sfr.exists())
            self.assertTrue(staging.is_dir())
            self.assertFalse(staged_item.exists())
            self.assertTrue(mnt1.is_dir())
            self.assertTrue(firmware.is_dir())
            self.assertTrue(bookmarks.is_file())
            self.assertTrue(unrelated_ma.is_dir())

            # Offline target must not touch live files; only cleans target_data
            update_plist.write_text("live-untouched")
            offline_handler = PendingUpdateHandler(
                "disk3s1",
                os_data.os_data.sonoma.value,
                is_offline_target=True,
                data_mount=str(target_data),
                snapshot_mount_path="/Volumes/Target",
            )
            with (
                mock.patch.object(PendingUpdateHandler, "LIVE_UPDATE_FILES", (update_plist,)),
                mock.patch("opencore_legacy_patcher.sys_patch.utilities.pending_update.subprocess_wrapper.run_as_root", side_effect=fake_rar),
            ):
                offline_handler._remove_staged_update_files()

            self.assertTrue(update_plist.exists())
            self.assertFalse((target_data / "System/Library/AssetsV2/com_apple_MobileAsset_MacSoftwareUpdate").exists())
            self.assertTrue((target_data / "Library/Updates").is_dir())
            self.assertFalse((target_data / "Library/Updates/062-12345").exists())
            self.assertTrue((target_data / "Users/Shared/keep.txt").exists())


class PendingUpdateUIAndCLITests(unittest.TestCase):
    def test_gui_prompt_marshals_to_main_thread_and_post_patch_prompts_reboot(self):
        import wx

        app = mock.Mock()
        c = _make_constants()
        c.root_patcher_succeeded = False

        panel = gui_sys_patch_start.SysPatchStartPanel.__new__(gui_sys_patch_start.SysPatchStartPanel)
        panel.app = app
        panel.constants = c
        panel._pending_update_requires_reboot = False

        dlg_instance = mock.Mock()
        dlg_instance.ShowModal.return_value = wx.ID_YES

        info = PendingUpdateInfo(
            expected_version="14.7.2",
            expected_build="23H311",
            found_version="15.4",
            found_build="24E247",
        )

        # Worker-thread marshaling via wx.CallAfter
        def fake_call_after(fn):
            fn()

        result_holder = {}

        def run_worker():
            result_holder["ans"] = panel._prompt_clear_pending_update(info)

        with (
            mock.patch("opencore_legacy_patcher.wx_gui.gui_sys_patch_start.wx.MessageDialog", return_value=dlg_instance) as dlg_cls,
            mock.patch("opencore_legacy_patcher.wx_gui.gui_sys_patch_start.wx.CallAfter", side_effect=fake_call_after) as call_after,
        ):
            t = threading.Thread(target=run_worker)
            t.start()
            t.join(timeout=2)

        self.assertTrue(result_holder.get("ans"))
        call_after.assert_called_once()
        dlg_cls.assert_called_once()
        dlg_instance.SetYesNoLabels.assert_called_once_with(
            gui_strings.SYS_PATCH["pending_update_clear_btn"],
            gui_strings.NAV["cancel"],
        )
        dlg_instance.Destroy.assert_called_once()

        # _post_patch triggers reboot prompt when pending_update_requires_reboot is True
        panel._pending_update_requires_reboot = True
        with mock.patch("opencore_legacy_patcher.wx_gui.gui_sys_patch_start.gui_support.RestartHost") as restart_cls:
            panel._post_patch()
        restart_cls.assert_called_once_with(app)
        restart_cls.return_value.restart.assert_called_once_with(
            message=gui_strings.SYS_PATCH["pending_update_reboot_msg"]
        )

    def test_cli_sys_patch_passes_prompt_only_on_tty(self):
        c = _make_constants()
        c.payload_path = Path("/Applications/OpenCore-Patcher.app/Contents/Resources/payloads")
        args_obj = argparse.Namespace(
            validate=False,
            ocpbp=False,
            target_vol=None,
            unpatch_target_vol=None,
            sync_esp=False,
            offline_assets_dir=None,
            build=False,
            patch_sys_vol=True,
            unpatch_sys_vol=False,
            prepare_for_update=False,
            cache_os=False,
            auto_patch=False,
        )

        fake_stdin_tty = mock.Mock()
        fake_stdin_tty.isatty.return_value = True
        with (
            mock.patch.object(sys, "stdin", fake_stdin_tty),
            mock.patch("opencore_legacy_patcher.support.arguments.sys_patch.PatchSysVolume") as psv_cls,
        ):
            arguments.arguments(c, parsed_args=args_obj)
        self.assertIsNotNone(psv_cls.call_args.kwargs["pending_update_prompt"])

        fake_stdin_non_tty = mock.Mock()
        fake_stdin_non_tty.isatty.return_value = False
        with (
            mock.patch.object(sys, "stdin", fake_stdin_non_tty),
            mock.patch("opencore_legacy_patcher.support.arguments.sys_patch.PatchSysVolume") as psv_cls_notty,
        ):
            arguments.arguments(c, parsed_args=args_obj)
        self.assertIsNone(psv_cls_notty.call_args.kwargs["pending_update_prompt"])

    def test_ocpbp_tui_prompts_for_pending_update_and_reports_reboot_needed(self):
        c = _make_constants()
        target = types.SimpleNamespace(
            volume_name="Macintosh HD",
            system_identifier="disk3s1",
            system_mount="/Volumes/Macintosh HD",
            data_locked=False,
            is_live_booted=False,
            filevault_enabled=False,
            data_identifier="disk3s5",
        )
        resolver = mock.Mock()
        resolver.discover_volume_groups.return_value = [target]

        patcher_mock = mock.Mock()
        patcher_mock.pending_update_requires_reboot = True

        def fake_start_patch():
            c.root_patcher_succeeded = False

        patcher_mock.start_patch.side_effect = fake_start_patch

        outputs = []
        answers = iter(["y"])
        with (
            mock.patch("opencore_legacy_patcher.ocpbp.tui.mount.APFSVolumeResolver", return_value=resolver),
            mock.patch("opencore_legacy_patcher.ocpbp.tui.esp_sync.ESPSyncManager"),
            mock.patch(
                "opencore_legacy_patcher.ocpbp.tui.esp_sync.get_live_boot_security_status",
                return_value={
                    "csr_active_config_hex": "0x00000803",
                    "sip_allows_root_patch": True,
                    "secure_boot_active": False,
                    "ready_for_root_patch": True,
                },
            ),
            mock.patch("opencore_legacy_patcher.ocpbp.tui.sys_patch.PatchSysVolume", return_value=patcher_mock) as psv_cls,
        ):
            ui = tui.OCPBPTerminalUI(
                c,
                input_fn=lambda _p: next(answers),
                output_fn=outputs.append,
                passphrase_fn=lambda _p: "",
            )
            prompt_yes = ui._prompt_clear_pending_update(
                PendingUpdateInfo("14.7.2", "23H311", "15.4", "24E247")
            )
            self.assertTrue(prompt_yes)

            ok = ui._run_target_operation(unpatch=False)

        self.assertFalse(ok)
        self.assertIsNotNone(psv_cls.call_args.kwargs["pending_update_prompt"])
        self.assertTrue(any("scheduled for next reboot" in line for line in outputs))


class PurgePendingUpdateToolAndPackagingTests(unittest.TestCase):
    def test_constants_exposes_executable_purge_pending_update_binary(self):
        c = constants.Constants()
        tool_path = c.purge_pending_update_path
        self.assertEqual(tool_path, c.payload_path / Path("Tools/purgePendingUpdate"))
        self.assertTrue(tool_path.is_file())
        self.assertTrue(os.access(tool_path, os.X_OK))

    def test_purge_with_tool_invokes_binary_and_handles_exit_codes_and_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            tool = Path(tmp) / "purgePendingUpdate"
            tool.write_bytes(b"stub")

            handler = PendingUpdateHandler(
                "disk1s4",
                os_data.os_data.sonoma.value,
                purge_tool_path=tool,
            )

            with mock.patch(
                "opencore_legacy_patcher.sys_patch.utilities.pending_update.subprocess_wrapper.run_as_root",
                return_value=subprocess.CompletedProcess([str(tool)], 0, stdout=b"Purge successful.\n", stderr=b""),
            ) as rar_mock:
                self.assertTrue(handler.purge_with_tool())
            rar_mock.assert_called_once_with(
                [str(tool)],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )

            for code in (1, -9):
                with mock.patch(
                    "opencore_legacy_patcher.sys_patch.utilities.pending_update.subprocess_wrapper.run_as_root",
                    return_value=subprocess.CompletedProcess([str(tool)], code, stdout=b"Purge failed.\n", stderr=b""),
                ):
                    self.assertFalse(handler.purge_with_tool())

            with mock.patch(
                "opencore_legacy_patcher.sys_patch.utilities.pending_update.subprocess_wrapper.run_as_root",
                side_effect=OSError("Bad CPU type in executable"),
            ):
                self.assertFalse(handler.purge_with_tool())

    def test_purge_with_tool_skips_when_offline_pre_big_sur_or_missing_tool(self):
        with tempfile.TemporaryDirectory() as tmp:
            tool = Path(tmp) / "purgePendingUpdate"
            tool.write_bytes(b"stub")

            offline_handler = PendingUpdateHandler(
                "disk3s1",
                os_data.os_data.sonoma.value,
                is_offline_target=True,
                purge_tool_path=tool,
            )
            catalina_handler = PendingUpdateHandler(
                "disk1s4",
                os_data.os_data.catalina.value,
                purge_tool_path=tool,
            )
            none_handler = PendingUpdateHandler(
                "disk1s4",
                os_data.os_data.sonoma.value,
                purge_tool_path=None,
            )
            missing_handler = PendingUpdateHandler(
                "disk1s4",
                os_data.os_data.sonoma.value,
                purge_tool_path=Path(tmp) / "does_not_exist",
            )

            with mock.patch(
                "opencore_legacy_patcher.sys_patch.utilities.pending_update.subprocess_wrapper.run_as_root"
            ) as rar_mock:
                self.assertFalse(offline_handler.purge_with_tool())
                self.assertFalse(catalina_handler.purge_with_tool())
                self.assertFalse(none_handler.purge_with_tool())
                self.assertFalse(missing_handler.purge_with_tool())
            rar_mock.assert_not_called()

    def test_generate_disk_images_detects_stale_payloads_dmg(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            payloads_dir = root / "payloads"
            tools_dir = payloads_dir / "Tools"
            tools_dir.mkdir(parents=True)
            tool_file = tools_dir / "purgePendingUpdate"
            tool_file.write_bytes(b"tool")
            dmg_path = root / "payloads.dmg"
            dmg_path.write_bytes(b"dmg")

            os.utime(tool_file, (1000, 1000))
            os.utime(tools_dir, (1000, 1000))
            os.utime(payloads_dir, (1000, 1000))
            os.utime(dmg_path, (2000, 2000))
            self.assertFalse(disk_images.GenerateDiskImages._payloads_dmg_is_stale(dmg_path, payloads_dir))

            os.utime(tool_file, (3000, 3000))
            self.assertTrue(disk_images.GenerateDiskImages._payloads_dmg_is_stale(dmg_path, payloads_dir))

            prev_cwd = Path.cwd()
            try:
                os.chdir(root)
                gen = disk_images.GenerateDiskImages(reset_dmg_cache=False)
                with mock.patch("ci_tooling.build_modules.disk_images.subprocess_wrapper.run_and_verify") as run_mock:
                    gen._generate_payloads_dmg()
                self.assertEqual(run_mock.call_count, 2)
                self.assertEqual(run_mock.call_args_list[0].args[0], ["/bin/rm", "-rf", "payloads.dmg"])
                self.assertEqual(run_mock.call_args_list[1].args[0][:3], ["/usr/bin/hdiutil", "create", "./payloads.dmg"])
            finally:
                os.chdir(prev_cwd)
