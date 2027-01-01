import os
import plistlib
import struct
import subprocess
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

try:
    from tests._linux_stubs import install_linux_stubs_if_needed
except ModuleNotFoundError:
    from _linux_stubs import install_linux_stubs_if_needed

install_linux_stubs_if_needed()

from opencore_legacy_patcher import constants
from opencore_legacy_patcher.datasets import os_data
from opencore_legacy_patcher.support import reroute_payloads
from opencore_legacy_patcher.sys_patch import sys_patch
from opencore_legacy_patcher.sys_patch.auto_patcher import start as auto_start
from opencore_legacy_patcher.sys_patch.kernelcache.kernel_collection import auxiliary, support as kc_support
from opencore_legacy_patcher.sys_patch.patchsets import HardwarePatchsetValidation
from opencore_legacy_patcher.sys_patch.utilities import dmg_mount, files as sp_files, kdk_merge


def _make_fake_kext(
    parent: Path,
    name: str,
    bundle_id: str,
    executable: str | None = None,
    x86_64: bool = True,
    mtime: float | None = None,
) -> Path:
    kext = parent / name
    contents = kext / "Contents"
    contents.mkdir(parents=True, exist_ok=True)
    info = {"CFBundleIdentifier": bundle_id}
    if executable:
        info["CFBundleExecutable"] = executable
        macos_dir = contents / "MacOS"
        macos_dir.mkdir(exist_ok=True)
        binary = macos_dir / executable
        if x86_64:
            binary.write_bytes(struct.pack("<II", 0xFEEDFACF, 0x01000007) + b"\x00" * 16)
        else:
            binary.write_bytes(struct.pack("<II", 0xFEEDFACE, 0x00000007) + b"\x00" * 16)
    with (contents / "Info.plist").open("wb") as f:
        plistlib.dump(info, f)
    if mtime is not None:
        os.utime(kext, (mtime, mtime))
    return kext


class AuxiliaryKernelCollectionHardeningTests(unittest.TestCase):
    def test_force_auxiliary_usage_tolerates_stopped_daemons_and_uses_rm_f(self):
        calls = []

        def fake_run_as_root(cmd, **kwargs):
            calls.append(cmd)
            if cmd == ["/usr/bin/killall", "syspolicyd"]:
                return subprocess.CompletedProcess(cmd, 1, b"No matching processes were found\n", b"")
            return subprocess.CompletedProcess(cmd, 0, b"", b"")

        with mock.patch.object(auxiliary.subprocess_wrapper, "run_as_root", side_effect=fake_run_as_root):
            aux = auxiliary.AuxiliaryKernelCollection("/System/Volumes/Update/mnt1")
            self.assertTrue(aux._force_auxiliary_usage())

        self.assertEqual(calls[0], ["/usr/bin/killall", "syspolicyd"])
        self.assertEqual(calls[1], ["/usr/bin/killall", "kernelmanagerd"])
        self.assertEqual(
            calls[2:],
            [
                ["/bin/rm", "-f", "/private/var/db/SystemPolicyConfiguration/KextPolicy"],
                ["/bin/rm", "-f", "/private/var/db/SystemPolicyConfiguration/KextPolicy-shm"],
                ["/bin/rm", "-f", "/private/var/db/SystemPolicyConfiguration/KextPolicy-wal"],
            ],
        )


class Pre2021ThirdPartyKextPreservationTests(unittest.TestCase):
    def test_preserves_valid_third_party_kexts_and_relocates_incompatible(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_root = Path(tmp) / "data"
            sys_root = Path(tmp) / "sys"
            ext_dir = data_root / "Library/Extensions"
            ext_dir.mkdir(parents=True)
            sys_root.mkdir(parents=True)

            old_mtime = 1577836800.0  # 2020-01-01
            _make_fake_kext(ext_dir, "ValidDevSigned.kext", "com.vendor.valid", executable="ValidDevSigned", x86_64=True, mtime=old_mtime)
            _make_fake_kext(ext_dir, "Legacy32Bit.kext", "com.vendor.old32", executable="Legacy32Bit", x86_64=False, mtime=old_mtime)
            _make_fake_kext(ext_dir, "NetUSB.kext", "com.kcodes.NetUSB", executable="NetUSB", x86_64=True)
            _make_fake_kext(ext_dir, "OrphanApple.kext", "com.apple.driver.Orphan", executable="OrphanApple", x86_64=True)

            moved: list[tuple[str, str]] = []

            def fake_run_as_root(cmd, **kwargs):
                if cmd[:2] == ["/bin/mkdir", "-p"]:
                    Path(cmd[2]).mkdir(parents=True, exist_ok=True)
                elif cmd[0] == "/bin/mv":
                    moved.append((Path(cmd[1]).name, cmd[2]))
                return subprocess.CompletedProcess(cmd, 0, b"", b"")

            kcs = kc_support.KernelCacheSupport(
                mount_location_data=str(data_root),
                detected_os=os_data.os_data.tahoe,
                skip_root_kmutil_requirement=True,
                mount_location=str(sys_root),
            )
            with (
                mock.patch.object(kc_support.subprocess_wrapper, "run_as_root", side_effect=fake_run_as_root),
                mock.patch.object(
                    kc_support.KernelCacheSupport,
                    "_has_valid_developer_signature",
                    side_effect=lambda p: p.name == "ValidDevSigned.kext",
                ),
            ):
                kcs.clean_auxiliary_kc()

            self.assertNotIn("ValidDevSigned.kext", kcs.relocated_kexts)
            self.assertEqual(
                sorted(kcs.relocated_kexts),
                ["Legacy32Bit.kext", "NetUSB.kext", "OrphanApple.kext"],
            )
            self.assertTrue((data_root / "Library/Relocated Extensions").exists())

    def test_does_not_create_relocated_dir_when_all_kexts_preserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_root = Path(tmp) / "data"
            ext_dir = data_root / "Library/Extensions"
            ext_dir.mkdir(parents=True)
            _make_fake_kext(ext_dir, "ModernThirdParty.kext", "com.vendor.modern", executable="Modern", x86_64=True)

            kcs = kc_support.KernelCacheSupport(
                mount_location_data=str(data_root),
                detected_os=os_data.os_data.tahoe,
                skip_root_kmutil_requirement=True,
                mount_location=str(data_root),
            )
            kcs.clean_auxiliary_kc()
            self.assertEqual(kcs.relocated_kexts, [])
            self.assertFalse((data_root / "Library/Relocated Extensions").exists())


class FilesAndKdkHardeningTests(unittest.TestCase):
    def test_install_new_file_raises_on_missing_destination(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "src"
            src.mkdir()
            (src / "test.dylib").write_bytes(b"data")
            with self.assertRaises(FileNotFoundError):
                sp_files.install_new_file(src, Path(tmp) / "missing_dest", "test.dylib", sys_patch.PatchType.OVERWRITE_SYSTEM_VOLUME)

    def test_fix_permissions_uses_h_flag_on_symlink(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "real"
            target.write_text("x", encoding="utf-8")
            link = Path(tmp) / "sym"
            link.symlink_to(target)

            calls = []
            with mock.patch.object(sp_files.subprocess_wrapper, "run_as_root_and_verify", side_effect=lambda cmd, **kw: calls.append(cmd)):
                sp_files.fix_permissions(link)

            self.assertEqual(calls[0], ["/bin/chmod", "-h", "755", str(link)])
            self.assertEqual(calls[1], ["/usr/sbin/chown", "-h", "root:wheel", str(link)])

    def test_restore_hid_cs_removes_existing_target_before_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            mount = Path(tmp) / "mnt"
            cs_path = mount / "System/Library/Extensions/IOHIDFamily.kext/Contents/PlugIns/IOHIDEventDriver.kext/Contents/_CodeSignature"
            cs_path.mkdir(parents=True)
            backup = Path(tmp) / "IOHIDEventDriver_CodeSignature.bak"
            backup.mkdir()

            c = constants.Constants()
            merger = kdk_merge.KernelDebugKitMerge(c, str(mount), False)
            merger._hid_backup_path = backup

            cmds = []
            with (
                mock.patch.object(kdk_merge.subprocess_wrapper, "run_as_root_and_verify", side_effect=lambda cmd, **kw: cmds.append(cmd)),
                mock.patch.object(kdk_merge.subprocess_wrapper, "run_as_root", side_effect=lambda cmd, **kw: cmds.append(cmd)),
            ):
                merger._restore_hid_cs()

            self.assertEqual(cmds[0], ["/bin/rm", "-rf", str(cs_path)])
            self.assertEqual(cmds[1][0], "/bin/cp")
            self.assertEqual(cmds[1][-2:], [str(backup), str(cs_path)])


class PayloadMountAndCoreTrustMigrationTests(unittest.TestCase):
    def test_payloads_in_app_bundle_blocks_dmg_mount(self):
        with tempfile.TemporaryDirectory() as tmp:
            c = constants.Constants()
            c.wxpython_variant = True
            c.launcher_script = None
            c.original_path = Path(tmp)
            c.payload_path = Path(tmp) / "payloads"

            self.assertTrue(reroute_payloads.payloads_in_app_bundle(c))
            self.assertFalse(reroute_payloads.payloads_ready(c))
            self.assertFalse(dmg_mount.PatcherSupportPkgMount(c).mount())

    def test_reroute_payloads_retries_transient_hdiutil_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            c = constants.Constants()
            c.launcher_script = None
            c.wxpython_variant = True
            c.original_path = Path(tmp)
            c.payload_path = Path(tmp) / "payloads"
            dmg = Path(tmp) / "payloads.dmg"
            dmg.write_bytes(b"fake")

            attach_attempts = {"count": 0}

            def fake_run(cmd, **kwargs):
                if cmd[:2] == ["/usr/bin/hdiutil", "attach"]:
                    attach_attempts["count"] += 1
                    rc = 0 if attach_attempts["count"] == 2 else 1
                    return subprocess.CompletedProcess(cmd, rc, b"transient busy" if rc else b"", b"")
                return subprocess.CompletedProcess(cmd, 0, b"", b"")

            with (
                mock.patch.object(reroute_payloads.os, "geteuid", return_value=0),
                mock.patch.object(reroute_payloads.subprocess, "run", side_effect=fake_run),
                mock.patch.object(reroute_payloads.time, "sleep"),
                mock.patch.object(reroute_payloads.atexit, "register"),
            ):
                router = reroute_payloads.RoutePayloadDiskImage(c)

            self.assertEqual(attach_attempts["count"], 2)
            self.assertTrue(router._mounted)
            self.assertFalse(reroute_payloads.payloads_in_app_bundle(c))
            if router.temp_dir is not None:
                router.temp_dir.cleanup()

    def test_rollback_failed_patch_undoes_data_kexts_and_rebuilds_live_auxkc(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_root = Path(tmp) / "data"
            ext_dir = data_root / "Library/Extensions"
            ext_dir.mkdir(parents=True)
            (ext_dir / "IO80211ElCap.kext").mkdir()

            psv = object.__new__(sys_patch.PatchSysVolume)
            psv.mount_location = "/System/Volumes/Update/mnt1"
            psv.mount_location_data = str(data_root)
            psv.is_offline_target = False
            psv.skip_root_kmutil_requirement = False
            psv._target_os = os_data.os_data.tahoe
            psv._installed_data_kexts = ["IO80211ElCap.kext"]
            psv._installed_coexistence = True
            psv._auxkc_rebuilt = True
            psv.rollback_performed = False
            psv.restart_unsafe = False

            rm_calls = []
            aux_init_args = []

            def fake_rm(cmd, **kwargs):
                rm_calls.append(cmd)
                return subprocess.CompletedProcess(cmd, 0, b"", b"")

            class FakeAuxKC:
                def __init__(self, mount_location, mount_location_data=""):
                    aux_init_args.append((mount_location, mount_location_data))

                def rebuild(self):
                    return True

            with (
                mock.patch.object(sys_patch.subprocess_wrapper, "run_as_root", side_effect=fake_rm),
                mock.patch.object(psv, "_clean_legacy_wireless_coexistence") as clean_coex,
                mock.patch.object(sys_patch.kernelcache, "AuxiliaryKernelCollection", FakeAuxKC),
            ):
                psv._rollback_failed_patch()

            self.assertTrue(psv.rollback_performed)
            self.assertFalse(psv.restart_unsafe)
            self.assertEqual(rm_calls, [["/bin/rm", "-Rf", str(ext_dir / "IO80211ElCap.kext")]])
            clean_coex.assert_called_once()
            # Live rollback must target sealed '/' ("") rather than the discarded shadow mount.
            self.assertEqual(aux_init_args, [("", str(data_root))])

    def test_unpatch_root_vol_rebuilds_auxkc_only_for_kdkless_manifests(self):
        for kdk_value, expect_aux_rebuild in [("Not applicable", True), ("/Library/Developer/KDKs/KDK.kdk", False)]:
            with self.subTest(kdk_value=kdk_value):
                with tempfile.TemporaryDirectory() as tmp:
                    sys_root = Path(tmp) / "sys"
                    cs_dir = sys_root / "System/Library/CoreServices"
                    cs_dir.mkdir(parents=True)
                    with (cs_dir / "OpenCore-Legacy-Patcher.plist").open("wb") as f:
                        plistlib.dump({"Kernel Debug Kit Used": kdk_value}, f)

                    psv = object.__new__(sys_patch.PatchSysVolume)
                    psv.constants = constants.Constants()
                    psv.constants.root_patcher_succeeded = False
                    psv._target_os = os_data.os_data.tahoe
                    psv.mount_location = str(sys_root)
                    psv.mount_location_data = str(Path(tmp) / "data")
                    psv.is_offline_target = False
                    psv.skip_root_kmutil_requirement = False

                    aux_rebuilt = []

                    class FakeAuxKC:
                        def __init__(self, mount_location, mount_location_data=""):
                            pass

                        def rebuild(self):
                            aux_rebuilt.append(True)
                            return True

                    class FakeKCSupport:
                        relocated_kexts = []

                        def __init__(self, **kwargs):
                            pass

                        def clean_auxiliary_kc(self):
                            pass

                    with (
                        mock.patch.object(sys_patch.APFSSnapshot, "revert_snapshot", return_value=True),
                        mock.patch.object(psv, "_clean_skylight_plugins"),
                        mock.patch.object(psv, "_clean_legacy_wireless_coexistence"),
                        mock.patch.object(psv, "_delete_nonmetal_enforcement"),
                        mock.patch.object(psv, "_delete_nonmetal_defaults"),
                        mock.patch.object(sys_patch.sys_patch_helpers.SysPatchHelpers, "unlock_window_server_caching"),
                        mock.patch.object(sys_patch.kernelcache, "KernelCacheSupport", FakeKCSupport),
                        mock.patch.object(sys_patch.kernelcache, "AuxiliaryKernelCollection", FakeAuxKC),
                    ):
                        psv._unpatch_root_vol()

                    self.assertTrue(psv.constants.root_patcher_succeeded)
                    self.assertEqual(bool(aux_rebuilt), expect_aux_rebuild)

    def test_auto_patcher_prompts_opencore_first_for_coretrust_migration(self):
        c = constants.Constants()
        c.detected_os = os_data.os_data.tahoe
        c.computer = types.SimpleNamespace(real_model="MacPro6,1", oclp_version=c.patcher_version)
        starter = auto_start.StartAutomaticPatching(c)

        # Exercise the real AmfiConfigurationDetection.check_config() signature.
        with (
            mock.patch.object(auto_start.amfi_detect.utilities, "get_nvram", return_value=""),
            mock.patch.object(auto_start.utilities, "check_kext_loaded", return_value=None),
            mock.patch.object(starter, "_prompt_opencore_update") as prompt_mock,
        ):
            self.assertTrue(starter._needs_coretrust_anchor_opencore())
            self.assertFalse(starter._determine_if_versions_match())
            prompt_mock.assert_called_once_with(coretrust_migration=True)

        # With amfi=0x80 (ALLOW_ALL), CoreTrust migration is not required.
        with (
            mock.patch.object(
                auto_start.amfi_detect.utilities,
                "get_nvram",
                side_effect=lambda key, *a, **kw: "amfi=0x80" if key == "boot-args" else "",
            ),
            mock.patch.object(auto_start.utilities, "check_kext_loaded", return_value=None),
        ):
            self.assertFalse(starter._needs_coretrust_anchor_opencore())

        # Once CoreTrustAnchor is loaded and hooked, no migration prompt is triggered.
        with (
            mock.patch.object(auto_start.amfi_detect.utilities, "get_nvram", return_value=""),
            mock.patch.object(auto_start.utilities, "check_kext_loaded", return_value="0.1.0"),
            mock.patch.object(auto_start.utilities, "check_coretrust_anchor_loaded", return_value=True),
        ):
            self.assertFalse(starter._needs_coretrust_anchor_opencore())

    def test_start_auto_patch_prompts_coretrust_when_patching_blocked(self):
        c = constants.Constants()
        c.detected_os = os_data.os_data.tahoe
        c.computer = types.SimpleNamespace(real_model="MacPro6,1", oclp_version=c.patcher_version)
        starter = auto_start.StartAutomaticPatching(c)

        fake_patches = {
            "AMD Legacy GCN Extended": True,
            HardwarePatchsetValidation.PATCHING_NOT_POSSIBLE: True,
        }
        with (
            mock.patch.object(auto_start.updates.CheckBinaryUpdates, "should_auto_check", return_value=False),
            mock.patch.object(auto_start.utilities, "check_seal", return_value=True),
            mock.patch.object(auto_start, "HardwarePatchsetDetection", return_value=types.SimpleNamespace(device_properties=fake_patches)),
            mock.patch.object(starter, "_needs_coretrust_anchor_opencore", return_value=True),
            mock.patch.object(starter, "_prompt_opencore_update") as prompt_mock,
        ):
            starter.start_auto_patch()
            prompt_mock.assert_called_once_with(coretrust_migration=True)

    def test_recover_stuck_tahoe_setup_assistant_gates_and_kills_deadlocked_pid(self):
        c = constants.Constants()
        c.detected_os = os_data.os_data.sequoia
        starter = auto_start.StartAutomaticPatching(c)

        # Pre-Tahoe and unset detected_os exit immediately without probing Metal or processes.
        with mock.patch.object(starter, "_has_metal_device", side_effect=AssertionError("should not probe")):
            self.assertFalse(starter._recover_stuck_tahoe_setup_assistant())
            c.detected_os = None
            self.assertFalse(starter._recover_stuck_tahoe_setup_assistant())

        c.detected_os = os_data.os_data.tahoe

        # Tahoe with Metal exits without enumerating Setup Assistant.
        with (
            mock.patch.object(starter, "_has_metal_device", return_value=True),
            mock.patch.object(starter, "_find_setup_assistant_pids", side_effect=AssertionError("should not pgrep")),
        ):
            self.assertFalse(starter._recover_stuck_tahoe_setup_assistant())

        # Tahoe without Metal but Setup Assistant still interactive (no bookend texture failure) -> do not kill.
        with (
            mock.patch.object(starter, "_has_metal_device", return_value=False),
            mock.patch.object(starter, "_find_setup_assistant_pids", side_effect=[[4242], []]),
            mock.patch.object(starter, "_is_setup_assistant_stuck_on_bookend", return_value=False),
            mock.patch.object(auto_start.time, "sleep"),
            mock.patch.object(auto_start.os, "kill") as kill_mock,
        ):
            self.assertFalse(starter._recover_stuck_tahoe_setup_assistant())
            kill_mock.assert_not_called()

        # Tahoe without Metal and confirmed exit-bookend deadlock -> sends SIGKILL.
        with (
            mock.patch.object(starter, "_has_metal_device", return_value=False),
            mock.patch.object(starter, "_find_setup_assistant_pids", side_effect=[[4242], []]),
            mock.patch.object(starter, "_is_setup_assistant_stuck_on_bookend", return_value=True),
            mock.patch.object(auto_start.time, "sleep"),
            mock.patch.object(auto_start.os, "kill") as kill_mock,
        ):
            self.assertTrue(starter._recover_stuck_tahoe_setup_assistant())
            kill_mock.assert_called_once_with(4242, auto_start.signal.SIGKILL)

    def test_is_setup_assistant_stuck_on_bookend_requires_both_markers(self):
        stuck_log = (
            "2026-12-31 17:32:41.000 Df Setup Assistant[4242:1] Buddy is ready to exit\n"
            "2026-12-31 17:32:42.200 E  Setup Assistant[4242:1] [com.apple.macbuddy:bookend] Fail to create texture!\n"
            "2026-12-31 17:32:42.201 Df Setup Assistant[4242:1] [com.apple.macbuddy:bookend] Waiting for background data\n"
        )
        interactive_only_log = (
            "2026-12-31 17:32:40.000 Df Setup Assistant[4242:1] [com.apple.macbuddy:bookend] Fail to create texture!\n"
        )
        exit_only_log = (
            "2026-12-31 17:32:41.000 Df Setup Assistant[4242:1] Buddy is ready to exit\n"
        )

        with mock.patch.object(
            auto_start.subprocess,
            "run",
            return_value=types.SimpleNamespace(returncode=0, stdout=stuck_log),
        ):
            self.assertTrue(auto_start.StartAutomaticPatching._is_setup_assistant_stuck_on_bookend(4242))

        with mock.patch.object(
            auto_start.subprocess,
            "run",
            return_value=types.SimpleNamespace(returncode=0, stdout=interactive_only_log),
        ):
            self.assertFalse(auto_start.StartAutomaticPatching._is_setup_assistant_stuck_on_bookend(4242))

        with mock.patch.object(
            auto_start.subprocess,
            "run",
            return_value=types.SimpleNamespace(returncode=0, stdout=exit_only_log),
        ):
            self.assertFalse(auto_start.StartAutomaticPatching._is_setup_assistant_stuck_on_bookend(4242))

    def test_start_auto_patch_runs_setup_assistant_recovery_before_dialogs(self):
        c = constants.Constants()
        c.detected_os = os_data.os_data.tahoe
        c.computer = types.SimpleNamespace(real_model="MacPro6,1", oclp_version=c.patcher_version)
        starter = auto_start.StartAutomaticPatching(c)
        call_order: list[str] = []

        def fake_recover():
            call_order.append("recover")
            return True

        def fake_should_check(_constants):
            call_order.append("update_check")
            return False

        with (
            mock.patch.object(starter, "_recover_stuck_tahoe_setup_assistant", side_effect=fake_recover),
            mock.patch.object(auto_start.updates.CheckBinaryUpdates, "should_auto_check", side_effect=fake_should_check),
            mock.patch.object(auto_start.utilities, "check_seal", return_value=False),
            mock.patch.object(starter, "_determine_if_versions_match", return_value=False),
        ):
            starter.start_auto_patch()

        self.assertEqual(call_order, ["recover", "update_check"])


if __name__ == "__main__":
    unittest.main()
