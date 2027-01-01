import contextlib
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

try:
    from tests._linux_stubs import install_linux_stubs_if_needed, install_wx_stubs_if_needed
except ModuleNotFoundError:
    from _linux_stubs import install_linux_stubs_if_needed, install_wx_stubs_if_needed


install_linux_stubs_if_needed()

from opencore_legacy_patcher import constants  # noqa: E402
from opencore_legacy_patcher.datasets import os_data  # noqa: E402
from opencore_legacy_patcher.detections import device_probe  # noqa: E402
from opencore_legacy_patcher.sys_patch import sys_patch, sys_patch_helpers  # noqa: E402
from opencore_legacy_patcher.sys_patch.auto_patcher.install import InstallAutomaticPatchingServices  # noqa: E402
from opencore_legacy_patcher.sys_patch.kernelcache.kernel_collection.auxiliary import AuxiliaryKernelCollection  # noqa: E402
from opencore_legacy_patcher.sys_patch.kernelcache.kernel_collection.support import KernelCacheSupport  # noqa: E402
from opencore_legacy_patcher.sys_patch.kernelcache.rebuild import RebuildKernelCache  # noqa: E402
from opencore_legacy_patcher.sys_patch.mount.mount import TargetVolumeGroup  # noqa: E402
from opencore_legacy_patcher.sys_patch.patchsets import (  # noqa: E402
    DynamicPatchset,
    HardwarePatchsetDetection,
    HardwarePatchsetSettings,
    HardwarePatchsetValidation,
    PatchType,
)


def _make_constants_for_host(model: str = "MacPro6,1", gpus=None) -> constants.Constants:
    c = constants.Constants()
    c.detected_os = os_data.os_data.sequoia.value
    c.detected_os_minor = 0
    c.detected_os_build = "24A000"
    c.detected_os_version = "15.0"
    c.computer = types.SimpleNamespace(
        real_model=model,
        reported_model=model,
        reported_board_id="Mac-F60DEB81FF30ACF6",
        rosetta_active=False,
        cpu=types.SimpleNamespace(leafs=["SSE4.2"]),
        gpus=gpus or [],
        wifi=None,
        ethernet=[],
        usb_controllers=[],
        pcie_webcam=False,
        t1_chip=False,
        internal_keyboard_type="",
        trackpad_type="",
        backlight_type="",
        gmux_version=None,
        audio_type="",
        legacy_audio=False,
        modern_audio=False,
        webcam_type="",
    )
    return c


def _write_plist(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as f:
        plistlib.dump(data, f)


def _mock_root_volume_mount():
    mount_obj = mock.Mock()
    mount_obj.is_offline_target = False
    mount_obj.root_volume_identifier = "disk1s4"
    mount_obj.data_mount = ""
    mount_obj.preboot_mount = ""
    mount_obj.volume_group = None
    return mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.RootVolumeMount", return_value=mount_obj)


class HardwarePatchsetDetectionOfflineTests(unittest.TestCase):
    def test_probes_target_os_and_resolves_offline_kdk_metallib_and_filevault(self):
        with tempfile.TemporaryDirectory() as tmp:
            sys_root = Path(tmp) / "TargetSys"
            data_root = Path(tmp) / "TargetData"
            assets_dir = Path(tmp) / "OCPBP"
            assets_dir.mkdir(parents=True)
            (assets_dir / "KDK.pkg").write_bytes(b"kdk")
            (assets_dir / "MetallibSupportPkg.pkg").write_bytes(b"metallib")

            # Target is Sonoma 14.4 (23E214) even though Recovery constants say Sequoia 15.0 (24A000)
            _write_plist(
                sys_root / "System/Library/CoreServices/SystemVersion.plist",
                {"ProductVersion": "14.4", "ProductBuildVersion": "23E214"},
            )
            _write_plist(
                sys_root / "System/Library/Extensions/System.kext/Contents/Info.plist",
                {"CFBundleVersion": "23.4.0", "CFBundleShortVersionString": "23.4.0"},
            )

            gpu = device_probe.AMD(vendor_id=0x1002, device_id=0x6798, class_code=0x030000)
            c = _make_constants_for_host(gpus=[gpu])
            c.target_vol = str(sys_root)
            c.offline_assets_dir = assets_dir

            group = TargetVolumeGroup(
                container_disk="disk3",
                system_identifier="disk3s1",
                volume_name="Macintosh HD",
                data_identifier="disk3s5",
                data_volume_name="Macintosh HD - Data",
                system_mount=str(sys_root),
                data_mount=str(data_root),
                filevault_enabled=True,
                data_locked=False,
                is_live_booted=False,
            )

            # Without -allow_fv: FILEVAULT_ENABLED blocks patching against target volume group
            with mock.patch("opencore_legacy_patcher.sys_patch.mount.APFSVolumeResolver.resolve_target", return_value=group), \
                 mock.patch("opencore_legacy_patcher.sys_patch.patchsets.detect.utilities.get_nvram", return_value=""), \
                 mock.patch("opencore_legacy_patcher.sys_patch.patchsets.detect.utilities.csr_decode", return_value=False), \
                 mock.patch("opencore_legacy_patcher.sys_patch.patchsets.detect.utilities.check_secure_boot_level", return_value=False), \
                 mock.patch("opencore_legacy_patcher.sys_patch.patchsets.detect.amfi_detect.AmfiConfigurationDetection.check_config", return_value=True), \
                 mock.patch("opencore_legacy_patcher.sys_patch.patchsets.detect.network_handler.NetworkUtilities.verify_network_connection", return_value=False):
                det_locked = HardwarePatchsetDetection(c)
                self.assertEqual(c.detected_os, os_data.os_data.sonoma.value)
                self.assertEqual(c.detected_os_build, "23E214")
                self.assertTrue(det_locked.device_properties[HardwarePatchsetValidation.FILEVAULT_ENABLED])
                self.assertFalse(det_locked.can_patch)

            # With -allow_fv and offline assets present: passes offline without network!
            def fake_nvram(var, uuid=None, decode=False):
                if var == "OCLP-Settings":
                    return "-allow_fv -allow_amfi"
                return ""

            with mock.patch("opencore_legacy_patcher.sys_patch.mount.APFSVolumeResolver.resolve_target", return_value=group), \
                 mock.patch("opencore_legacy_patcher.sys_patch.patchsets.detect.utilities.get_nvram", side_effect=fake_nvram), \
                 mock.patch("opencore_legacy_patcher.sys_patch.patchsets.detect.utilities.csr_decode", return_value=False), \
                 mock.patch("opencore_legacy_patcher.sys_patch.patchsets.detect.utilities.check_secure_boot_level", return_value=False), \
                 mock.patch("opencore_legacy_patcher.sys_patch.patchsets.detect.amfi_detect.AmfiConfigurationDetection.check_config", return_value=True), \
                 mock.patch("opencore_legacy_patcher.sys_patch.patchsets.detect.network_handler.NetworkUtilities.verify_network_connection", return_value=False):
                det_ok = HardwarePatchsetDetection(c)
                self.assertTrue(det_ok.device_properties[HardwarePatchsetSettings.KERNEL_DEBUG_KIT_REQUIRED])
                self.assertFalse(det_ok.device_properties[HardwarePatchsetSettings.KERNEL_DEBUG_KIT_MISSING])
                self.assertFalse(det_ok.device_properties[HardwarePatchsetValidation.MISSING_NETWORK_CONNECTION])
                self.assertFalse(det_ok.device_properties[HardwarePatchsetValidation.FILEVAULT_ENABLED])
                self.assertTrue(det_ok.can_patch)

    def test_repatching_and_networking_checks_read_target_oclp_plist(self):
        with tempfile.TemporaryDirectory() as tmp:
            sys_root = Path(tmp) / "TargetSys"
            data_root = Path(tmp) / "TargetData"
            _write_plist(
                sys_root / "System/Library/CoreServices/SystemVersion.plist",
                {"ProductVersion": "15.2", "ProductBuildVersion": "24C101"},
            )
            _write_plist(
                sys_root / "System/Library/Extensions/System.kext/Contents/Info.plist",
                {"CFBundleVersion": "24.2.0"},
            )
            # Legacy Wireless v2.3.2 on target requires unpatching first (requires_unpatch for < 2.5.0)
            _write_plist(
                sys_root / "System/Library/CoreServices/OpenCore-Legacy-Patcher.plist",
                {"OpenCore Legacy Patcher": "2.3.2", "Legacy Wireless": {"Placeholder": True}},
            )

            wifi = device_probe.Broadcom(vendor_id=0x14E4, device_id=0x4331, class_code=0x028000)
            wifi.chipset = device_probe.Broadcom.Chipsets.AirPortBrcm4331
            c = _make_constants_for_host()
            c.computer.wifi = wifi

            with mock.patch("opencore_legacy_patcher.sys_patch.mount.APFSVolumeResolver.resolve_target", side_effect=RuntimeError("no diskutil")), \
                 mock.patch("opencore_legacy_patcher.sys_patch.patchsets.detect.utilities.get_nvram", return_value="-allow_fv"), \
                 mock.patch("opencore_legacy_patcher.sys_patch.patchsets.detect.utilities.csr_decode", return_value=False), \
                 mock.patch("opencore_legacy_patcher.sys_patch.patchsets.detect.utilities.check_secure_boot_level", return_value=False), \
                 mock.patch("opencore_legacy_patcher.sys_patch.patchsets.detect.amfi_detect.AmfiConfigurationDetection.check_config", return_value=True):
                det = HardwarePatchsetDetection(c, target_root=sys_root, target_data=data_root)
                self.assertTrue(det._already_has_networking_patches())
                self.assertTrue(det.device_properties[HardwarePatchsetValidation.REPATCHING_NOT_SUPPORTED])
                self.assertFalse(det.can_patch)

    def test_mbp141_sequoia_modern_wireless_unpatch_gate_241_vs_251(self):
        wifi = device_probe.Broadcom(vendor_id=0x14E4, device_id=0x43BA, class_code=0x028000)
        wifi.chipset = device_probe.Broadcom.Chipsets.AirportBrcmNIC

        cases = (
            ("oclp_241", {"OpenCore Legacy Patcher": "v2.4.1", "Modern Wireless": {"Placeholder": True}}, True, False),
            ("oclp_251_common", {"OpenCore Legacy Patcher": "v2.5.1", "Modern Wireless Common": {"Placeholder": True}}, True, False),
            ("oclp_251_extended", {"OpenCore Legacy Patcher": "v2.5.1", "Modern Wireless Extended": {"Placeholder": True}}, True, False),
            ("coexistence", {"OpenCore Legacy Patcher": "v3.0.0", "Modern Wireless Coexistence": {"Placeholder": True}}, False, True),
        )
        for label, manifest, expected_blocked, expected_can_patch in cases:
            with self.subTest(label=label), tempfile.TemporaryDirectory() as tmp:
                sys_root = Path(tmp) / "TargetSys"
                data_root = Path(tmp) / "TargetData"
                data_root.mkdir(parents=True)
                _write_plist(
                    sys_root / "System/Library/CoreServices/SystemVersion.plist",
                    {"ProductVersion": "15.7", "ProductBuildVersion": "24G200"},
                )
                _write_plist(
                    sys_root / "System/Library/Extensions/System.kext/Contents/Info.plist",
                    {"CFBundleVersion": "24.6.0"},
                )
                _write_plist(
                    sys_root / "System/Library/CoreServices/OpenCore-Legacy-Patcher.plist",
                    manifest,
                )

                c = _make_constants_for_host("MacBookPro14,1")
                c.detected_os = os_data.os_data.sequoia.value
                c.detected_os_minor = 7
                c.detected_os_build = "24G200"
                c.detected_os_version = "15.7"
                c.computer.wifi = wifi

                with mock.patch("opencore_legacy_patcher.sys_patch.mount.APFSVolumeResolver.resolve_target", side_effect=RuntimeError("no diskutil")), \
                     mock.patch("opencore_legacy_patcher.sys_patch.patchsets.detect.utilities.get_nvram", return_value="-allow_fv"), \
                     mock.patch("opencore_legacy_patcher.sys_patch.patchsets.detect.utilities.csr_decode", return_value=False), \
                     mock.patch("opencore_legacy_patcher.sys_patch.patchsets.detect.utilities.check_secure_boot_level", return_value=False), \
                     mock.patch("opencore_legacy_patcher.sys_patch.patchsets.detect.amfi_detect.AmfiConfigurationDetection.check_config", return_value=True):
                    det = HardwarePatchsetDetection(
                        c,
                        xnu_major=os_data.os_data.sequoia.value,
                        xnu_minor=7,
                        os_build="24G200",
                        os_version="15.7",
                        target_root=sys_root,
                        target_data=data_root,
                    )
                    self.assertEqual(
                        det.device_properties[HardwarePatchsetValidation.REPATCHING_NOT_SUPPORTED],
                        expected_blocked,
                    )
                    self.assertEqual(det.can_patch, expected_can_patch)

    def test_missing_network_keeps_non_network_patches_for_modern_wireless_coexistence(self):
        with tempfile.TemporaryDirectory() as tmp:
            sys_root = Path(tmp) / "TargetSys"
            data_root = Path(tmp) / "TargetData"
            data_root.mkdir(parents=True)
            _write_plist(
                sys_root / "System/Library/CoreServices/SystemVersion.plist",
                {"ProductVersion": "15.7", "ProductBuildVersion": "24G200"},
            )
            _write_plist(
                sys_root / "System/Library/Extensions/System.kext/Contents/Info.plist",
                {"CFBundleVersion": "24.6.0"},
            )
            _write_plist(
                sys_root / "System/Library/CoreServices/OpenCore-Legacy-Patcher.plist",
                {"OpenCore Legacy Patcher": "v3.0.0", "Modern Wireless Coexistence": {"Placeholder": True}},
            )

            gpu = device_probe.AMD(vendor_id=0x1002, device_id=0x6798, class_code=0x030000)
            wifi = device_probe.Broadcom(vendor_id=0x14E4, device_id=0x43BA, class_code=0x028000)
            wifi.chipset = device_probe.Broadcom.Chipsets.AirportBrcmNIC
            c = _make_constants_for_host("MacPro6,1", gpus=[gpu])
            c.computer.wifi = wifi

            with mock.patch("opencore_legacy_patcher.sys_patch.mount.APFSVolumeResolver.resolve_target", side_effect=RuntimeError("no diskutil")), \
                 mock.patch("opencore_legacy_patcher.sys_patch.patchsets.detect.utilities.get_nvram", return_value="-allow_fv"), \
                 mock.patch("opencore_legacy_patcher.sys_patch.patchsets.detect.utilities.csr_decode", return_value=False), \
                 mock.patch("opencore_legacy_patcher.sys_patch.patchsets.detect.utilities.check_secure_boot_level", return_value=False), \
                 mock.patch("opencore_legacy_patcher.sys_patch.patchsets.detect.amfi_detect.AmfiConfigurationDetection.check_config", return_value=True), \
                 mock.patch.object(HardwarePatchsetDetection, "_is_cached_kernel_debug_kit_present", return_value=False), \
                 mock.patch.object(HardwarePatchsetDetection, "_is_cached_metallib_support_pkg_present", return_value=False), \
                 mock.patch("opencore_legacy_patcher.sys_patch.patchsets.detect.network_handler.NetworkUtilities.verify_network_connection", return_value=False):
                det = HardwarePatchsetDetection(
                    c,
                    xnu_major=os_data.os_data.sequoia.value,
                    xnu_minor=7,
                    os_build="24G200",
                    os_version="15.7",
                    target_root=sys_root,
                    target_data=data_root,
                )
                self.assertTrue(det.device_properties[HardwarePatchsetValidation.MISSING_NETWORK_CONNECTION])
                self.assertTrue(det.device_properties.get("Graphics: AMD Legacy GCN"))
                self.assertTrue(det.device_properties.get("Networking: Modern Wireless Coexistence"))
                self.assertFalse(det.can_patch)


class KernelCacheTargetScopingTests(unittest.TestCase):
    def test_auxiliary_kc_uses_target_data_paths_and_skips_killall(self):
        with tempfile.TemporaryDirectory() as tmp:
            sys_root = Path(tmp) / "TargetSys"
            data_root = Path(tmp) / "TargetData"
            policy_dir = data_root / "private/var/db/SystemPolicyConfiguration"
            policy_dir.mkdir(parents=True)
            (policy_dir / "KextPolicy").write_text("db")
            (policy_dir / "KextPolicy-wal").write_text("wal")

            cmds = []

            def fake_rar(cmd, *args, **kwargs):
                cmds.append([str(x) for x in cmd])
                if cmd[0] == "/bin/mkdir":
                    Path(cmd[-1]).mkdir(parents=True, exist_ok=True)
                elif cmd[0] == "/bin/rm":
                    Path(cmd[-1]).unlink(missing_ok=True)
                return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

            with mock.patch("opencore_legacy_patcher.sys_patch.kernelcache.kernel_collection.auxiliary.subprocess_wrapper.run_as_root", side_effect=fake_rar):
                ok = RebuildKernelCache(
                    os_version=os_data.os_data.sequoia,
                    mount_location=str(sys_root),
                    auxiliary_cache=True,
                    auxiliary_cache_only=True,
                    mount_location_data=str(data_root),
                ).rebuild()

            self.assertTrue(ok)
            kmutil_cmd = next(c for c in cmds if c[0] == "/usr/bin/kmutil")
            self.assertIn("--aux-path", kmutil_cmd)
            self.assertIn(str(data_root / "Library/KernelCollections/AuxiliaryKernelExtensions.kc"), kmutil_cmd)
            self.assertIn("--repository", kmutil_cmd)
            self.assertIn(str(data_root / "Library/Extensions"), kmutil_cmd)
            self.assertFalse(any("killall" in c[0] for c in cmds))
            self.assertFalse((policy_dir / "KextPolicy").exists())
            self.assertFalse((policy_dir / "KextPolicy-wal").exists())

    def test_kernel_cache_support_fixes_path_join_and_targets_target_volumes(self):
        with tempfile.TemporaryDirectory() as tmp:
            sys_root = Path(tmp) / "TargetSys"
            data_root = Path(tmp) / "TargetData"
            src_root = Path(tmp) / "Source"

            # AuxKC instruction plist under target_data (not /)
            _write_plist(
                data_root / "private/var/db/KernelExtensionManagement/AuxKC/CurrentAuxKC/com.apple.kcgen.instructions.plist",
                {"kextsToBuild": {"k1": {"bundlePathMainOS": "/Library/Extensions/Approved.kext"}}},
            )
            _write_plist(
                src_root / "TestApple.kext/Contents/Info.plist",
                {"CFBundleIdentifier": "com.apple.driver.TestApple", "OSBundleRequired": "Root"},
            )
            _write_plist(
                sys_root / "System/Library/CoreServices/OpenCore-Legacy-Patcher.plist",
                {"PatchA": {PatchType.OVERWRITE_DATA_VOLUME: {"/Library/Extensions": {"OldPatch.kext": "1.0"}}}},
            )
            le_dir = data_root / "Library/Extensions"
            old_kext = le_dir / "OldPatch.kext"
            old_kext.mkdir(parents=True)
            ancient_kext = le_dir / "Ancient.kext"
            ancient_kext.mkdir(parents=True)
            # Set ancient timestamp (2020)
            os.utime(ancient_kext, (1580000000, 1580000000))

            support = KernelCacheSupport(
                mount_location_data=str(data_root),
                detected_os=os_data.os_data.sequoia.value,
                skip_root_kmutil_requirement=True,
                mount_location=str(sys_root),
            )
            self.assertFalse(support.check_kexts_needs_authentication("Approved.kext"))
            self.assertTrue(support.check_kexts_needs_authentication("Unapproved.kext"))

            dest = support.add_auxkc_support("TestApple.kext", str(src_root), "/System/Library/Extensions", f"{sys_root}/System/Library/Extensions")
            self.assertEqual(dest, f"{data_root}/Library/Extensions")
            with (src_root / "TestApple.kext/Contents/Info.plist").open("rb") as f:
                updated_info = plistlib.load(f)
            self.assertEqual(updated_info["OSBundleRequired"], "Auxiliary")

            cmds = []

            def fake_rar(cmd, *args, **kwargs):
                cmd_str = [str(x) for x in cmd]
                cmds.append(cmd_str)
                if cmd_str[0] == "/bin/rm":
                    shutil.rmtree(cmd_str[-1], ignore_errors=True)
                elif cmd_str[0] == "/bin/mkdir":
                    Path(cmd_str[-1]).mkdir(parents=True, exist_ok=True)
                elif cmd_str[0] == "/bin/mv":
                    shutil.move(cmd_str[-2], cmd_str[-1])
                return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

            with mock.patch("opencore_legacy_patcher.sys_patch.kernelcache.kernel_collection.support.subprocess_wrapper.run_as_root", side_effect=fake_rar):
                support.clean_auxiliary_kc()

            self.assertFalse(old_kext.exists())
            self.assertFalse(ancient_kext.exists())
            self.assertTrue((data_root / "Library/Relocated Extensions/Ancient.kext").exists())


class SysPatchHelpersAndAutoPatcherTests(unittest.TestCase):
    def test_execute_rewriting_with_spaces_rsr_repair_windowserver_and_plist_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_mount = Path(tmp) / "Macintosh HD - Data"
            sys_mount = Path(tmp) / "Target Sys"
            (sys_mount / "private/etc").mkdir(parents=True)
            rsr_src = Path(tmp) / "RSRRepair"
            rsr_src.write_bytes(b"rsr")

            # WindowServer cache inside target_data
            ws_dir = data_mount / "private/var/folders/aa/bb/C/WindowServer/com.apple.WindowServer"
            ws_dir.mkdir(parents=True)
            (ws_dir / "cache.bin").write_bytes(b"1")

            c = _make_constants_for_host()
            c.detected_os = os_data.os_data.tahoe.value
            helpers = sys_patch_helpers.SysPatchHelpers(c)

            cmds = []

            def fake_rar(cmd, *args, **kwargs):
                cmds.append([str(x) for x in cmd])
                if cmd[0] == "/bin/rm":
                    shutil.rmtree(cmd[-1], ignore_errors=True)
                elif cmd[0] == "/bin/mkdir":
                    Path(cmd[-1]).mkdir(parents=True, exist_ok=True)
                elif cmd[0] == "/usr/bin/ditto":
                    shutil.copy2(cmd[-2], cmd[-1])
                return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

            with mock.patch("opencore_legacy_patcher.sys_patch.sys_patch_helpers.subprocess_wrapper.run_as_root", side_effect=fake_rar), \
                 mock.patch("opencore_legacy_patcher.sys_patch.sys_patch_helpers.subprocess_wrapper.run_as_root_and_verify", side_effect=fake_rar):
                # 1. Execute command rewriting with space in volume path
                cmd_str = "/usr/bin/defaults write /Library/Preferences/FeatureFlags/Domain/MessageProtection.plist KyberInTheSEPRegisteredKeys -dict Enabled -bool false"
                helpers.run_execute_command(cmd_str, as_root=True, target_data_mount=data_mount)
                defaults_cmd = next(x for x in cmds if os.path.basename(x[0]) == "defaults")
                self.assertEqual(defaults_cmd[2], str(data_mount / "Library/Preferences/FeatureFlags/Domain/MessageProtection.plist"))
                self.assertTrue((data_mount / "Library/Preferences/FeatureFlags/Domain").is_dir())

                # 2. RSRRepair offline install to <mount>/private/etc/rc.server
                with mock.patch.object(constants.Constants, "rsrrepair_userspace_path", new_callable=mock.PropertyMock, return_value=rsr_src):
                    helpers.install_rsr_repair_binary(mount_location=sys_mount, detected_os=os_data.os_data.tahoe.value)
                self.assertTrue((sys_mount / "private/etc/rc.server").is_file())
                self.assertFalse(any("--install" in x for x in cmds))

                # 3. Target-scoped AMD shader cache cleanup and legacy WindowServer unlock without chflags uchg
                helpers.unlock_window_server_caching(target_data_mount=data_mount)
                helpers.clear_amd_shader_caches({"AMDMTLBronzeDriver.bundle"}, target_data_mount=data_mount)
                find_cmds = [x for x in cmds if x[0] == "/usr/bin/find"]
                self.assertEqual(len(find_cmds), 2)
                self.assertTrue(all(str(data_mount / "private/var/folders") in cmd for cmd in find_cmds))
                self.assertTrue(any("nouchg" in cmd for cmd in find_cmds))
                self.assertTrue(any("16777236_(400[0-5])" in " ".join(cmd) for cmd in find_cmds))
                self.assertFalse(any("uchg" in cmd for cmd in find_cmds))

            # 4. Plist fallback when payload_path is not writable
            with mock.patch("opencore_legacy_patcher.sys_patch.sys_patch_helpers.os.access", return_value=False):
                ok = helpers.generate_patchset_plist(
                    {"Test": {}},
                    "OpenCore-Legacy-Patcher.plist",
                    Path("/KDK"),
                    None,
                    detected_os=25,
                    detected_os_minor=0,
                    detected_os_build="25A100",
                )
            self.assertTrue(ok)
            self.assertIsNotNone(helpers.last_generated_plist_path)
            self.assertTrue(helpers.last_generated_plist_path.is_file())
            with helpers.last_generated_plist_path.open("rb") as f:
                pdata = plistlib.load(f)
            self.assertEqual(pdata["OS Version"], "25.0 (25A100)")
            shutil.rmtree(helpers.last_generated_plist_path.parent, ignore_errors=True)

    def test_amd_shader_cache_clearing_and_windowserver_unlock_target_scoping(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_mount = Path(tmp) / "TargetData"
            var_folders = data_mount / "private/var/folders"
            var_folders.mkdir(parents=True)

            c = _make_constants_for_host()
            c.detected_os = os_data.os_data.tahoe.value
            helpers = sys_patch_helpers.SysPatchHelpers(c)

            cmds = []

            def fake_rar(cmd, *args, **kwargs):
                cmds.append([str(x) for x in cmd])
                return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

            with mock.patch("opencore_legacy_patcher.sys_patch.sys_patch_helpers.subprocess_wrapper.run_as_root", side_effect=fake_rar):
                # No matching AMD Metal drivers -> no-op
                helpers.clear_amd_shader_caches({"AMD9500Controller.kext"}, target_data_mount=data_mount)
                self.assertEqual(cmds, [])

                # Offline target scopes find to target_data_mount
                helpers.clear_amd_shader_caches(
                    {"AMDMTLBronzeDriver.bundle", "AMDRadeonX6000MTLDriver.bundle"},
                    target_data_mount=data_mount,
                )
                self.assertEqual(len(cmds), 1)
                self.assertEqual(cmds[0][:4], ["/usr/bin/find", "-P", "-E", str(var_folders)])
                self.assertIn("16777236_(400[0-5]|600[0-5])/functions[0-9]*[.](data|list)", " ".join(cmds[0]))

                # Unlock clears legacy uchg on C/WindowServer and T/WindowServer scoped to target_data_mount
                cmds.clear()
                helpers.unlock_window_server_caching(target_data_mount=data_mount)
                self.assertEqual(len(cmds), 1)
                joined = " ".join(cmds[0])
                self.assertIn(f"{var_folders}/*/*/C/WindowServer", joined)
                self.assertIn(f"{var_folders}/*/*/T/WindowServer", joined)
                self.assertIn("chflags nouchg", joined)
                self.assertNotIn("chflags uchg", joined)

    def test_amd_shader_cache_clearing_deletes_indexed_multi_gpu_caches(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_mount = Path(tmp) / "TargetData"
            base_metal = data_mount / "private/var/folders/kq/hash0000gn/C/com.example.app/com.apple.metal"
            nested_metal = data_mount / "private/var/folders/kq/hash0000gn/C/com.apple.nested/com.apple.nested/com.apple.metal"

            should_delete = [
                base_metal / "16777236_4000/functions.data",
                base_metal / "16777236_4000/functions.list",
                base_metal / "16777236_4000/functions1.data",
                base_metal / "16777236_4000/functions1.list",
                base_metal / "16777236_4000/functions10.data",
                base_metal / "16777236_4000/functions10.list",
                nested_metal / "16777236_4005/functions2.data",
            ]
            should_keep = [
                base_metal / "16777236_4000/keep.txt",
                base_metal / "16777236_4000/functions_custom.data",
                base_metal / "16777236_5000/functions.data",
                base_metal / "16777236_5000/functions1.list",
                base_metal / "32023/libraries.data",
            ]
            for path in should_delete + should_keep:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"cache")

            c = _make_constants_for_host()
            c.detected_os = os_data.os_data.tahoe.value
            helpers = sys_patch_helpers.SysPatchHelpers(c)

            def run_unprivileged(cmd, *args, **kwargs):
                run_cmd = list(cmd)
                if sys.platform != "darwin" and run_cmd[:3] == ["/usr/bin/find", "-P", "-E"]:
                    run_cmd = [run_cmd[0], "-P", run_cmd[3], "-regextype", "posix-extended", *run_cmd[4:]]
                res = subprocess.run(run_cmd, *args, **kwargs)
                self.assertEqual(res.returncode, 0, res.stdout)
                return res

            with mock.patch("opencore_legacy_patcher.sys_patch.sys_patch_helpers.subprocess_wrapper.run_as_root", side_effect=run_unprivileged):
                helpers.clear_amd_shader_caches({"AMDMTLBronzeDriver.bundle"}, target_data_mount=data_mount)

            for path in should_delete:
                self.assertFalse(path.exists(), f"Expected shader cache file to be deleted: {path}")
            for path in should_keep:
                self.assertTrue(path.exists(), f"Expected unrelated file to remain intact: {path}")

    def test_auto_patcher_installs_app_helper_symlink_and_launch_services_to_target_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_mount = Path(tmp) / "TargetData"
            preboot_mount = Path(tmp) / "TargetPreboot"
            assets_dir = Path(tmp) / "OCPBP"
            assets_dir.mkdir(parents=True)
            autopkg = assets_dir / "AutoPkg-Assets.pkg"
            autopkg.write_bytes(b"pkg")

            # GPUCompanionBundles kext + cryptex OS.dmg on target
            le_kext = data_mount / "Library/Extensions/LegacyKext.kext/Contents"
            _write_plist(le_kext / "Info.plist", {"CFBundleIdentifier": "org.test.Legacy", "GPUCompanionBundles": ["a"]})
            (preboot_mount / "TARGET-UUID-999/cryptex1/current").mkdir(parents=True)
            (preboot_mount / "TARGET-UUID-999/cryptex1/current/OS.dmg").write_bytes(b"os")

            c = _make_constants_for_host()
            c.launcher_script = None
            template_snapshot = Path(c.rsr_monitor_launch_daemon_path).read_bytes()

            captured_cmds = []

            def fake_rar(cmd, *args, **kwargs):
                cmd_s = [str(x) for x in cmd]
                captured_cmds.append(cmd_s)
                prog = os.path.basename(cmd_s[0])
                if prog == "pkgutil" and cmd_s[1] == "--expand-full":
                    expanded = Path(cmd_s[3])
                    app_src = expanded / "Payload/Library/Application Support/Dortania/OpenCore-Patcher.app/Contents/MacOS"
                    app_src.mkdir(parents=True)
                    (app_src / "OpenCore-Patcher").write_bytes(b"bin")
                    helper_src = expanded / "Payload/Library/PrivilegedHelperTools/com.dortania.opencore-legacy-patcher.privileged-helper"
                    helper_src.parent.mkdir(parents=True)
                    helper_src.write_bytes(b"helper")
                elif prog == "mkdir":
                    Path(cmd_s[-1]).mkdir(parents=True, exist_ok=True)
                elif prog == "rm":
                    target = Path(cmd_s[-1])
                    if target.is_symlink() or target.is_file():
                        target.unlink()
                    else:
                        shutil.rmtree(target, ignore_errors=True)
                elif prog == "mv":
                    Path(cmd_s[-1]).parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(cmd_s[-2], cmd_s[-1])
                elif prog == "cp" or prog == "ditto":
                    src = Path(cmd_s[-2])
                    dst = Path(cmd_s[-1])
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    if src.is_dir():
                        shutil.copytree(src, dst, dirs_exist_ok=True)
                    else:
                        shutil.copy2(src, dst)
                elif prog == "ln" and "-s" in cmd_s:
                    os.symlink(cmd_s[-2], cmd_s[-1])
                return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

            with mock.patch("opencore_legacy_patcher.sys_patch.auto_patcher.install.subprocess_wrapper.run_as_root", side_effect=fake_rar), \
                 mock.patch("opencore_legacy_patcher.sys_patch.auto_patcher.install.subprocess_wrapper.run_as_root_and_verify", side_effect=fake_rar):
                installer = InstallAutomaticPatchingServices(
                    c,
                    target_data_mount=data_mount,
                    preboot_mount=preboot_mount,
                    offline_assets_dir=assets_dir,
                )
                installer.install_auto_patcher_launch_agent(kdk_caching_needed=True)

            # OpenCore-Patcher.app, helper (+s), and /Applications symlink on target_data
            self.assertTrue((data_mount / "Library/Application Support/Dortania/OpenCore-Patcher.app/Contents/MacOS/OpenCore-Patcher").is_file())
            self.assertTrue((data_mount / "Library/PrivilegedHelperTools/com.dortania.opencore-legacy-patcher.privileged-helper").is_file())
            self.assertEqual(
                os.readlink(data_mount / "Applications/OpenCore-Patcher.app"),
                "/Library/Application Support/Dortania/OpenCore-Patcher.app",
            )
            self.assertFalse(any(os.path.basename(x[0]) == "installer" for x in captured_cmds))

            # LaunchAgents/Daemons on target_data
            self.assertTrue((data_mount / "Library/LaunchAgents/com.dortania.opencore-legacy-patcher.auto-patch.plist").is_file())
            self.assertTrue((data_mount / "Library/LaunchDaemons/com.dortania.opencore-legacy-patcher.macos-update.plist").is_file())
            self.assertTrue((data_mount / "Library/LaunchDaemons/com.dortania.opencore-legacy-patcher.os-caching.plist").is_file())
            rsr_mon = data_mount / "Library/LaunchDaemons/com.dortania.opencore-legacy-patcher.rsr-monitor.plist"
            self.assertTrue(rsr_mon.is_file())
            with rsr_mon.open("rb") as f:
                mon_plist = plistlib.load(f)
            self.assertEqual(mon_plist["WatchPaths"], ["/System/Volumes/Preboot/TARGET-UUID-999/cryptex1/current/OS.dmg"])
            self.assertEqual(mon_plist["ProgramArguments"], ["/bin/rm", "-Rfv", "/Library/Extensions/LegacyKext.kext"])
            # Original repo template plist untouched!
            self.assertEqual(Path(c.rsr_monitor_launch_daemon_path).read_bytes(), template_snapshot)


class PatchSysVolumeEndToEndOfflineTests(unittest.TestCase):
    def test_start_patch_offline_end_to_end_deferred_probe_and_unpatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            stage_sys = Path(tmp) / "stage_sys"
            data_root = Path(tmp) / "Target Data"
            preboot_root = Path(tmp) / "Target Preboot"
            assets_dir = Path(tmp) / "OCPBP"
            ub_dir = assets_dir / "Universal-Binaries"

            # Populate offline Universal-Binaries payloads needed by T1 Security Chip + Metal31001/Metallib
            (ub_dir / "13.6/usr/lib").mkdir(parents=True)
            (ub_dir / "13.6/usr/libexec").mkdir(parents=True)
            (ub_dir / "13.6/usr/standalone/firmware/nfrestore/firmware/fw").mkdir(parents=True)
            for d, names in {
                ub_dir / "13.6/usr/lib": ["libNFC_Comet.dylib", "libNFC_HAL.dylib", "libnfshared.dylib", "libnfshared.dylibOld.dylib", "libnfstorage.dylib", "libnfrestore.dylib", "libPN548_API.dylib"],
                ub_dir / "13.6/usr/libexec": ["biometrickitd", "nfcd", "nfrestore_service"],
                ub_dir / "13.6/usr/standalone/firmware/nfrestore/firmware/fw": ["PN549_FW_02_01_5A_rev88207.bin", "SN100V_FW_A3_01_01_81_rev127208.bin", "SN200V_FW_B1_02_01_86_rev127266.bin", "SN300V_FW_B0_02_01_22_rev129172.bin"],
            }.items():
                for n in names:
                    (d / n).write_bytes(b"bin")
            (ub_dir / "13.6/System/Library/PrivateFrameworks/EmbeddedOSInstall.framework").mkdir(parents=True)
            (ub_dir / "26.0-25G229/usr/libexec").mkdir(parents=True)
            (ub_dir / "26.0-25G229/usr/libexec/seld").write_bytes(b"seld")
            (ub_dir / "26.0-25G229/System/Library/PrivateFrameworks/LocalAuthenticationCore.framework").mkdir(parents=True)
            (ub_dir / "14.7.2-25/System/Library/PrivateFrameworks/NearField.framework").mkdir(parents=True)

            # Target System is initially unmounted; after RootVolumeMount.mount() it appears at stage_sys
            data_root.mkdir(parents=True)
            (data_root / "Library/Extensions").mkdir(parents=True)
            preboot_root.mkdir(parents=True)

            unmounted_group = TargetVolumeGroup(
                container_disk="disk3",
                system_identifier="disk3s1",
                volume_name="Macintosh HD",
                data_identifier="disk3s5",
                data_volume_name="Macintosh HD - Data",
                preboot_identifier="disk3s2",
                system_mount=None,
                data_mount=str(data_root),
                preboot_mount=str(preboot_root),
                filevault_enabled=True,
                data_locked=False,
                is_live_booted=False,
            )

            c = _make_constants_for_host(model="Macmini8,1")
            c.computer.t1_chip = True
            c.detected_os = os_data.os_data.sonoma.value  # Host Recovery differs from target Tahoe!
            c.detected_os_build = "23A000"
            c.detected_os_version = "14.0"
            c.target_vol = "disk3s1"
            c.offline_assets_dir = assets_dir
            c.wxpython_variant = False

            def fake_mount():
                # Materialize Tahoe 26.0 target system files when staging mount succeeds
                _write_plist(
                    stage_sys / "System/Library/CoreServices/SystemVersion.plist",
                    {"ProductVersion": "26.0", "ProductBuildVersion": "25A550"},
                )
                _write_plist(
                    stage_sys / "System/Library/Extensions/System.kext/Contents/Info.plist",
                    {"CFBundleVersion": "25.0.0"},
                )
                for p in (
                    "usr/lib",
                    "usr/libexec",
                    "usr/standalone/firmware/nfrestore/firmware/fw",
                    "System/Library/PrivateFrameworks",
                    "System/Library/Extensions",
                    "private/etc",
                ):
                    (stage_sys / p).mkdir(parents=True, exist_ok=True)
                psv.mount_obj.mount_path = str(stage_sys)
                psv.mount_obj.system_mount = str(stage_sys)
                psv.mount_obj.data_mount = str(data_root)
                psv.mount_obj.preboot_mount = str(preboot_root)
                return str(stage_sys)

            executed_cmds = []

            def fake_rar(cmd, *args, **kwargs):
                cmd_s = [str(x) for x in cmd]
                executed_cmds.append(cmd_s)
                prog = os.path.basename(cmd_s[0])
                if prog == "mkdir":
                    Path(cmd_s[-1]).mkdir(parents=True, exist_ok=True)
                elif prog == "rm":
                    target = Path(cmd_s[-1])
                    if target.is_symlink() or target.is_file():
                        target.unlink()
                    else:
                        shutil.rmtree(target, ignore_errors=True)
                elif prog in ("cp", "ditto"):
                    src = Path(cmd_s[-2])
                    dst = Path(cmd_s[-1])
                    if src.is_dir():
                        shutil.copytree(src, dst / src.name if (dst.is_dir() and prog == "cp" and not str(cmd_s[-1]).endswith(src.name)) else dst, dirs_exist_ok=True)
                    else:
                        dst_file = (dst / src.name) if dst.is_dir() else dst
                        dst_file.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(src, dst_file)
                elif prog == "rsync":
                    src = Path(cmd_s[-2].rstrip("/"))
                    dst = Path(cmd_s[-1].rstrip("/"))
                    shutil.copytree(src, dst / src.name, dirs_exist_ok=True)
                return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

            def fake_nvram(var, uuid=None, decode=False):
                if var == "OCLP-Settings":
                    return "-allow_fv -allow_amfi"
                return ""

            patches = [
                mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.utilities.check_if_root_is_apfs_snapshot", return_value=False),
                mock.patch("opencore_legacy_patcher.sys_patch.mount.APFSVolumeResolver.resolve_target", return_value=unmounted_group),
                mock.patch("opencore_legacy_patcher.sys_patch.patchsets.detect.utilities.get_nvram", side_effect=fake_nvram),
                mock.patch("opencore_legacy_patcher.sys_patch.patchsets.detect.utilities.csr_decode", return_value=False),
                mock.patch("opencore_legacy_patcher.sys_patch.patchsets.detect.utilities.check_secure_boot_level", return_value=False),
                mock.patch("opencore_legacy_patcher.sys_patch.patchsets.detect.amfi_detect.AmfiConfigurationDetection.check_config", return_value=True),
                mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.subprocess.run", return_value=subprocess.CompletedProcess([], 1, b"", b"")),
                mock.patch("opencore_legacy_patcher.sys_patch.sys_patch_helpers.subprocess_wrapper.run_as_root", side_effect=fake_rar),
                mock.patch("opencore_legacy_patcher.sys_patch.sys_patch_helpers.subprocess_wrapper.run_as_root_and_verify", side_effect=fake_rar),
                mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.subprocess_wrapper.run_as_root", side_effect=fake_rar),
                mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.subprocess_wrapper.run_as_root_and_verify", side_effect=fake_rar),
                mock.patch("opencore_legacy_patcher.sys_patch.utilities.files.subprocess_wrapper.run_as_root", side_effect=fake_rar),
                mock.patch("opencore_legacy_patcher.sys_patch.utilities.files.subprocess_wrapper.run_as_root_and_verify", side_effect=fake_rar),
                mock.patch("opencore_legacy_patcher.sys_patch.kernelcache.kernel_collection.boot_system.subprocess_wrapper.run_as_root", side_effect=fake_rar),
                mock.patch("opencore_legacy_patcher.sys_patch.kernelcache.kernel_collection.auxiliary.subprocess_wrapper.run_as_root", side_effect=fake_rar),
                mock.patch("opencore_legacy_patcher.sys_patch.kernelcache.kernel_collection.support.subprocess_wrapper.run_as_root", side_effect=fake_rar),
                mock.patch("opencore_legacy_patcher.sys_patch.mount.snapshot.subprocess_wrapper.run_as_root", side_effect=fake_rar),
                mock.patch("opencore_legacy_patcher.sys_patch.auto_patcher.install.subprocess_wrapper.run_as_root", side_effect=fake_rar),
                mock.patch("opencore_legacy_patcher.sys_patch.auto_patcher.install.subprocess_wrapper.run_as_root_and_verify", side_effect=fake_rar),
            ]
            with contextlib.ExitStack() as stack:
                for p in patches:
                    stack.enter_context(p)
                psv = sys_patch.PatchSysVolume("Macmini8,1", c)
                with mock.patch.object(psv.mount_obj, "mount", side_effect=fake_mount), \
                     mock.patch.object(psv.mount_obj, "unmount", return_value=True) as mock_unmount:
                    psv.start_patch()

                    self.assertTrue(c.root_patcher_succeeded)
                    self.assertEqual(psv._target_os, os_data.os_data.tahoe.value)
                    self.assertTrue((stage_sys / "usr/libexec/seld").is_file())
                    self.assertTrue((stage_sys / "System/Library/CoreServices/OpenCore-Legacy-Patcher.plist").is_file())
                    self.assertTrue((data_root / "Library/LaunchAgents/com.dortania.opencore-legacy-patcher.auto-patch.plist").is_file())
                    # Verify PatchType.EXECUTE `defaults write` rewrote `/Library/...` onto `data_root`
                    defaults_cmds = [x for x in executed_cmds if os.path.basename(x[0]) == "defaults"]
                    self.assertTrue(defaults_cmds)
                    self.assertEqual(defaults_cmds[0][2], str(data_root / "Library/Preferences/FeatureFlags/Domain/MessageProtection.plist"))
                    # Verify kmutil --new aux target-scoped to stage_sys and data_root
                    kmutil_cmds = [x for x in executed_cmds if x[0] == "/usr/bin/kmutil"]
                    self.assertTrue(kmutil_cmds)
                    self.assertIn(str(stage_sys / "System/Library/KernelCollections/BootKernelExtensions.kc"), kmutil_cmds[0])
                    self.assertIn(str(data_root / "Library/KernelCollections/AuxiliaryKernelExtensions.kc"), kmutil_cmds[0])
                    # Verify unmounted cleanly and dmg override cleaned up
                    mock_unmount.assert_called()
                    self.assertIsNone(c._payload_local_binaries_root_path_override)

                # Now test offline unpatch against the same target!
                c.root_patcher_succeeded = False
                skylight_dir = data_root / "Library/Application Support/SkyLightPlugins"
                skylight_dir.mkdir(parents=True)
                psv_unpatch = sys_patch.PatchSysVolume("Macmini8,1", c)
                with mock.patch.object(psv_unpatch.mount_obj, "mount", side_effect=lambda: (
                    setattr(psv_unpatch.mount_obj, "mount_path", str(stage_sys)) or str(stage_sys)
                )), mock.patch.object(psv_unpatch.mount_obj, "unmount", return_value=True) as mock_unpatch_unmount:
                    psv_unpatch.start_unpatch()

                self.assertTrue(c.root_patcher_succeeded)
                self.assertFalse(skylight_dir.exists())
                self.assertTrue(any("--last-sealed-snapshot" in x and str(stage_sys) in x for x in executed_cmds))
                mock_unpatch_unmount.assert_called()

    def test_start_patch_offline_with_kdk_metallib_rsrrepair_and_windowserver(self):
        with tempfile.TemporaryDirectory() as tmp:
            stage_sys = Path(tmp) / "stage_sys"
            data_root = Path(tmp) / "Target Data"
            preboot_root = Path(tmp) / "Target Preboot"
            assets_dir = Path(tmp) / "OCPBP"
            ub_dir = assets_dir / "Universal-Binaries"
            ub_dir.mkdir(parents=True)
            data_root.mkdir(parents=True)
            preboot_root.mkdir(parents=True)

            (assets_dir / "KDK.pkg").write_bytes(b"kdk")
            (assets_dir / "MetallibSupportPkg.pkg").write_bytes(b"metallib")
            (assets_dir / "AutoPkg-Assets.pkg").write_bytes(b"autopkg")
            rsr_src = Path(tmp) / "RSRRepair"
            rsr_src.write_bytes(b"rsr")

            ws_cache = data_root / "private/var/folders/11/22/C/WindowServer/com.apple.WindowServer"
            ws_cache.mkdir(parents=True)
            (ws_cache / "shader.cache").write_bytes(b"stale")

            _write_plist(
                stage_sys / "System/Library/CoreServices/SystemVersion.plist",
                {"ProductVersion": "15.2", "ProductBuildVersion": "24C101"},
            )
            _write_plist(
                stage_sys / "System/Library/Extensions/System.kext/Contents/Info.plist",
                {"CFBundleVersion": "24.2.0"},
            )
            (stage_sys / "System/Library/Extensions").mkdir(parents=True, exist_ok=True)
            (stage_sys / "System/Library/Frameworks/CoreDisplay.framework").mkdir(parents=True, exist_ok=True)
            (stage_sys / "private/etc").mkdir(parents=True, exist_ok=True)

            group = TargetVolumeGroup(
                container_disk="disk3",
                system_identifier="disk3s1",
                volume_name="Macintosh HD",
                data_identifier="disk3s5",
                data_volume_name="Macintosh HD - Data",
                preboot_identifier="disk3s2",
                system_mount=str(stage_sys),
                data_mount=str(data_root),
                preboot_mount=str(preboot_root),
                filevault_enabled=False,
                data_locked=False,
                is_live_booted=False,
            )

            gpu = device_probe.AMD(vendor_id=0x1002, device_id=0x6798, class_code=0x030000)
            c = _make_constants_for_host(model="MacPro6,1", gpus=[gpu])
            c.target_vol = str(stage_sys)
            c.offline_assets_dir = assets_dir
            c.wxpython_variant = False

            executed_cmds = []

            def fake_rar(cmd, *args, **kwargs):
                cmd_s = [str(x) for x in cmd]
                executed_cmds.append(cmd_s)
                prog = os.path.basename(cmd_s[0])
                if prog == "pkgutil" and cmd_s[1] == "--expand-full":
                    pkg_src = Path(cmd_s[2]).name
                    expanded = Path(cmd_s[3])
                    if "KDK" in pkg_src:
                        kdk_root = expanded / "Payload/Library/Developer/KDKs/KDK_15.2_24C101.kdk"
                        (kdk_root / "System/Library/Extensions/System.kext/PlugIns/Libkern.kext").mkdir(parents=True)
                        (kdk_root / "System/Library/Extensions/System.kext/PlugIns/Libkern.kext/Libkern").write_bytes(b"k")
                        _write_plist(
                            kdk_root / "System/Library/CoreServices/SystemVersion.plist",
                            {"ProductVersion": "15.2", "ProductBuildVersion": "24C101"},
                        )
                    elif "Metallib" in pkg_src:
                        ml_root = expanded / "Payload/Library/Application Support/Dortania/MetallibSupportPkg/15.2-24C101"
                        (ml_root / "System/Library/Frameworks/CoreDisplay.framework").mkdir(parents=True)
                        (ml_root / "System/Library/Frameworks/CoreDisplay.framework/default.metallib").write_bytes(b"ml")
                    elif "AutoPkg" in pkg_src:
                        app_dir = expanded / "Payload/Library/Application Support/Dortania/OpenCore-Patcher.app/Contents/MacOS"
                        app_dir.mkdir(parents=True)
                        (app_dir / "OpenCore-Patcher").write_bytes(b"app")
                elif prog == "mkdir":
                    Path(cmd_s[-1]).mkdir(parents=True, exist_ok=True)
                elif prog == "rm":
                    target = Path(cmd_s[-1])
                    if target.is_symlink() or target.is_file():
                        target.unlink()
                    else:
                        shutil.rmtree(target, ignore_errors=True)
                elif prog == "mv":
                    Path(cmd_s[-1]).parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(cmd_s[-2], cmd_s[-1])
                elif prog in ("cp", "ditto"):
                    src = Path(cmd_s[-2])
                    dst = Path(cmd_s[-1])
                    if src.is_dir():
                        shutil.copytree(src, dst, dirs_exist_ok=True)
                    else:
                        dst_file = (dst / src.name) if dst.is_dir() else dst
                        dst_file.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(src, dst_file)
                elif prog == "rsync":
                    src = Path(cmd_s[-2].rstrip("/"))
                    dst = Path(cmd_s[-1].rstrip("/"))
                    shutil.copytree(src, dst, dirs_exist_ok=True)
                elif prog == "ln" and "-s" in cmd_s:
                    os.symlink(cmd_s[-2], cmd_s[-1])
                return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

            patches = [
                mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.utilities.check_if_root_is_apfs_snapshot", return_value=False),
                mock.patch("opencore_legacy_patcher.sys_patch.mount.APFSVolumeResolver.resolve_target", return_value=group),
                mock.patch("opencore_legacy_patcher.sys_patch.patchsets.detect.utilities.get_nvram", return_value="-allow_fv -allow_amfi"),
                mock.patch("opencore_legacy_patcher.sys_patch.patchsets.detect.utilities.csr_decode", return_value=False),
                mock.patch("opencore_legacy_patcher.sys_patch.patchsets.detect.utilities.check_secure_boot_level", return_value=False),
                mock.patch("opencore_legacy_patcher.sys_patch.patchsets.detect.amfi_detect.AmfiConfigurationDetection.check_config", return_value=True),
                mock.patch("opencore_legacy_patcher.support.kdk_handler.network_handler.NetworkUtilities.verify_network_connection", return_value=False),
                mock.patch("opencore_legacy_patcher.support.metallib_handler.network_handler.NetworkUtilities.verify_network_connection", return_value=False),
                mock.patch("opencore_legacy_patcher.support.kdk_handler.subprocess.run", return_value=subprocess.CompletedProcess([], 1, b"", b"")),
                mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.subprocess.run", return_value=subprocess.CompletedProcess([], 1, b"", b"")),
                mock.patch("opencore_legacy_patcher.sys_patch.patchsets.detect.network_handler.NetworkUtilities.verify_network_connection", return_value=False),
                mock.patch.object(constants.Constants, "rsrrepair_userspace_path", new_callable=mock.PropertyMock, return_value=rsr_src),
                mock.patch("opencore_legacy_patcher.support.kdk_handler.KernelDebugKitObject._local_kdk_valid_legacy", return_value=True),
                mock.patch("opencore_legacy_patcher.support.kdk_handler.subprocess_wrapper.run_as_root", side_effect=fake_rar),
                mock.patch("opencore_legacy_patcher.support.metallib_handler.subprocess_wrapper.run_as_root", side_effect=fake_rar),
                mock.patch("opencore_legacy_patcher.sys_patch.utilities.kdk_merge.subprocess_wrapper.run_as_root", side_effect=fake_rar),
                mock.patch("opencore_legacy_patcher.sys_patch.utilities.files.subprocess_wrapper.run_as_root", side_effect=fake_rar),
                mock.patch("opencore_legacy_patcher.sys_patch.utilities.files.subprocess_wrapper.run_as_root_and_verify", side_effect=fake_rar),
                mock.patch("opencore_legacy_patcher.sys_patch.sys_patch_helpers.subprocess_wrapper.run_as_root", side_effect=fake_rar),
                mock.patch("opencore_legacy_patcher.sys_patch.sys_patch_helpers.subprocess_wrapper.run_as_root_and_verify", side_effect=fake_rar),
                mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.subprocess_wrapper.run_as_root", side_effect=fake_rar),
                mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.subprocess_wrapper.run_as_root_and_verify", side_effect=fake_rar),
                mock.patch("opencore_legacy_patcher.sys_patch.kernelcache.kernel_collection.boot_system.subprocess_wrapper.run_as_root", side_effect=fake_rar),
                mock.patch("opencore_legacy_patcher.sys_patch.kernelcache.kernel_collection.support.subprocess_wrapper.run_as_root", side_effect=fake_rar),
                mock.patch("opencore_legacy_patcher.sys_patch.mount.snapshot.subprocess_wrapper.run_as_root", side_effect=fake_rar),
                mock.patch("opencore_legacy_patcher.sys_patch.auto_patcher.install.subprocess_wrapper.run_as_root", side_effect=fake_rar),
                mock.patch("opencore_legacy_patcher.sys_patch.auto_patcher.install.subprocess_wrapper.run_as_root_and_verify", side_effect=fake_rar),
            ]
            with contextlib.ExitStack() as stack:
                for p in patches:
                    stack.enter_context(p)
                psv = sys_patch.PatchSysVolume("MacPro6,1", c)
                psv.patch_set_dictionary = {
                    "AMD Legacy GCN": {
                        PatchType.OVERWRITE_SYSTEM_VOLUME: {
                            "/System/Library/Frameworks/CoreDisplay.framework": {
                                "default.metallib": DynamicPatchset.MetallibSupportPkg,
                            },
                        },
                    },
                }
                psv.requires_metallib_caching = True
                psv._patch_root_vol()

            self.assertTrue(c.root_patcher_succeeded)
            # KDK and Metallib extracted onto target_data
            self.assertTrue((data_root / "Library/Developer/KDKs/KDK_15.2_24C101.kdk").is_dir())
            self.assertTrue((data_root / "Library/Application Support/Dortania/MetallibSupportPkg/15.2-24C101").is_dir())
            self.assertTrue((stage_sys / "System/Library/Frameworks/CoreDisplay.framework/default.metallib").is_file())
            # AMD shader cache unlock scoped to target_data, never setting chflags uchg
            find_cmds = [x for x in executed_cmds if x[0] == "/usr/bin/find"]
            self.assertTrue(any(str(data_root / "private/var/folders") in cmd and "nouchg" in cmd for cmd in find_cmds))
            self.assertFalse(any("uchg" in cmd for cmd in find_cmds))
            # Boot & System KC rebuilt against --volume-root stage_sys, and RSRRepair staged to private/etc/rc.server
            kmutil_cmds = [x for x in executed_cmds if x[0] == "/usr/bin/kmutil"]
            self.assertTrue(kmutil_cmds)
            self.assertIn("--volume-root", kmutil_cmds[0])
            self.assertIn(str(stage_sys), kmutil_cmds[0])
            self.assertTrue((stage_sys / "private/etc/rc.server").is_file())
            # OpenCore-Patcher.app, os-caching daemon, and LaunchAgent installed onto target_data
            self.assertTrue((data_root / "Library/Application Support/Dortania/OpenCore-Patcher.app/Contents/MacOS/OpenCore-Patcher").is_file())
            self.assertTrue((data_root / "Library/LaunchDaemons/com.dortania.opencore-legacy-patcher.os-caching.plist").is_file())
            self.assertTrue((data_root / "Library/LaunchAgents/com.dortania.opencore-legacy-patcher.auto-patch.plist").is_file())


class BroadwellGraphicsCacheAndSigningTests(unittest.TestCase):
    def test_adhoc_resign_macho_populates_text_exec_segment_fields(self):
        import struct

        text_fileoff = 0
        text_filesize = 0x2000
        cs_dataoff = 0x2000
        cs_datasize = 0x1000

        text_seg = struct.pack(
            "<II16sQQQQIIII",
            0x19,  # LC_SEGMENT_64
            72,
            b"__TEXT".ljust(16, b"\x00"),
            0,
            text_filesize,
            text_fileoff,
            text_filesize,
            5,
            5,
            0,
            0,
        )
        cs_cmd = struct.pack("<IIII", 0x1D, 16, cs_dataoff, cs_datasize)
        header = struct.pack(
            "<IIIIIIII",
            0xFEEDFACF,
            0x01000007,
            3,
            6,  # MH_DYLIB
            2,
            len(text_seg) + len(cs_cmd),
            0,
            0,
        )
        blob = bytearray(cs_dataoff + cs_datasize)
        blob[0:len(header)] = header
        blob[len(header):len(header) + len(text_seg)] = text_seg
        blob[len(header) + len(text_seg):len(header) + len(text_seg) + len(cs_cmd)] = cs_cmd

        sys_patch_helpers.SysPatchHelpers._adhoc_resign_macho(blob, "com.apple.libigc")

        cd_off = cs_dataoff + struct.unpack_from(">I", blob, cs_dataoff + 16)[0]
        vals = struct.unpack_from(">9I4B4I4Q", blob, cd_off)
        self.assertEqual(vals[0], 0xFADE0C02)
        self.assertEqual(vals[2], 0x20400)
        self.assertEqual(vals[3], 0x2)
        self.assertEqual(vals[18], text_fileoff)
        self.assertEqual(vals[19], text_filesize)
        self.assertEqual(vals[20], 0)

    def test_clear_broadwell_graphics_caches_targets_metal_and_icon_caches_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_root = Path(tmp) / "TargetData"
            should_delete = [
                data_root / "private/var/folders/zz/ws/C/com.apple.metal/16777236_4000/functions.data",
                data_root / "private/var/folders/zz/ws/C/WindowServer/com.apple.WindowServer/cache.bin",
                data_root / "private/var/folders/kq/usr/C/com.apple.dock/com.apple.metal/functions.data",
                data_root / "private/var/folders/kq/usr/C/com.apple.dock/com.apple.metalfe/fe.bin",
                data_root / "private/var/folders/kq/usr/C/com.apple.iconservicesagent/com.apple.iconservicesagent/com.apple.metal/f.data",
                data_root / "private/var/folders/kq/usr/C/com.apple.dock.iconcache",
                data_root / "private/var/folders/kq/usr/C/com.apple.iconservices/store.bin",
                data_root / "Library/Caches/com.apple.iconservices.store/item1",
            ]
            should_keep = [
                data_root / "private/var/folders/kq/usr/T/com.apple.iconservicesagent/tmpfile",
                data_root / "private/var/folders/kq/usr/C/com.apple.unrelated/data.bin",
                data_root / "Library/Caches/com.apple.unrelated/keep.bin",
            ]
            for p in should_delete + should_keep:
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(b"x")

            with mock.patch(
                "opencore_legacy_patcher.sys_patch.sys_patch_helpers.subprocess_wrapper.run_as_root",
                side_effect=lambda cmd, **kw: subprocess.run(cmd, **kw),
            ):
                sys_patch_helpers.SysPatchHelpers(_make_constants_for_host()).clear_broadwell_graphics_caches(
                    target_data_mount=data_root,
                )

            for p in should_delete:
                self.assertFalse(p.exists(), f"Expected cache removal: {p}")
            for p in should_keep:
                self.assertTrue(p.exists(), f"Unexpected removal: {p}")

    @staticmethod
    def _build_synthetic_bdw_libigc(dest: Path) -> None:
        import struct

        text_filesize = 0xA20000
        cs_dataoff = text_filesize
        cs_datasize = 0x20000
        text_seg = struct.pack(
            "<II16sQQQQIIII",
            0x19, 72, b"__TEXT".ljust(16, b"\x00"),
            0, text_filesize, 0, text_filesize, 5, 5, 0, 0,
        )
        cs_cmd = struct.pack("<IIII", 0x1D, 16, cs_dataoff, cs_datasize)
        header = struct.pack("<IIIIIIII", 0xFEEDFACF, 0x01000007, 3, 6, 2, len(text_seg) + len(cs_cmd), 0, 0)

        blob = bytearray(cs_dataoff + cs_datasize)
        blob[0:len(header)] = header
        blob[len(header):len(header) + len(text_seg)] = text_seg
        blob[len(header) + len(text_seg):len(header) + len(text_seg) + len(cs_cmd)] = cs_cmd

        # Populate expected HalfPromotion window, LLVM/vISA targets, and hook sites
        hp_orig = bytes.fromhex(
            "488b7ee8807f1000755f4885ff745a4889f3"
            "f6472120"
            "7416488b0380780801750d4c89f74889dee846000000eb3b"
        )
        blob[0x1D40DE:0x1D40DE + len(hp_orig)] = hp_orig
        for off, raw in (
            (0xA1DE00, "554889e5b8b00600"),
            (0xA1DE10, "554889e5b8c80600"),
            (0xA1F050, "554889e54157415641554154534883ec184189f6"),
            (0x7718A0, "554889e54157415641554154534883ec2848894dd0"),
            (0x0A3C69, "498d47604889442448"),
            (0x0A3F96, "498b7f28498b4760"),
            (0x0A4054, "488944244848895c2468"),
            (0x0A4B84, "498b4508488b78e8"),
            (0x0A5534, "4d8b67280f28842490000000"),
            (0x587580, "554889e54883e4f8488d3de17b7e00ff"),
            (0x46AA70, "554889e541574156534883e4f04883ec104189f7"),
            (0x4017F0, "554889e54157415641554154534883e4f04883ec3044894c241c4489"),
            (0x50D560, "554889e54157415641554154534883e4f04883ec3044894c240c4489"),
            (0x4029A0, "554889e54883e4f04489c04989cb4989"),
            (0x422240, "554889e54157415641554154534883e4f04883ec104989d7"),
            (0x4038A0, "554889e54157415641554154534883e4f04883ec104989fe"),
            (0x4E671D, "c7042408000000"),
            (0x4E6989, "488b7c24384489fe"),
        ):
            b = bytes.fromhex(raw)
            blob[off:off + len(b)] = b

        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(blob)

    def test_bdw_igc_patch_applies_all_fixes_idempotently_and_enforces_guards(self):
        with tempfile.TemporaryDirectory() as tmp:
            src_root = Path(tmp) / "Universal-Binaries"
            igc = src_root / "12.7.6/System/Library/Extensions/AppleIntelGraphicsShared.bundle/Contents/MacOS/libigc.dylib"
            self._build_synthetic_bdw_libigc(igc)

            helpers = sys_patch_helpers.SysPatchHelpers(_make_constants_for_host())
            helpers.bdw_igc_patch(src_root)

            patched = igc.read_bytes()
            self.assertEqual(patched[0x1D40F0:0x1D40F4], bytes.fromhex("837f2400"))
            self.assertEqual(patched[0x2800:0x280C], bytes.fromhex("4889f04885f60f84a3000000"))
            self.assertEqual(patched[0x0A3C69:0x0A3C72], bytes.fromhex("e842ecf5ff0f1f4000"))
            self.assertEqual(patched[0x0A5534:0x0A5540], bytes.fromhex("e847d4f5ff0f1f8000000000"))
            self.assertEqual(patched[0x29A0:0x29B0], bytes.fromhex("e8db4b580083f8020f8c893d4e00c704"))
            self.assertEqual(patched[0x4E671D:0x4E6724], bytes.fromhex("e97ec2b1ff6690"))
            self.assertEqual(patched[0x4E6989:0x4E6991], bytes.fromhex("e932c0b1ff0f1f00"))

            # Second pass is a no-op
            helpers.bdw_igc_patch(src_root)
            self.assertEqual(igc.read_bytes(), patched)

            # Non-zero cave guards and mismatched hook/target sites must fail loudly
            for corrupt_off in (0x2810, 0x0A4B84, 0x29B0, 0x4E6989, 0x46AA70):
                self._build_synthetic_bdw_libigc(igc)
                corrupt = bytearray(igc.read_bytes())
                corrupt[corrupt_off] ^= 0xFF
                igc.write_bytes(corrupt)
                with self.assertRaises(Exception):
                    helpers.bdw_igc_patch(src_root)

    def test_preflight_passes_broadwell_shared_bundle_version_to_bdw_igc_patch(self):
        from opencore_legacy_patcher.sys_patch.patchsets.hardware.graphics import intel_broadwell

        host_c = _make_constants_for_host("MacBookAir7,2")
        host_c.detected_os = os_data.os_data.tahoe.value
        host_c.detected_os_version = "26.7.3"
        host_c.detected_os_build = "25G342"
        bdw_patches = intel_broadwell.IntelBroadwell(
            os_data.os_data.tahoe.value, 7, "25G342", host_c
        )._model_specific_patches()

        with (
            mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.utilities.check_if_root_is_apfs_snapshot", return_value=False),
            _mock_root_volume_mount(),
            mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.kernelcache.KernelCacheSupport"),
            mock.patch.object(sys_patch.PatchSysVolume, "_clean_skylight_plugins"),
            mock.patch.object(sys_patch.PatchSysVolume, "_delete_nonmetal_enforcement"),
            mock.patch.object(sys_patch.PatchSysVolume, "_delete_nonmetal_defaults"),
            mock.patch.object(sys_patch.PatchSysVolume, "_merge_kdk_with_root"),
            mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.Path.exists", return_value=True),
            mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.sys_patch_helpers.SysPatchHelpers.angle_metal_compat_link_drivers"),
            mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.sys_patch_helpers.SysPatchHelpers.bdw_igc_patch") as bdw_mock,
        ):
            psv = sys_patch.PatchSysVolume(
                "MacBookAir7,2",
                host_c,
                hardware_details={
                    HardwarePatchsetSettings.KERNEL_DEBUG_KIT_REQUIRED: False,
                    HardwarePatchsetSettings.METALLIB_SUPPORT_PKG_REQUIRED: False,
                },
            )
            psv._preflight_checks(bdw_patches, "/tmp/src")
            bdw_mock.assert_called_once_with("/tmp/src", bundle_version="12.7.6")


class IntelIgilMaxWorkGroupSizePatchTests(unittest.TestCase):
    _SUFFIX = bytes.fromhex("ebe3488d9d20feffff48c743f8000000004889dfe8")
    _NOP12 = bytes.fromhex("90" * 12)
    _VARIANTS = (
        (
            "12.7.6",
            bytes.fromhex("4883c30849ffcf0f8512fcffffeb0e"),
            bytes.fromhex("488d3d115d0900e82d7af8ff"),
        ),
        (
            "11.7.10",
            bytes.fromhex("4883c30849ffcf0f8507fcffffeb0e"),
            bytes.fromhex("488d3d74b30900e83865f8ff"),
        ),
    )

    @staticmethod
    def _write_synthetic_igil(dest: Path, payload: bytes) -> None:
        import struct

        text_filesize = 0x4000
        cs_dataoff = text_filesize
        cs_datasize = 0x1000
        text_seg = struct.pack(
            "<II16sQQQQIIII",
            0x19, 72, b"__TEXT".ljust(16, b"\x00"),
            0, text_filesize, 0, text_filesize, 5, 5, 0, 0,
        )
        cs_cmd = struct.pack("<IIII", 0x1D, 16, cs_dataoff, cs_datasize)
        header = struct.pack("<IIIIIIII", 0xFEEDFACF, 0x01000007, 3, 6, 2, len(text_seg) + len(cs_cmd), 0, 0)

        blob = bytearray(cs_dataoff + cs_datasize)
        blob[0:len(header)] = header
        blob[len(header):len(header) + len(text_seg)] = text_seg
        blob[len(header) + len(text_seg):len(header) + len(text_seg) + len(cs_cmd)] = cs_cmd
        blob[0x1000:0x1000 + len(payload)] = payload

        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(blob)

    def test_intel_igil_patch_applies_idempotently_for_haswell_and_ivy_bridge_and_enforces_guards(self):
        import struct

        with tempfile.TemporaryDirectory() as tmp:
            src_root = Path(tmp) / "Universal-Binaries"
            helpers = sys_patch_helpers.SysPatchHelpers(_make_constants_for_host())

            for bundle_version, prefix, call_bytes in self._VARIANTS:
                igil = (
                    src_root
                    / bundle_version
                    / "System/Library/Extensions/AppleIntelGraphicsShared.bundle/Contents/MacOS/libIGIL-Metal.dylib"
                )
                with self.assertRaises(Exception):
                    helpers.intel_igil_max_work_group_size_patch(src_root, bundle_version=bundle_version)

                orig = prefix + call_bytes + self._SUFFIX
                expected_patched = prefix + self._NOP12 + self._SUFFIX
                self._write_synthetic_igil(igil, orig)

                helpers.intel_igil_max_work_group_size_patch(src_root, bundle_version=bundle_version)
                patched = igil.read_bytes()
                self.assertEqual(patched[0x1000:0x1000 + len(expected_patched)], expected_patched)

                # Verify embedded CS_ADHOC SHA-256 CodeDirectory and identifier
                cs_off = 0x4000
                cd_off = cs_off + struct.unpack_from(">I", patched, cs_off + 16)[0]
                cd_vals = struct.unpack_from(">9I4B4I4Q", patched, cd_off)
                self.assertEqual(cd_vals[0], 0xFADE0C02)
                self.assertEqual(cd_vals[3], 0x2)
                self.assertEqual(cd_vals[10], 2)  # SHA-256
                ident_start = cd_off + cd_vals[5]
                self.assertTrue(patched[ident_start:].startswith(b"libIGIL-Metal\x00"))

                # Second pass is a byte-for-byte no-op
                helpers.intel_igil_max_work_group_size_patch(src_root, bundle_version=bundle_version)
                self.assertEqual(igil.read_bytes(), patched)

                # Corrupted signature fails loudly
                corrupt = bytearray(orig)
                corrupt[len(prefix)] ^= 0xFF
                self._write_synthetic_igil(igil, bytes(corrupt))
                with self.assertRaises(Exception):
                    helpers.intel_igil_max_work_group_size_patch(src_root, bundle_version=bundle_version)

    def test_preflight_invokes_intel_igil_patch_for_haswell_and_ivy_bridge_only(self):
        from opencore_legacy_patcher.sys_patch.patchsets.hardware.graphics import (
            intel_broadwell,
            intel_haswell,
            intel_ivy_bridge,
        )

        cases = (
            (
                "MacBookPro11,3",
                os_data.os_data.sonoma.value,
                5,
                "23F79",
                lambda c: intel_haswell.IntelHaswell(os_data.os_data.sonoma.value, 5, "23F79", c)._model_specific_patches(),
                [mock.call("/tmp/src", bundle_version="12.7.6")],
            ),
            (
                "MacBookPro10,1",
                os_data.os_data.sonoma.value,
                5,
                "23F79",
                lambda c: intel_ivy_bridge.IntelIvyBridge(os_data.os_data.sonoma.value, 5, "23F79", c)._model_specific_patches(),
                [mock.call("/tmp/src", bundle_version="11.7.10")],
            ),
            (
                "MacBookAir7,2",
                os_data.os_data.tahoe.value,
                7,
                "25G342",
                lambda c: intel_broadwell.IntelBroadwell(os_data.os_data.tahoe.value, 7, "25G342", c)._model_specific_patches(),
                [],
            ),
        )

        for model, os_major, os_minor, os_build, build_patches, expected_calls in cases:
            host_c = _make_constants_for_host(model)
            host_c.detected_os = os_major
            host_c.detected_os_minor = os_minor
            host_c.detected_os_build = os_build
            patchset = build_patches(host_c)

            with (
                mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.utilities.check_if_root_is_apfs_snapshot", return_value=False),
                _mock_root_volume_mount(),
                mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.kernelcache.KernelCacheSupport"),
                mock.patch.object(sys_patch.PatchSysVolume, "_clean_skylight_plugins"),
                mock.patch.object(sys_patch.PatchSysVolume, "_delete_nonmetal_enforcement"),
                mock.patch.object(sys_patch.PatchSysVolume, "_delete_nonmetal_defaults"),
                mock.patch.object(sys_patch.PatchSysVolume, "_merge_kdk_with_root"),
                mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.Path.exists", return_value=True),
                mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.sys_patch_helpers.SysPatchHelpers.bdw_igc_patch"),
                mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.sys_patch_helpers.SysPatchHelpers.angle_metal_compat_link_drivers"),
                mock.patch(
                    "opencore_legacy_patcher.sys_patch.sys_patch.sys_patch_helpers.SysPatchHelpers.intel_igil_max_work_group_size_patch"
                ) as igil_mock,
            ):
                psv = sys_patch.PatchSysVolume(
                    model,
                    host_c,
                    hardware_details={
                        HardwarePatchsetSettings.KERNEL_DEBUG_KIT_REQUIRED: False,
                        HardwarePatchsetSettings.METALLIB_SUPPORT_PKG_REQUIRED: False,
                    },
                )
                psv._preflight_checks(patchset, "/tmp/src")
                self.assertEqual(igil_mock.call_args_list, expected_calls)


class AngleMetalCompatPatchTests(unittest.TestCase):
    @staticmethod
    def _write_synthetic_driver_bundle(
        bundle_dir: Path,
        exec_name: str,
        *,
        first_sect_off: int = 0x1000,
        extra_dylib_cmd: int = 0,
        extra_dylib_path: str = "",
        include_real_binary: bool = False,
        cd_flags: int | None = None,
    ) -> Path:
        import struct

        def make_macho() -> bytes:
            text_filesize = 0x4000
            cs_dataoff = text_filesize
            cs_datasize = 0x1000
            sect = struct.pack(
                "<16s16sQQIIIIIIII",
                b"__text".ljust(16, b"\x00"),
                b"__TEXT".ljust(16, b"\x00"),
                first_sect_off, 0x100, first_sect_off, 4, 0, 0, 0, 0, 0, 0,
            )
            seg = struct.pack(
                "<II16sQQQQIIII",
                0x19, 72 + len(sect), b"__TEXT".ljust(16, b"\x00"),
                0, text_filesize, 0, text_filesize, 5, 5, 1, 0,
            ) + sect
            cs_cmd = struct.pack("<IIII", 0x1D, 16, cs_dataoff, cs_datasize)
            cmds = bytearray(seg + cs_cmd)
            ncmds = 2
            if extra_dylib_path:
                raw = extra_dylib_path.encode("utf-8") + b"\x00"
                csz = (24 + len(raw) + 7) & ~7
                dc = bytearray(csz)
                struct.pack_into("<IIIIII", dc, 0, extra_dylib_cmd, csz, 24, 2, 0x100, 0x100)
                dc[24:24 + len(raw)] = raw
                cmds.extend(dc)
                ncmds += 1
            header = struct.pack("<IIIIIIII", 0xFEEDFACF, 0x01000007, 3, 8, ncmds, len(cmds), 0, 0)
            blob = bytearray(cs_dataoff + cs_datasize)
            blob[0:len(header)] = header
            blob[len(header):len(header) + len(cmds)] = cmds
            blob[first_sect_off:first_sect_off + 0x100] = b"\x90" * 0x100
            if cd_flags is not None:
                ident = exec_name.encode("utf-8") + b"\x00"
                cd_len = 40 + len(ident)
                cd = bytearray(cd_len)
                struct.pack_into(">IIII", cd, 0, 0xFADE0C02, cd_len, 0x20400, cd_flags)
                cd[37] = 2  # SHA-256
                cd[40:] = ident
                sb = struct.pack(">IIIII", 0xFADE0CC0, 20 + len(cd), 1, 0, 20) + cd
                blob[cs_dataoff:cs_dataoff + len(sb)] = sb
            return bytes(blob)

        (bundle_dir / "Contents/MacOS").mkdir(parents=True, exist_ok=True)
        (bundle_dir / "Contents/_CodeSignature").mkdir(parents=True, exist_ok=True)
        (bundle_dir / "Contents/Info.plist").write_bytes(b"<plist/>")
        (bundle_dir / "Contents/_CodeSignature/CodeResources").write_bytes(b"<plist/>")
        primary = bundle_dir / "Contents/MacOS" / exec_name
        primary.write_bytes(make_macho())
        if include_real_binary:
            (bundle_dir / "Contents/MacOS" / f"{exec_name}_real").write_bytes(make_macho())
        return primary

    def test_angle_metal_compat_link_drivers_links_idempotently_and_resigns(self):
        import struct

        with tempfile.TemporaryDirectory() as tmp:
            src_root = Path(tmp) / "Universal-Binaries"
            helpers = sys_patch_helpers.SysPatchHelpers(_make_constants_for_host())
            bundle_dir = src_root / "12.7.6-31001-24/System/Library/Extensions/AppleIntelBDWGraphicsMTLDriver.bundle"
            primary = self._write_synthetic_driver_bundle(
                bundle_dir,
                "AppleIntelBDWGraphicsMTLDriver",
                include_real_binary=True,
            )
            real_bin = bundle_dir / "Contents/MacOS/AppleIntelBDWGraphicsMTLDriver_real"
            orig_real = real_bin.read_bytes()

            linked = helpers.angle_metal_compat_link_drivers(
                src_root,
                {"AppleIntelBDWGraphicsMTLDriver.bundle": "12.7.6-31001-24"},
            )
            self.assertEqual(linked, [primary])
            # Nested _real binary stays untouched so bundle CodeResources seal remains valid
            self.assertEqual(real_bin.read_bytes(), orig_real)

            patched_primary = primary.read_bytes()
            self.assertIn(helpers.ANGLE_METAL_COMPAT_INSTALL_PATH.encode("utf-8"), patched_primary)
            _, _, _, _, ncmds, _, _, _ = struct.unpack_from("<IIIIIIII", patched_primary, 0)
            self.assertEqual(ncmds, 3)

            # Verify embedded CS_ADHOC CodeDirectory with 3 special slots and preserved identifier
            cs_off = 0x4000
            cd_off = cs_off + struct.unpack_from(">I", patched_primary, cs_off + 16)[0]
            cd_vals = struct.unpack_from(">9I4B4I4Q", patched_primary, cd_off)
            self.assertEqual(cd_vals[0], 0xFADE0C02)
            self.assertEqual(cd_vals[3], 0x2)
            self.assertEqual(cd_vals[6], 3)  # nSpecialSlots for bundle
            ident_start = cd_off + cd_vals[5]
            self.assertTrue(
                patched_primary[ident_start:].startswith(b"com.apple.driver.AppleIntelBDWGraphicsMTLDriver\x00")
            )

            # Second pass is a byte-for-byte no-op
            second = helpers.angle_metal_compat_link_drivers(
                src_root,
                {"AppleIntelBDWGraphicsMTLDriver.bundle": "12.7.6-31001-24"},
            )
            self.assertEqual(second, [])
            self.assertEqual(primary.read_bytes(), patched_primary)
            self.assertTrue(
                helpers.angle_metal_compat_has_adhoc_drivers(
                    src_root,
                    {"AppleIntelBDWGraphicsMTLDriver.bundle": "12.7.6-31001-24"},
                )
            )

            # Pre-linked CA-signed driver (PatchCraft PSP 0.0.3) is untouched and reports non-ad-hoc
            ca_bundle = src_root / "12.7.6-31001-25/System/Library/Extensions/AppleIntelBDWGraphicsMTLDriver.bundle"
            ca_primary = self._write_synthetic_driver_bundle(
                ca_bundle,
                "AppleIntelBDWGraphicsMTLDriver",
                extra_dylib_cmd=0x80000018,
                extra_dylib_path=helpers.ANGLE_METAL_COMPAT_INSTALL_PATH,
                cd_flags=0x0,
            )
            ca_orig = ca_primary.read_bytes()
            self.assertEqual(
                helpers.angle_metal_compat_link_drivers(
                    src_root,
                    {"AppleIntelBDWGraphicsMTLDriver.bundle": "12.7.6-31001-25"},
                ),
                [],
            )
            self.assertEqual(ca_primary.read_bytes(), ca_orig)
            self.assertFalse(
                helpers.angle_metal_compat_has_adhoc_drivers(
                    src_root,
                    {"AppleIntelBDWGraphicsMTLDriver.bundle": "12.7.6-31001-25"},
                )
            )

            # Insufficient header slack raises loudly
            tight_bundle = src_root / "tight/System/Library/Extensions/GeForceMTLDriver.bundle"
            self._write_synthetic_driver_bundle(tight_bundle, "GeForceMTLDriver", first_sect_off=0xD0)
            with self.assertRaises(Exception):
                helpers.angle_metal_compat_link_drivers(src_root, {"GeForceMTLDriver.bundle": "tight"})

            # Conflicting strong LC_LOAD_DYLIB raises loudly
            conflict_bundle = src_root / "conflict/System/Library/Extensions/GeForceMTLDriver.bundle"
            self._write_synthetic_driver_bundle(
                conflict_bundle,
                "GeForceMTLDriver",
                extra_dylib_cmd=0xC,
                extra_dylib_path=helpers.ANGLE_METAL_COMPAT_INSTALL_PATH,
            )
            with self.assertRaises(Exception):
                helpers.angle_metal_compat_link_drivers(src_root, {"GeForceMTLDriver.bundle": "conflict"})

    def test_install_angle_metal_compat_dylib_prefers_staged_ca_signed_and_falls_back_to_adhoc(self):
        with tempfile.TemporaryDirectory() as tmp:
            src_root = Path(tmp) / "Universal-Binaries"
            mount_root = Path(tmp) / "Mount"
            c = _make_constants_for_host()
            helpers = sys_patch_helpers.SysPatchHelpers(c)

            staged_dylib = src_root / helpers.ANGLE_METAL_COMPAT_PSP_RELPATH
            staged_dylib.parent.mkdir(parents=True, exist_ok=True)
            staged_dylib.write_bytes(
                AmdGcnTahoeCompatAndAdhocAmfiTests._build_signed_macho("org.anglemetalfixup.libAngleMetalCompat", b"", cd_flags=0x0)
            )

            with mock.patch("opencore_legacy_patcher.sys_patch.sys_patch_helpers.subprocess_wrapper.run_as_root_and_verify") as run_mock:
                is_adhoc = helpers.install_angle_metal_compat_dylib(mount_root, source_files_path=src_root)
                self.assertFalse(is_adhoc)
                cmds = [call.args[0] for call in run_mock.call_args_list]
                dest = str(mount_root / "System/Library/PrivateFrameworks/libAngleMetalCompat.dylib")
                self.assertEqual(cmds[0], ["/usr/bin/ditto", str(staged_dylib), dest])
                self.assertEqual(cmds[1], ["/bin/chmod", "755", dest])
                self.assertEqual(cmds[2], ["/usr/sbin/chown", "root:wheel", dest])

            # Without staged PSP dylib (e.g. upstream Dortania PSP), falls back to ad-hoc bundled copy
            empty_src = Path(tmp) / "Dortania-Universal-Binaries"
            empty_src.mkdir()
            with mock.patch("opencore_legacy_patcher.sys_patch.sys_patch_helpers.subprocess_wrapper.run_as_root_and_verify") as run_mock:
                is_adhoc = helpers.install_angle_metal_compat_dylib(mount_root, source_files_path=empty_src)
                self.assertTrue(is_adhoc)
                cmds = [call.args[0] for call in run_mock.call_args_list]
                dest = str(mount_root / "System/Library/PrivateFrameworks/libAngleMetalCompat.dylib")
                self.assertEqual(cmds[0], ["/usr/bin/ditto", str(c.angle_metal_compat_dylib_path), dest])

    def test_preflight_and_execute_patchset_wire_angle_metal_compat_for_mac1_drivers_only(self):
        import copy
        from opencore_legacy_patcher.sys_patch.patchsets.hardware.graphics import (
            intel_haswell,
            nvidia_kepler,
        )

        host_c = _make_constants_for_host("MacBookPro11,3")
        host_c.detected_os = os_data.os_data.sequoia.value
        host_c.detected_os_minor = 8
        host_c.detected_os_build = "24H326"
        mac1_patches = {
            **intel_haswell.IntelHaswell(os_data.os_data.sequoia.value, 8, "24H326", host_c)._model_specific_patches(),
            **nvidia_kepler.NvidiaKepler(os_data.os_data.sequoia.value, 8, "24H326", host_c)._model_specific_patches(),
        }

        with (
            mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.utilities.check_if_root_is_apfs_snapshot", return_value=False),
            _mock_root_volume_mount(),
            mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.kernelcache.KernelCacheSupport"),
            mock.patch.object(sys_patch.PatchSysVolume, "_clean_skylight_plugins"),
            mock.patch.object(sys_patch.PatchSysVolume, "_delete_nonmetal_enforcement"),
            mock.patch.object(sys_patch.PatchSysVolume, "_delete_nonmetal_defaults"),
            mock.patch.object(sys_patch.PatchSysVolume, "_merge_kdk_with_root"),
            mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.Path.exists", return_value=True),
            mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.sys_patch_helpers.SysPatchHelpers.intel_igil_max_work_group_size_patch", return_value=False),
            mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.sys_patch_helpers.SysPatchHelpers.angle_metal_compat_link_drivers", return_value=[]) as link_mock,
            mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.sys_patch_helpers.SysPatchHelpers.angle_metal_compat_has_adhoc_drivers", return_value=False),
            mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.sys_patch_helpers.SysPatchHelpers.install_angle_metal_compat_dylib", return_value=False) as install_mock,
            mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.sys_patch_helpers.SysPatchHelpers.clear_amd_shader_caches"),
            mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.sys_patch_helpers.SysPatchHelpers.clear_graphics_caches"),
            mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.sys_patch_helpers.SysPatchHelpers.unlock_window_server_caching"),
            mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.install_new_file"),
            mock.patch.object(sys_patch.PatchSysVolume, "_write_patchset"),
        ):
            psv = sys_patch.PatchSysVolume(
                "MacBookPro11,3",
                host_c,
                hardware_details={
                    HardwarePatchsetSettings.KERNEL_DEBUG_KIT_REQUIRED: False,
                    HardwarePatchsetSettings.METALLIB_SUPPORT_PKG_REQUIRED: False,
                },
            )
            psv._execute_patchset(copy.deepcopy(mac1_patches))
            link_mock.assert_called_once_with(
                str(host_c.payload_local_binaries_root_path),
                {
                    "AppleIntelHD5000GraphicsMTLDriver.bundle": "12.7.6-3802-24",
                    "GeForceMTLDriver.bundle": "12.0 Beta 6-3802-24",
                },
            )
            install_mock.assert_called_once_with(
                psv.mount_location,
                source_files_path=str(host_c.payload_local_binaries_root_path),
            )
            # CA-signed drivers + CA-signed staged dylib keep Custom Signature intact
            self.assertFalse(psv._userspace_adhoc_patched)

            # Fallback ad-hoc dylib flips _userspace_adhoc_patched before _write_patchset
            install_mock.return_value = True
            psv._execute_patchset(copy.deepcopy(mac1_patches))
            self.assertTrue(psv._userspace_adhoc_patched)

            link_mock.reset_mock()
            install_mock.reset_mock()
            psv._execute_patchset({"AMD Polaris": {}})
            link_mock.assert_not_called()
            install_mock.assert_not_called()


class AmdTahoeSelectorPatchTests(unittest.TestCase):
    _VEGA_MTL_IOSURF_ORIG = bytes.fromhex("459048894424100f57c00f11042489dfbe02010000b9010000004531c04531c9e893f526")
    _VEGA_MTL_ACQ_ORIG = bytes.fromhex("100f57c00f11042441b90c00000089c7be0501000031d231c9e884de2c00498b45006641")
    _VEGA_GL_IOSURF_ORIG = bytes.fromhex("24184c896424100f57c00f11042489c7be020100004c89eab9010000004531c04531c9e8")
    _NAVI_MTL_IOSURF_ORIG = bytes.fromhex("459048894424100f57c00f11042489dfbe02010000b9010000004531c04531c9e86d8926")
    _NAVI_MTL_ACQ_ORIG = bytes.fromhex("100f57c00f11042441b90c00000089c7be0501000031d231c9e8ac743a00498b45006641")
    _NAVI_GL_IOSURF_ORIG = bytes.fromhex("24184c896424100f57c00f11042489c7be020100004c89eab9010000004531c04531c9e8")
    _VEGA_KEXT_IOSURF_ORIG = bytes.fromhex("0000027522498b86e0000000488b401081b8a400000076303234750b498186c8000000000400005b415e")

    @staticmethod
    def _write_synthetic_macho(dest: Path, payloads: list[tuple[int, bytes]]) -> None:
        import struct

        text_filesize = 0x4000
        cs_dataoff = text_filesize
        cs_datasize = 0x1000
        text_seg = struct.pack(
            "<II16sQQQQIIII",
            0x19, 72, b"__TEXT".ljust(16, b"\x00"),
            0, text_filesize, 0, text_filesize, 5, 5, 0, 0,
        )
        cs_cmd = struct.pack("<IIII", 0x1D, 16, cs_dataoff, cs_datasize)
        header = struct.pack("<IIIIIIII", 0xFEEDFACF, 0x01000007, 3, 6, 2, len(text_seg) + len(cs_cmd), 0, 0)

        blob = bytearray(cs_dataoff + cs_datasize)
        blob[0:len(header)] = header
        blob[len(header):len(header) + len(text_seg)] = text_seg
        blob[len(header) + len(text_seg):len(header) + len(text_seg) + len(cs_cmd)] = cs_cmd
        for off, raw in payloads:
            blob[off:off + len(raw)] = raw

        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(blob)

    def _build_synthetic_amd_tree(self, src_root: Path) -> dict[str, Path]:
        files = {
            "vega_mtl": (
                src_root / "12.5-25/System/Library/Extensions/AMDRadeonX5000MTLDriver.bundle/Contents/MacOS/AMDRadeonX5000MTLDriver",
                [(0x1000, self._VEGA_MTL_ACQ_ORIG), (0x2000, self._VEGA_MTL_IOSURF_ORIG)],
            ),
            "vega_gl": (
                src_root / "12.5-25/System/Library/Extensions/AMDRadeonX5000GLDriver.bundle/Contents/MacOS/AMDRadeonX5000GLDriver",
                [(0x1000, self._VEGA_GL_IOSURF_ORIG)],
            ),
            "navi_mtl": (
                src_root / "12.5-25/System/Library/Extensions/AMDRadeonX6000MTLDriver.bundle/Contents/MacOS/AMDRadeonX6000MTLDriver",
                [(0x1000, self._NAVI_MTL_ACQ_ORIG), (0x2000, self._NAVI_MTL_IOSURF_ORIG)],
            ),
            "navi_gl": (
                src_root / "12.5-25/System/Library/Extensions/AMDRadeonX6000GLDriver.bundle/Contents/MacOS/AMDRadeonX6000GLDriver",
                [(0x1000, self._NAVI_GL_IOSURF_ORIG)],
            ),
        }
        for path, payloads in files.values():
            self._write_synthetic_macho(path, payloads)
        return {k: v[0] for k, v in files.items()}

    def test_amd_tahoe_selector_patch_gating_resigning_idempotency_and_guards(self):
        import struct

        with tempfile.TemporaryDirectory() as tmp:
            src_root = Path(tmp) / "Universal-Binaries"
            files = self._build_synthetic_amd_tree(src_root)
            helpers = sys_patch_helpers.SysPatchHelpers(_make_constants_for_host())

            # Vega-only leaves Navi binaries untouched
            vega_mtl_orig = files["vega_mtl"].read_bytes()
            navi_mtl_orig = files["navi_mtl"].read_bytes()
            navi_gl_orig = files["navi_gl"].read_bytes()
            helpers.amd_tahoe_selector_patch(src_root, patch_vega=True, patch_navi=False)

            vega_mtl_patched = files["vega_mtl"].read_bytes()
            self.assertNotEqual(vega_mtl_patched, vega_mtl_orig)
            self.assertEqual(vega_mtl_patched[0x1000 + 16:0x1000 + 21], bytes.fromhex("be06010000"))
            self.assertEqual(vega_mtl_patched[0x2000 + 16:0x2000 + 21], bytes.fromhex("be03010000"))
            self.assertEqual(files["vega_gl"].read_bytes()[0x1000 + 16:0x1000 + 21], bytes.fromhex("be03010000"))
            self.assertEqual(files["navi_mtl"].read_bytes(), navi_mtl_orig)
            self.assertEqual(files["navi_gl"].read_bytes(), navi_gl_orig)

            # Verify valid ad-hoc CodeDirectory superblob on Vega Metal driver
            self.assertEqual(struct.unpack_from(">I", vega_mtl_patched, 0x4000)[0], 0xFADE0CC0)
            cd_off = 0x4000 + struct.unpack_from(">I", vega_mtl_patched, 0x4000 + 16)[0]
            self.assertEqual(struct.unpack_from(">I", vega_mtl_patched, cd_off)[0], 0xFADE0C02)

            # Full pass patches Navi and leaves Vega unchanged (idempotent)
            helpers.amd_tahoe_selector_patch(src_root)
            self.assertEqual(files["vega_mtl"].read_bytes(), vega_mtl_patched)
            navi_mtl_patched = files["navi_mtl"].read_bytes()
            self.assertEqual(navi_mtl_patched[0x1000 + 16:0x1000 + 21], bytes.fromhex("be06010000"))
            self.assertEqual(navi_mtl_patched[0x2000 + 16:0x2000 + 21], bytes.fromhex("be03010000"))
            self.assertEqual(files["navi_gl"].read_bytes()[0x1000 + 16:0x1000 + 21], bytes.fromhex("be03010000"))

            # Second full pass is a no-op
            helpers.amd_tahoe_selector_patch(src_root)
            self.assertEqual(files["navi_mtl"].read_bytes(), navi_mtl_patched)

            # Corrupted signature must raise loudly
            files["vega_gl"].write_bytes(b"\x00" * 0x5000)
            with self.assertRaises(Exception):
                helpers.amd_tahoe_selector_patch(src_root, patch_vega=True, patch_navi=False)

    def test_preflight_invokes_amd_tahoe_selector_patch_only_on_tahoe(self):
        from opencore_legacy_patcher.sys_patch.patchsets.hardware.graphics import (
            amd_legacy_gcn,
            amd_navi,
            amd_polaris,
            amd_vega,
        )

        # Verify expected VADriver2 sources on Tahoe across AMD patchsets
        c = _make_constants_for_host()
        c.computer.cpu = types.SimpleNamespace(leafs=["SSE4.2"])
        expected_va = (
            (amd_vega.AMDVega, ["SSE4.2"], "12.5"),
            (amd_navi.AMDNavi, ["SSE4.2"], "12.5"),
            (amd_polaris.AMDPolaris, ["SSE4.2"], "12.5"),
            (amd_legacy_gcn.AMDLegacyGCN, ["SSE4.2"], "12.7.6"),
            (amd_legacy_gcn.AMDLegacyGCN, ["AVX2"], "12.7.6-GCN"),
        )
        for cls, leafs, expected in expected_va:
            c.computer.cpu = types.SimpleNamespace(leafs=leafs)
            patches = cls(os_data.os_data.tahoe.value, 7, "25G342", c).patches()
            va_ver = next(
                v[PatchType.OVERWRITE_SYSTEM_VOLUME]["/System/Library/Extensions"]["AMDRadeonVADriver2.bundle"]
                for k, v in patches.items()
                if PatchType.OVERWRITE_SYSTEM_VOLUME in v
                and "/System/Library/Extensions" in v[PatchType.OVERWRITE_SYSTEM_VOLUME]
                and "AMDRadeonVADriver2.bundle" in v[PatchType.OVERWRITE_SYSTEM_VOLUME]["/System/Library/Extensions"]
            )
            self.assertEqual(va_ver, expected, f"{cls.__name__} ({leafs}) selected {va_ver} instead of {expected}")

        # Verify _preflight_checks gating on Tahoe vs Sequoia
        for xnu_major, os_ver, build, patch_name, expected_calls in (
            (os_data.os_data.tahoe.value, "26.7.3", "25G342", "AMD Vega", [mock.call("/tmp/src", patch_vega=True, patch_navi=False)]),
            (os_data.os_data.tahoe.value, "26.7.3", "25G342", "AMD Navi", [mock.call("/tmp/src", patch_vega=False, patch_navi=True)]),
            (os_data.os_data.sequoia.value, "15.0", "24A000", "AMD Vega", []),
        ):
            host_c = _make_constants_for_host()
            host_c.detected_os = xnu_major
            host_c.detected_os_version = os_ver
            host_c.detected_os_build = build
            with (
                mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.utilities.check_if_root_is_apfs_snapshot", return_value=False),
                _mock_root_volume_mount(),
                mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.kernelcache.KernelCacheSupport"),
                mock.patch.object(sys_patch.PatchSysVolume, "_clean_skylight_plugins"),
                mock.patch.object(sys_patch.PatchSysVolume, "_delete_nonmetal_enforcement"),
                mock.patch.object(sys_patch.PatchSysVolume, "_delete_nonmetal_defaults"),
                mock.patch.object(sys_patch.PatchSysVolume, "_merge_kdk_with_root"),
                mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.sys_patch_helpers.SysPatchHelpers.amd_tahoe_selector_patch") as patch_mock,
            ):
                psv = sys_patch.PatchSysVolume(
                    "MacPro5,1",
                    host_c,
                    hardware_details={
                        HardwarePatchsetSettings.KERNEL_DEBUG_KIT_REQUIRED: False,
                        HardwarePatchsetSettings.METALLIB_SUPPORT_PKG_REQUIRED: False,
                    },
                )
                psv._preflight_checks({patch_name: {}}, "/tmp/src")
                self.assertEqual(patch_mock.call_args_list, expected_calls)

    def test_amd_vega_iosurface_patch_resigns_bundle_idempotent_and_guards(self):
        import hashlib
        import struct

        with tempfile.TemporaryDirectory() as tmp:
            src_root = Path(tmp) / "Universal-Binaries"
            kext_dir = src_root / "12.5-23.4/System/Library/Extensions/AMDRadeonX5000.kext"
            kext_bin = kext_dir / "Contents/MacOS/AMDRadeonX5000"
            self._write_synthetic_macho(kext_bin, [(0x1000, self._VEGA_KEXT_IOSURF_ORIG)])

            info_plist = kext_dir / "Contents/Info.plist"
            info_plist.write_bytes(b"<plist><dict><key>CFBundleIdentifier</key></dict></plist>")
            code_res = kext_dir / "Contents/_CodeSignature/CodeResources"
            code_res.parent.mkdir(parents=True, exist_ok=True)
            code_res.write_bytes(b"<plist><dict><key>rules</key><dict/></dict></plist>")

            helpers = sys_patch_helpers.SysPatchHelpers(_make_constants_for_host())
            orig_bytes = kext_bin.read_bytes()
            helpers.amd_vega_iosurface_patch(src_root)

            patched_bytes = kext_bin.read_bytes()
            self.assertNotEqual(patched_bytes, orig_bytes)
            # 0xa4 -> 0x80 inside cmpl $0x34323076, 0x80(%rax)
            self.assertEqual(patched_bytes[0x1000 + 18], 0x80)

            # Verify special slots -3 (CodeResources), -2 (Requirements=0), -1 (Info.plist)
            cd_off = 0x4000 + struct.unpack_from(">I", patched_bytes, 0x4000 + 16)[0]
            magic, _, _, _, hash_offset, _, n_special_slots, *_ = struct.unpack_from(">8I", patched_bytes, cd_off)
            self.assertEqual(magic, 0xFADE0C02)
            self.assertEqual(n_special_slots, 3)
            slot_base = cd_off + hash_offset - 3 * 32
            self.assertEqual(patched_bytes[slot_base:slot_base + 32], hashlib.sha256(code_res.read_bytes()).digest())
            self.assertEqual(patched_bytes[slot_base + 32:slot_base + 64], bytes(32))
            self.assertEqual(patched_bytes[slot_base + 64:slot_base + 96], hashlib.sha256(info_plist.read_bytes()).digest())

            # Second invocation is byte-for-byte identical
            helpers.amd_vega_iosurface_patch(src_root)
            self.assertEqual(kext_bin.read_bytes(), patched_bytes)

            # Corrupted binary must raise loudly
            kext_bin.write_bytes(b"\x00" * 0x5000)
            with self.assertRaises(Exception):
                helpers.amd_vega_iosurface_patch(src_root)

    def test_preflight_invokes_amd_vega_iosurface_patch_only_for_23_4_kext(self):
        cases = (
            (
                {
                    "AMD Vega": {
                        PatchType.OVERWRITE_SYSTEM_VOLUME: {
                            "/System/Library/Extensions": {"AMDRadeonX5000.kext": "12.5-23.4"},
                        },
                    },
                },
                True,
            ),
            (
                {
                    "AMD Vega": {
                        PatchType.OVERWRITE_SYSTEM_VOLUME: {
                            "/System/Library/Extensions": {"AMDRadeonX5000.kext": "12.5-23"},
                        },
                    },
                },
                False,
            ),
            (
                {
                    "AMD Vega": {
                        PatchType.OVERWRITE_SYSTEM_VOLUME: {
                            "/System/Library/Extensions": {"AMDRadeonX5000.kext": "12.5"},
                        },
                    },
                },
                False,
            ),
            (
                {
                    "AMD Navi": {
                        PatchType.OVERWRITE_SYSTEM_VOLUME: {
                            "/System/Library/Extensions": {"AMDRadeonX6000.kext": "12.5-23.4"},
                        },
                    },
                },
                False,
            ),
        )
        with tempfile.TemporaryDirectory() as tmp:
            src_root = Path(tmp) / "Universal-Binaries"
            for ver in ("12.5-23.4", "12.5-23", "12.5"):
                (src_root / f"{ver}/System/Library/Extensions/AMDRadeonX5000.kext").mkdir(parents=True, exist_ok=True)
            (src_root / "12.5-23.4/System/Library/Extensions/AMDRadeonX6000.kext").mkdir(parents=True, exist_ok=True)

            for patchset, expect_called in cases:
                host_c = _make_constants_for_host()
                host_c.detected_os = os_data.os_data.sequoia.value
                host_c.detected_os_version = "15.0"
                host_c.detected_os_build = "24A000"
                with (
                    self.subTest(patchset=list(patchset.keys())[0]),
                    mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.utilities.check_if_root_is_apfs_snapshot", return_value=False),
                    _mock_root_volume_mount(),
                    mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.kernelcache.KernelCacheSupport"),
                    mock.patch.object(sys_patch.PatchSysVolume, "_clean_skylight_plugins"),
                    mock.patch.object(sys_patch.PatchSysVolume, "_delete_nonmetal_enforcement"),
                    mock.patch.object(sys_patch.PatchSysVolume, "_delete_nonmetal_defaults"),
                    mock.patch.object(sys_patch.PatchSysVolume, "_merge_kdk_with_root"),
                    mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.sys_patch_helpers.SysPatchHelpers.amd_vega_iosurface_patch") as vega_mock,
                ):
                    psv = sys_patch.PatchSysVolume(
                        "MacPro5,1",
                        host_c,
                        hardware_details={
                            HardwarePatchsetSettings.KERNEL_DEBUG_KIT_REQUIRED: False,
                            HardwarePatchsetSettings.METALLIB_SUPPORT_PKG_REQUIRED: False,
                        },
                    )
                    psv._preflight_checks(patchset, str(src_root))
                    expected_calls = [mock.call(str(src_root))] if expect_called else []
                    self.assertEqual(vega_mock.call_args_list, expected_calls)

    def test_execute_patchset_amd_shader_cache_and_unlock_gating(self):
        import copy

        cases = (
            (
                "legacy_gcn_extended",
                ["SSE4.2"],
                {
                    "AMD Legacy GCN": {},
                    "AMD Legacy GCN Extended": {
                        PatchType.OVERWRITE_SYSTEM_VOLUME: {
                            "/System/Library/Extensions": {"AMDMTLBronzeDriver.bundle": "12.7.6-GCN-Extended-25"},
                        },
                    },
                },
                True,
                {"AMDMTLBronzeDriver.bundle"},
            ),
            ("legacy_gcn_avx2_slim", ["AVX2"], {"AMD Legacy GCN": {}}, True, set()),
            (
                "vega",
                ["SSE4.2"],
                {
                    "AMD Vega": {
                        PatchType.OVERWRITE_SYSTEM_VOLUME: {
                            "/System/Library/Extensions": {"AMDRadeonX5000MTLDriver.bundle": "12.5-25"},
                        },
                    },
                },
                True,
                {"AMDRadeonX5000MTLDriver.bundle"},
            ),
            (
                "navi",
                ["SSE4.2"],
                {
                    "AMD Navi": {
                        PatchType.OVERWRITE_SYSTEM_VOLUME: {
                            "/System/Library/Extensions": {"AMDRadeonX6000MTLDriver.bundle": "12.5-25"},
                        },
                    },
                },
                True,
                {"AMDRadeonX6000MTLDriver.bundle"},
            ),
            (
                "polaris_metal_avx2_mbp133",
                ["AVX2"],
                {
                    "AMD Polaris": {
                        PatchType.OVERWRITE_SYSTEM_VOLUME: {
                            "/System/Library/Extensions": {"AMDMTLBronzeDriver.bundle": "12.5-GCN-SKL-25"},
                        },
                    },
                },
                True,
                {"AMDMTLBronzeDriver.bundle"},
            ),
            (
                "polaris_fb_only",
                ["AVX2"],
                {
                    "AMD Polaris": {
                        PatchType.OVERWRITE_SYSTEM_VOLUME: {
                            "/System/Library/Extensions": {"AMD9500Controller.kext": "13.5.2"},
                        },
                    },
                },
                True,
                {"AMD9500Controller.kext"},
            ),
            ("non_amd", ["AVX2"], {"Intel Broadwell": {}}, False, set()),
        )
        for label, leafs, patchset, expect_unlock, expected_drivers in cases:
            host_c = _make_constants_for_host()
            host_c.computer.cpu = types.SimpleNamespace(leafs=leafs)
            host_c.detected_os = os_data.os_data.tahoe.value
            host_c.detected_os_version = "26.7.3"
            host_c.detected_os_build = "25G342"
            with (
                self.subTest(label=label),
                mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.utilities.check_if_root_is_apfs_snapshot", return_value=False),
                _mock_root_volume_mount(),
                mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.kernelcache.KernelCacheSupport") as kc_mock,
                mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.install_new_file"),
                mock.patch.object(sys_patch.PatchSysVolume, "_preflight_checks", side_effect=lambda p, _s: p),
                mock.patch.object(sys_patch.PatchSysVolume, "_resolve_metallib_support_pkg", return_value="/tmp/metallib"),
                mock.patch.object(sys_patch.PatchSysVolume, "_write_patchset"),
                mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.sys_patch_helpers.SysPatchHelpers.unlock_window_server_caching") as unlock_mock,
                mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.sys_patch_helpers.SysPatchHelpers.clear_amd_shader_caches") as clear_mock,
                mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.sys_patch_helpers.SysPatchHelpers.clear_graphics_caches"),
            ):
                kc_mock.return_value.add_auxkc_support.side_effect = lambda _f, _s, _i, dest: dest
                psv = sys_patch.PatchSysVolume(
                    "MacPro5,1",
                    host_c,
                    hardware_details={
                        HardwarePatchsetSettings.KERNEL_DEBUG_KIT_REQUIRED: False,
                        HardwarePatchsetSettings.METALLIB_SUPPORT_PKG_REQUIRED: False,
                    },
                )
                psv._execute_patchset(copy.deepcopy(patchset))
                self.assertEqual(unlock_mock.called, expect_unlock)
                clear_mock.assert_called_once_with(expected_drivers, target_data_mount=None)


class Metal3802AndKeplerPatchsetTests(unittest.TestCase):
    @staticmethod
    def _legacy_mbp113_manifest(oclp_version: str = "v2.5.1") -> dict:
        return {
            "OpenCore Legacy Patcher": oclp_version,
            "PatcherSupportPkg": "v1.9.7",
            "Metal 3802 Common": {
                PatchType.MERGE_SYSTEM_VOLUME.value: {
                    "/System/Library/Frameworks": {"Metal.framework": "12.5-3802-23"},
                    "/System/Library/PrivateFrameworks": {
                        "GPUCompiler.framework": "12.7.6-3802",
                        "MTLCompiler.framework": "12.7.6-3802",
                    },
                },
                PatchType.OVERWRITE_SYSTEM_VOLUME.value: {
                    "/System/Library/Sandbox/Profiles": {"com.apple.mtlcompilerservice.sb": "12.5-3802"},
                },
            },
            "Metal 3802 Common Extended": {
                PatchType.MERGE_SYSTEM_VOLUME.value: {
                    "/System/Library/Frameworks": {
                        "CoreImage.framework": "14.0 Beta 3",
                        "Metal.framework": "13.2.1-23",
                    },
                },
            },
        }

    @staticmethod
    def _slimmed_3802_manifest(oclp_version: str = "v3.0.0-rc.5-patchcraft") -> dict:
        return {
            "OpenCore Legacy Patcher": oclp_version,
            "PatcherSupportPkg": "v2.0.9",
            "Metal 3802 Common": {
                PatchType.OVERWRITE_SYSTEM_VOLUME.value: {
                    "/System/Library/Frameworks/Metal.framework/Versions/A/XPCServices": {
                        "MTLCompilerService.xpc": "14.8.9-3802",
                    },
                },
                PatchType.MERGE_SYSTEM_VOLUME.value: {
                    "/System/Library/PrivateFrameworks/GPUCompiler.framework/Versions": {"3802": "12.7.6"},
                    "/System/Library/PrivateFrameworks/MTLCompiler.framework/Versions": {"3802": "12.7.6"},
                    "/System/Library/PrivateFrameworks/MTLCompiler.framework/Versions/3802/Libraries": {
                        "libMTLCompilerRestore.dylib": "14.8.9-3802",
                    },
                },
            },
        }

    def test_parse_oclp_release_version_handles_prerelease_and_fork_tags(self):
        import packaging.version
        from opencore_legacy_patcher.sys_patch.patchsets.base import BasePatchset

        cases = (
            ("v2.4.0", "2.4.0"),
            ("v2.5.0", "2.5.0"),
            ("v2.5.1", "2.5.1"),
            ("v3.0.0", "3.0.0"),
            ("v3.0.0n", "3.0.0"),
            ("v3.0.0-rc.5", "3.0.0"),
            ("v3.0.0-rc.5-patchcraft", "3.0.0"),
            (None, None),
            ("custom-dev-build", None),
        )
        for raw, expected in cases:
            parsed = BasePatchset.parse_oclp_release_version(raw)
            if expected is None:
                self.assertIsNone(parsed, msg=raw)
            else:
                self.assertEqual(parsed, packaging.version.Version(expected), msg=raw)

    def test_metal_3802_hardware_classes_wire_requires_unpatch(self):
        from opencore_legacy_patcher.sys_patch.patchsets.hardware.graphics import (
            intel_haswell,
            intel_ivy_bridge,
            nvidia_kepler,
        )

        host_c = _make_constants_for_host()
        host_c.detected_os = os_data.os_data.sonoma.value
        host_c.detected_os_version = "14.8.7"
        host_c.detected_os_build = "23J520"

        classes = (
            intel_ivy_bridge.IntelIvyBridge,
            intel_haswell.IntelHaswell,
            nvidia_kepler.NvidiaKepler,
        )
        legacy_251 = self._legacy_mbp113_manifest("v2.5.1")
        legacy_300_pre_slim = self._legacy_mbp113_manifest("v3.0.0-rc.4-patchcraft")
        slimmed = self._slimmed_3802_manifest("v3.0.0-rc.5-patchcraft")

        for cls in classes:
            for xnu_major in (
                os_data.os_data.ventura.value,
                os_data.os_data.sonoma.value,
                os_data.os_data.sequoia.value,
                os_data.os_data.tahoe.value,
            ):
                hw = cls(xnu_major, 0, "23J520", host_c)
                self.assertTrue(hw.requires_unpatch(legacy_251), msg=f"{cls.__name__} {xnu_major} v2.5.1")
                self.assertTrue(hw.requires_unpatch(legacy_300_pre_slim), msg=f"{cls.__name__} {xnu_major} pre-slim")
                self.assertFalse(hw.requires_unpatch(slimmed), msg=f"{cls.__name__} {xnu_major} slimmed")
                self.assertFalse(hw.requires_unpatch({}), msg=f"{cls.__name__} {xnu_major} empty")

            hw_monterey = cls(os_data.os_data.monterey.value, 6, "21G115", host_c)
            self.assertFalse(hw_monterey.requires_unpatch(legacy_251), msg=f"{cls.__name__} monterey")

    def test_detect_mbp113_sonoma_blocks_repatching_on_legacy_3802_and_includes_sandbox_profile(self):
        igpu = device_probe.Intel(0x8086, 0x0D26, class_code=0x030000, name="IGPU")
        dgpu = device_probe.NVIDIA(0x10DE, 0x0FE9, class_code=0x030000, name="GFX0")
        wifi = device_probe.Broadcom(0x14E4, 0x43A0, class_code=0x028000, name="ARPT")

        for label, manifest, expected_repatch_blocked in (
            ("legacy_250", self._legacy_mbp113_manifest("v2.5.0"), True),
            ("legacy_251", self._legacy_mbp113_manifest("v2.5.1"), True),
            ("slimmed_300_rc", self._slimmed_3802_manifest("v3.0.0-rc.5-patchcraft"), False),
        ):
            with self.subTest(label=label), tempfile.TemporaryDirectory() as tmp:
                sys_root = Path(tmp) / "TargetSys"
                data_root = Path(tmp) / "TargetData"
                data_root.mkdir(parents=True)
                _write_plist(
                    sys_root / "System/Library/CoreServices/SystemVersion.plist",
                    {"ProductVersion": "14.8.7", "ProductBuildVersion": "23J520"},
                )
                _write_plist(
                    sys_root / "System/Library/CoreServices/OpenCore-Legacy-Patcher.plist",
                    manifest,
                )

                host_c = _make_constants_for_host("MacBookPro11,3", gpus=[igpu, dgpu])
                host_c.detected_os = os_data.os_data.sonoma.value
                host_c.detected_os_minor = 6
                host_c.detected_os_build = "23J520"
                host_c.detected_os_version = "14.8.7"
                host_c.computer.wifi = wifi
                host_c.computer.pcie_webcam = True

                with (
                    mock.patch("opencore_legacy_patcher.sys_patch.patchsets.detect.utilities.get_nvram", return_value=""),
                    mock.patch("opencore_legacy_patcher.sys_patch.patchsets.detect.utilities.csr_decode", return_value=False),
                    mock.patch("opencore_legacy_patcher.sys_patch.patchsets.detect.utilities.check_secure_boot_level", return_value=False),
                    mock.patch("opencore_legacy_patcher.sys_patch.patchsets.detect.amfi_detect.AmfiConfigurationDetection.check_config", return_value=True),
                    mock.patch("opencore_legacy_patcher.sys_patch.patchsets.detect.network_handler.NetworkUtilities.verify_network_connection", return_value=True),
                ):
                    det = HardwarePatchsetDetection(
                        host_c,
                        xnu_major=os_data.os_data.sonoma.value,
                        xnu_minor=6,
                        os_build="23J520",
                        os_version="14.8.7",
                        target_root=sys_root,
                        target_data=data_root,
                    )
                self.assertEqual(
                    det.device_properties[HardwarePatchsetValidation.REPATCHING_NOT_SUPPORTED],
                    expected_repatch_blocked,
                )
                sandbox_profiles = det.patches["Nvidia Kepler"][PatchType.OVERWRITE_SYSTEM_VOLUME].get(
                    "/System/Library/Sandbox/Profiles",
                    {},
                )
                self.assertEqual(sandbox_profiles.get("nsattributedstringagent.sb"), "26.0-25G229")

    def test_kepler_sandbox_profile_gated_to_sonoma_plus(self):
        from opencore_legacy_patcher.sys_patch.patchsets.hardware.graphics import nvidia_kepler

        dgpu = device_probe.NVIDIA(0x10DE, 0x0FE9, class_code=0x030000, name="GFX0")
        for xnu_major, xnu_minor, expect_sandbox in (
            (os_data.os_data.monterey.value, 6, False),
            (os_data.os_data.ventura.value, 7, False),
            (os_data.os_data.sonoma.value, 6, True),
            (os_data.os_data.sequoia.value, 5, True),
            (os_data.os_data.tahoe.value, 7, True),
        ):
            host_c = _make_constants_for_host("MacBookPro11,3", gpus=[dgpu])
            host_c.detected_os = xnu_major
            hw = nvidia_kepler.NvidiaKepler(xnu_major, xnu_minor, "23J520", host_c)
            ow = hw.patches()["Nvidia Kepler"][PatchType.OVERWRITE_SYSTEM_VOLUME]
            if expect_sandbox:
                self.assertIn("/System/Library/Sandbox/Profiles", ow, msg=xnu_major)
                self.assertEqual(ow["/System/Library/Sandbox/Profiles"]["nsattributedstringagent.sb"], "26.0-25G229")
            else:
                self.assertNotIn("/System/Library/Sandbox/Profiles", ow, msg=xnu_major)

    def test_wireless_requires_unpatch_handles_prerelease_and_versions(self):
        from opencore_legacy_patcher.sys_patch.patchsets.hardware.networking import (
            legacy_wireless,
            modern_wireless,
        )

        host_c = _make_constants_for_host()
        lw_sonoma = legacy_wireless.LegacyWireless(os_data.os_data.sonoma.value, 6, "23J520", host_c)
        self.assertTrue(lw_sonoma.requires_unpatch({"OpenCore Legacy Patcher": "v2.4.0"}))
        self.assertTrue(lw_sonoma.requires_unpatch({"OpenCore Legacy Patcher": "v2.4.1"}))
        self.assertFalse(lw_sonoma.requires_unpatch({"OpenCore Legacy Patcher": "v2.5.0"}))
        self.assertFalse(lw_sonoma.requires_unpatch({"OpenCore Legacy Patcher": "v2.5.1"}))
        self.assertFalse(lw_sonoma.requires_unpatch({"OpenCore Legacy Patcher": "v3.0.0-rc.5-patchcraft"}))
        self.assertFalse(lw_sonoma.requires_unpatch({}))

        for xnu in (os_data.os_data.sonoma.value, os_data.os_data.sequoia.value, os_data.os_data.tahoe.value):
            mw = modern_wireless.ModernWireless(xnu, 6, "23J520", host_c)
            for old_key in (
                "Modern Wireless",
                "Modern Wireless Common",
                "Modern Wireless Extended",
                "Legacy Wireless",
                "Legacy Wireless Extended",
            ):
                self.assertTrue(mw.requires_unpatch({"OpenCore Legacy Patcher": "v2.5.1", old_key: {}}))
            self.assertFalse(mw.requires_unpatch({"OpenCore Legacy Patcher": "v3.0.0", "Modern Wireless Coexistence": {}}))
            self.assertFalse(mw.requires_unpatch({}))

        mw_sonoma = modern_wireless.ModernWireless(os_data.os_data.sonoma.value, 6, "23J520", host_c)
        self.assertEqual(mw_sonoma.patches(), {})
        mw_sequoia = modern_wireless.ModernWireless(os_data.os_data.sequoia.value, 7, "24G200", host_c)
        self.assertIn("Modern Wireless Coexistence", mw_sequoia.patches())

        mw_ventura = modern_wireless.ModernWireless(os_data.os_data.ventura.value, 7, "22H000", host_c)
        self.assertFalse(mw_ventura.requires_unpatch({"OpenCore Legacy Patcher": "v2.4.1", "Modern Wireless": {}}))

        lw_big_sur = legacy_wireless.LegacyWireless(os_data.os_data.big_sur.value, 7, "20G000", host_c)
        self.assertFalse(lw_big_sur.requires_unpatch({"OpenCore Legacy Patcher": "v2.4.1", "Legacy Wireless": {}}))

    def test_modern_wireless_coexistence_install_dirs_permissions_and_unpatch_cleanup(self):
        from opencore_legacy_patcher.sys_patch.patchsets.hardware.networking import modern_wireless
        from opencore_legacy_patcher.sys_patch.utilities import files as patch_files

        with tempfile.TemporaryDirectory() as tmp:
            data_root = Path(tmp) / "TargetData"
            sys_root = Path(tmp) / "TargetSys"
            src_root = Path(tmp) / "Universal-Binaries"
            (src_root / "LegacyWiFi/Library/PrivilegedHelperTools").mkdir(parents=True)
            (src_root / "LegacyWiFi/Library/LaunchDaemons").mkdir(parents=True)
            (src_root / "LegacyWiFi/Library/PrivilegedHelperTools/legacycoexd").write_bytes(b"bin")
            (src_root / "LegacyWiFi/Library/LaunchDaemons/org.oclp.legacycoexd.plist").write_text("<plist/>")
            data_root.mkdir(parents=True)
            sys_root.mkdir(parents=True)

            host_c = _make_constants_for_host("MacBookPro14,1")
            host_c.detected_os = os_data.os_data.tahoe.value
            host_c._payload_local_binaries_root_path_override = src_root

            mw = modern_wireless.ModernWireless(os_data.os_data.tahoe.value, 7, "25G342", host_c)
            patchset = mw.patches()

            cmds = []

            def fake_rar(cmd, *args, **kwargs):
                cmd_s = [str(x) for x in cmd]
                cmds.append(cmd_s)
                prog = os.path.basename(cmd_s[0])
                if prog == "mkdir":
                    Path(cmd_s[-1]).mkdir(parents=True, exist_ok=True)
                elif prog in ("cp", "ditto"):
                    src = Path(cmd_s[-2])
                    dst = Path(cmd_s[-1])
                    dst_file = (dst / src.name) if dst.is_dir() else dst
                    dst_file.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, dst_file)
                elif prog == "rm":
                    target = Path(cmd_s[-1])
                    if target.is_file():
                        target.unlink()
                    elif target.is_dir():
                        shutil.rmtree(target, ignore_errors=True)
                return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

            mount_obj = mock.Mock()
            mount_obj.is_offline_target = True
            mount_obj.root_volume_identifier = "disk3s1"
            mount_obj.data_mount = str(data_root)
            mount_obj.preboot_mount = ""
            mount_obj.volume_group = types.SimpleNamespace(system_mount=str(sys_root))

            with (
                mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.utilities.check_if_root_is_apfs_snapshot", return_value=False),
                mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.RootVolumeMount", return_value=mount_obj),
                mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.kernelcache.KernelCacheSupport") as kc_cls,
                mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.APFSSnapshot") as snap_cls,
                mock.patch.object(sys_patch.PatchSysVolume, "_preflight_checks", side_effect=lambda p, _s: p),
                mock.patch.object(sys_patch.PatchSysVolume, "_write_patchset"),
                mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.subprocess_wrapper.run_as_root", side_effect=fake_rar),
                mock.patch("opencore_legacy_patcher.sys_patch.utilities.files.subprocess_wrapper.run_as_root", side_effect=fake_rar),
                mock.patch("opencore_legacy_patcher.sys_patch.utilities.files.subprocess_wrapper.run_as_root_and_verify", side_effect=fake_rar),
                mock.patch("opencore_legacy_patcher.sys_patch.sys_patch_helpers.subprocess_wrapper.run_as_root", side_effect=fake_rar),
                mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.sys_patch_helpers.SysPatchHelpers.unlock_window_server_caching") as unlock_mock,
            ):
                kc_cls.return_value.add_auxkc_support.side_effect = lambda _f, _s, _i, dest: dest
                snap_cls.return_value.revert_snapshot.return_value = True
                psv = sys_patch.PatchSysVolume(
                    "MacBookPro14,1",
                    host_c,
                    hardware_details={
                        HardwarePatchsetSettings.KERNEL_DEBUG_KIT_REQUIRED: False,
                        HardwarePatchsetSettings.METALLIB_SUPPORT_PKG_REQUIRED: False,
                    },
                )
                psv._execute_patchset(patchset)

                coex_bin = data_root / "Library/PrivilegedHelperTools/legacycoexd"
                coex_plist = data_root / "Library/LaunchDaemons/org.oclp.legacycoexd.plist"
                self.assertTrue(coex_bin.is_file())
                self.assertTrue(coex_plist.is_file())
                self.assertTrue(any(c[:3] == ["/bin/chmod", "1755", str(coex_bin.parent)] for c in cmds))
                self.assertTrue(any(c[:3] == ["/bin/chmod", "644", str(coex_plist)] for c in cmds))
                self.assertTrue(any(c[:3] == ["/bin/chmod", "755", str(coex_bin)] for c in cmds))

                psv._unpatch_root_vol()
                self.assertFalse(coex_bin.exists())
                self.assertFalse(coex_plist.exists())
                unlock_mock.assert_called_once_with(target_data_mount=str(data_root))

        # Direct fix_permissions check on LaunchDaemons plist
        with mock.patch("opencore_legacy_patcher.sys_patch.utilities.files.subprocess_wrapper.run_as_root_and_verify") as rv:
            patch_files.fix_permissions("/Library/LaunchDaemons/org.oclp.legacycoexd.plist")
            self.assertEqual(rv.call_args_list[0].args[0][:2], ["/bin/chmod", "644"])

    def test_sonoma_modern_wireless_repatch_blocked_preserves_display_notice(self):
        with tempfile.TemporaryDirectory() as tmp:
            sys_root = Path(tmp) / "TargetSys"
            data_root = Path(tmp) / "TargetData"
            data_root.mkdir(parents=True)
            _write_plist(
                sys_root / "System/Library/CoreServices/SystemVersion.plist",
                {"ProductVersion": "14.8.7", "ProductBuildVersion": "23J520"},
            )
            _write_plist(
                sys_root / "System/Library/Extensions/System.kext/Contents/Info.plist",
                {"CFBundleVersion": "23.6.0"},
            )
            _write_plist(
                sys_root / "System/Library/CoreServices/OpenCore-Legacy-Patcher.plist",
                {"OpenCore Legacy Patcher": "v2.5.1", "Modern Wireless Common": {"Placeholder": True}},
            )

            wifi = device_probe.Broadcom(vendor_id=0x14E4, device_id=0x43BA, class_code=0x028000)
            wifi.chipset = device_probe.Broadcom.Chipsets.AirportBrcmNIC
            c = _make_constants_for_host("MacBookPro14,1")
            c.detected_os = os_data.os_data.sonoma.value
            c.detected_os_minor = 6
            c.detected_os_build = "23J520"
            c.detected_os_version = "14.8.7"
            c.computer.wifi = wifi

            with mock.patch("opencore_legacy_patcher.sys_patch.mount.APFSVolumeResolver.resolve_target", side_effect=RuntimeError("no diskutil")), \
                 mock.patch("opencore_legacy_patcher.sys_patch.patchsets.detect.utilities.get_nvram", return_value="-allow_fv"), \
                 mock.patch("opencore_legacy_patcher.sys_patch.patchsets.detect.utilities.csr_decode", return_value=False), \
                 mock.patch("opencore_legacy_patcher.sys_patch.patchsets.detect.utilities.check_secure_boot_level", return_value=False), \
                 mock.patch("opencore_legacy_patcher.sys_patch.patchsets.detect.amfi_detect.AmfiConfigurationDetection.check_config", return_value=True):
                det = HardwarePatchsetDetection(
                    c,
                    xnu_major=os_data.os_data.sonoma.value,
                    xnu_minor=6,
                    os_build="23J520",
                    os_version="14.8.7",
                    target_root=sys_root,
                    target_data=data_root,
                )
                self.assertNotIn("Networking: Modern Wireless Coexistence", det.device_properties)
                self.assertEqual(det.patches, {})
                self.assertTrue(det.device_properties[HardwarePatchsetValidation.REPATCHING_NOT_SUPPORTED])
                self.assertTrue(det.device_properties[HardwarePatchsetValidation.PATCHING_NOT_POSSIBLE])
                self.assertFalse(det.device_properties[HardwarePatchsetValidation.UNPATCHING_NOT_POSSIBLE])

    def test_sys_patch_display_checks_patchset_keys_for_new_patches_needed(self):
        install_wx_stubs_if_needed()
        from opencore_legacy_patcher.wx_gui import gui_sys_patch_display

        with tempfile.TemporaryDirectory() as tmp:
            plist_path = Path(tmp) / "OpenCore-Legacy-Patcher.plist"
            _write_plist(
                plist_path,
                {
                    "OpenCore Legacy Patcher": "v3.0.0",
                    "Commit URL": "https://github.com/cook0001/OpenCore-Legacy-Patcher/commit/abc",
                    "Modern Wireless Common": {"Placeholder": True},
                },
            )

            c = _make_constants_for_host("MacBookPro14,1")
            c.commit_info = ("release", "2026-12-01", "https://github.com/cook0001/OpenCore-Legacy-Patcher/commit/abc")
            c.computer.oclp_sys_url = c.commit_info[2]

            panel = gui_sys_patch_display.SysPatchDisplayPanel.__new__(gui_sys_patch_display.SysPatchDisplayPanel)
            panel.constants = c

            device_props = {
                "Networking: Modern Wireless": True,
                HardwarePatchsetValidation.REPATCHING_NOT_SUPPORTED: False,
            }

            with mock.patch("opencore_legacy_patcher.wx_gui.gui_sys_patch_display.Path", return_value=plist_path):
                self.assertFalse(panel._check_if_new_patches_needed(device_props, {"Modern Wireless Common": {}}))
                self.assertTrue(panel._check_if_new_patches_needed(device_props, {"Modern Wireless Common": {}, "Modern Wireless Extended": {}}))
                self.assertTrue(
                    panel._check_if_new_patches_needed(
                        {
                            "Networking: Modern Wireless": True,
                            HardwarePatchsetValidation.REPATCHING_NOT_SUPPORTED: True,
                        },
                        {"Modern Wireless Common": {}},
                    )
                )

    def test_execute_patchset_clears_graphics_caches_for_metal_3802(self):
        host_c = _make_constants_for_host()
        host_c.detected_os = os_data.os_data.sonoma.value
        host_c.detected_os_version = "14.8.7"
        host_c.detected_os_build = "23J520"
        with (
            mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.utilities.check_if_root_is_apfs_snapshot", return_value=False),
            _mock_root_volume_mount(),
            mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.kernelcache.KernelCacheSupport"),
            mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.install_new_file"),
            mock.patch.object(sys_patch.PatchSysVolume, "_preflight_checks", side_effect=lambda p, _s: p),
            mock.patch.object(sys_patch.PatchSysVolume, "_write_patchset"),
            mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.sys_patch_helpers.SysPatchHelpers.clear_graphics_caches") as cache_mock,
        ):
            psv = sys_patch.PatchSysVolume(
                "MacBookPro11,3",
                host_c,
                hardware_details={
                    HardwarePatchsetSettings.KERNEL_DEBUG_KIT_REQUIRED: False,
                    HardwarePatchsetSettings.METALLIB_SUPPORT_PKG_REQUIRED: False,
                },
            )
            psv._execute_patchset({"Metal 3802 Common": {}})
            self.assertEqual(cache_mock.call_count, 1)

    def test_clean_auxiliary_kc_logs_failed_stale_kext_relocation(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_root = Path(tmp) / "TargetData"
            stale_kext = data_root / "Library/Extensions/AppleMobileDevice.kext"
            stale_kext.mkdir(parents=True)
            old_ts = 1553000000  # 2019-03-19
            os.utime(stale_kext, (old_ts, old_ts))

            kc = KernelCacheSupport(
                mount_location_data=str(data_root),
                detected_os=os_data.os_data.sonoma.value,
                skip_root_kmutil_requirement=True,
                mount_location=str(Path(tmp) / "TargetSys"),
            )
            fail_proc = subprocess.CompletedProcess(["/bin/mv"], 1, b"Operation not permitted\n")
            with (
                mock.patch(
                    "opencore_legacy_patcher.sys_patch.kernelcache.kernel_collection.support.subprocess_wrapper.run_as_root",
                    return_value=fail_proc,
                ),
                mock.patch(
                    "opencore_legacy_patcher.sys_patch.kernelcache.kernel_collection.support.subprocess_wrapper.log",
                ) as log_mock,
                self.assertLogs(level="INFO") as cm,
            ):
                kc.clean_auxiliary_kc()

            self.assertTrue(any("Failed to relocate AppleMobileDevice.kext" in line for line in cm.output))
            log_mock.assert_called_once_with(fail_proc)


class AmdGcnTahoeCompatAndAdhocAmfiTests(unittest.TestCase):
    @staticmethod
    def _build_signed_macho(identifier: str, extra_payload: bytes = b"", cd_flags: int = 0) -> bytearray:
        import hashlib
        import struct

        dataoff = 0x3000
        datasize = 0x2000
        blob = bytearray(dataoff + datasize)
        struct.pack_into("<IIIIIIII", blob, 0, 0xFEEDFACF, 0x01000007, 3, 6, 2, 72 + 16, 0, 0)
        struct.pack_into("<II16sQQQQIIII", blob, 32, 0x19, 72, b"__TEXT\x00" + b"\x00" * 9, 0, dataoff, 0, dataoff, 7, 5, 0, 0)
        struct.pack_into("<IIII", blob, 32 + 72, 0x1D, 16, dataoff, datasize)
        if extra_payload:
            blob[0x1000:0x1000 + len(extra_payload)] = extra_payload

        ident_bytes = identifier.encode("utf-8") + b"\x00"
        n_code_slots = dataoff // 4096
        cd_fmt = ">9I4B4I4Q"
        cd_header_size = struct.calcsize(cd_fmt)
        hash_offset = cd_header_size + len(ident_bytes)
        cd_length = hash_offset + n_code_slots * 32
        sb_header_size = 20
        sb_length = sb_header_size + cd_length
        cd_header = struct.pack(
            cd_fmt,
            0xFADE0C02, cd_length, 0x20400, cd_flags,
            hash_offset, cd_header_size, 0, n_code_slots,
            dataoff, 32, 2, 0, 12,
            0, 0, 0, 0,
            0, 0, dataoff, 0,
        )
        hashes = b"".join(hashlib.sha256(blob[p:p + 4096]).digest() for p in range(0, dataoff, 4096))
        superblob = struct.pack(">IIIII", 0xFADE0CC0, sb_length, 1, 0, sb_header_size) + cd_header + ident_bytes + hashes
        blob[dataoff:dataoff + len(superblob)] = superblob
        return blob

    def test_amd_gcn_tahoe_compat_patch_updates_bundle_and_preserves_upstream_signed(self):
        c = _make_constants_for_host()
        helpers = sys_patch_helpers.SysPatchHelpers(c)

        with tempfile.TemporaryDirectory() as tmp:
            src_root = Path(tmp) / "Universal-Binaries"
            bundle = src_root / "12.7.6-GCN-Extended-25/System/Library/Extensions/AMDMTLBronzeDriver.bundle"
            (bundle / "Contents/MacOS").mkdir(parents=True)
            _write_plist(bundle / "Contents/Info.plist", {"CFBundleIdentifier": "com.apple.AMDMTLBronzeDriver"})
            _write_plist(
                bundle / "Contents/_CodeSignature/CodeResources",
                {
                    "files": {},
                    "files2": {
                        "MacOS/GCN31001Compat.dylib": {
                            "cdhash": b"\x11" * 20,
                            "requirement": 'identifier GCN31001Compat and certificate root = H"c290d2bff240f4e990f7ac9b632f568d0e2a82f5"',
                        }
                    },
                },
            )
            bronze_path = bundle / "Contents/MacOS/AMDMTLBronzeDriver"
            compat_path = bundle / "Contents/MacOS/GCN31001Compat.dylib"

            # 1. Old 2.0.12 CA-signed shim (lacks texture/render-pass descriptor classes)
            bronze_path.write_bytes(self._build_signed_macho("com.apple.AMDMTLBronzeDriver", cd_flags=0x0))
            compat_path.write_bytes(self._build_signed_macho("GCN31001Compat", b"MTLRenderPipelineDescriptorInternal", cd_flags=0x0))
            self.assertFalse(helpers._macho_is_adhoc_signed(bronze_path))
            self.assertFalse(helpers._macho_is_adhoc_signed(compat_path))

            self.assertTrue(helpers.amd_gcn_tahoe_compat_patch(src_root))
            self.assertEqual(compat_path.read_bytes(), c.gcn31001_compat_dylib_path.read_bytes())
            self.assertTrue(helpers._macho_is_adhoc_signed(bronze_path))
            self.assertTrue(helpers._macho_is_adhoc_signed(compat_path))

            _, expected_cdhash = helpers._macho_code_directory_info(c.gcn31001_compat_dylib_path.read_bytes())
            cr = plistlib.loads((bundle / "Contents/_CodeSignature/CodeResources").read_bytes())
            entry = cr["files2"]["MacOS/GCN31001Compat.dylib"]
            self.assertEqual(entry["cdhash"], expected_cdhash)
            self.assertEqual(entry["requirement"], f'cdhash H"{expected_cdhash.hex()}"')

            # Idempotent re-run still reports ad-hoc signed
            self.assertTrue(helpers.amd_gcn_tahoe_compat_patch(src_root))

            # 2. Upstream CA-signed shim that already contains both descriptor fixes stays untouched
            upstream_bronze = bytes(self._build_signed_macho("com.apple.AMDMTLBronzeDriver", cd_flags=0x0))
            upstream_compat = bytes(self._build_signed_macho(
                "GCN31001Compat",
                b"MTLTextureDescriptorInternal\x00MTLRenderPassDescriptorInternal",
                cd_flags=0x0,
            ))
            bronze_path.write_bytes(upstream_bronze)
            compat_path.write_bytes(upstream_compat)

            self.assertFalse(helpers.amd_gcn_tahoe_compat_patch(src_root))
            self.assertEqual(bronze_path.read_bytes(), upstream_bronze)
            self.assertEqual(compat_path.read_bytes(), upstream_compat)
            self.assertFalse(helpers._macho_is_adhoc_signed(bronze_path))

    def test_preflight_tracks_userspace_adhoc_resign_in_custom_signature_plist(self):
        with tempfile.TemporaryDirectory() as tmp:
            src_root = Path(tmp) / "Universal-Binaries"
            bundle = src_root / "12.7.6-GCN-Extended-25/System/Library/Extensions/AMDMTLBronzeDriver.bundle"
            bundle.mkdir(parents=True)
            (src_root / ".signed").write_text("signed")

            host_c = _make_constants_for_host("MacPro6,1")
            host_c.detected_os = os_data.os_data.tahoe.value
            host_c.detected_os_minor = 6
            host_c.detected_os_build = "25G342"
            host_c.detected_os_version = "26.7.3"

            req_patches = {
                "AMD Legacy GCN Extended": {
                    PatchType.OVERWRITE_SYSTEM_VOLUME: {
                        "/System/Library/Extensions": {
                            "AMDMTLBronzeDriver.bundle": "12.7.6-GCN-Extended-25",
                        }
                    }
                }
            }

            for adhoc_result, expected_custom_sig in ((True, False), (False, True)):
                with (
                    mock.patch.object(constants.Constants, "payload_local_binaries_root_path", new_callable=mock.PropertyMock, return_value=src_root),
                    mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.utilities.check_if_root_is_apfs_snapshot", return_value=False),
                    _mock_root_volume_mount(),
                    mock.patch("opencore_legacy_patcher.sys_patch.sys_patch.kernelcache.KernelCacheSupport"),
                    mock.patch.object(sys_patch.PatchSysVolume, "_clean_skylight_plugins"),
                    mock.patch.object(sys_patch.PatchSysVolume, "_delete_nonmetal_enforcement"),
                    mock.patch.object(sys_patch.PatchSysVolume, "_delete_nonmetal_defaults"),
                    mock.patch.object(sys_patch.PatchSysVolume, "_merge_kdk_with_root"),
                    mock.patch(
                        "opencore_legacy_patcher.sys_patch.sys_patch.sys_patch_helpers.SysPatchHelpers.amd_gcn_tahoe_compat_patch",
                        return_value=adhoc_result,
                    ) as gcn_mock,
                ):
                    psv = sys_patch.PatchSysVolume(
                        "MacPro6,1",
                        host_c,
                        hardware_details={
                            HardwarePatchsetSettings.KERNEL_DEBUG_KIT_REQUIRED: False,
                            HardwarePatchsetSettings.METALLIB_SUPPORT_PKG_REQUIRED: False,
                        },
                    )
                    psv._preflight_checks(req_patches, str(src_root))
                    gcn_mock.assert_called_once_with(str(src_root), bundle_version="12.7.6-GCN-Extended-25")
                    self.assertEqual(psv._userspace_adhoc_patched, adhoc_result)

                    out_dir = Path(tmp) / f"plist_{adhoc_result}"
                    helper = sys_patch_helpers.SysPatchHelpers(host_c)
                    helper.generate_patchset_plist(
                        req_patches,
                        "OpenCore-Legacy-Patcher.plist",
                        None,
                        None,
                        output_dir=out_dir,
                        custom_signature_intact=not psv._userspace_adhoc_patched,
                    )
                    pdata = plistlib.loads((out_dir / "OpenCore-Legacy-Patcher.plist").read_bytes())
                    self.assertEqual(pdata["Custom Signature"], expected_custom_sig)

    def test_defaults_enables_amfi_disable_for_local_adhoc_targets_and_preserves_amfipass_otherwise(self):
        from opencore_legacy_patcher.support import defaults

        def run_defaults(
            model,
            detected_os,
            gpu_arch,
            cpu_leafs,
            oclp_sys_signed=True,
            host_is_target=True,
            psp_url=None,
        ):
            gpu = types.SimpleNamespace(
                arch=gpu_arch,
                class_code=0x030000,
                device_id=0x679E,
                vendor_id=0x1002,
                device_id_unspoofed=0x679E,
                vendor_id_unspoofed=0x1002,
            )
            c = _make_constants_for_host(model, gpus=[gpu])
            if psp_url is not None:
                c.url_patcher_support_pkg = psp_url
            c.detected_os = detected_os
            c.computer.cpu = types.SimpleNamespace(leafs=cpu_leafs)
            c.computer.oclp_sys_signed = oclp_sys_signed
            with (
                mock.patch("opencore_legacy_patcher.support.defaults.utilities.check_recovery", return_value=False),
                mock.patch("opencore_legacy_patcher.support.defaults.global_settings.GlobalEnviromentSettings.read_property", return_value=None),
                mock.patch("opencore_legacy_patcher.support.defaults.generate_smbios.set_smbios_model_spoof", return_value=model),
            ):
                defaults.GenerateDefaults(model, host_is_target, c, ignore_settings_file=True)
            return c.disable_cs_lv, c.disable_amfi

        # Default PatchCraft PatcherSupportPkg signs GCN/Broadwell/Vega/Kepler/Ivy fixes under PatchCraft Root CA -> no amfi=0x80
        self.assertEqual(
            run_defaults("MacPro6,1", os_data.os_data.tahoe.value, device_probe.AMD.Archs.Legacy_GCN_7000, ["SSE4.2"]),
            (False, False),
        )
        self.assertEqual(
            run_defaults("MacBookPro12,1", os_data.os_data.tahoe.value, device_probe.Intel.Archs.Broadwell, ["SSE4.2", "AVX2"]),
            (False, False),
        )
        self.assertEqual(
            run_defaults("iMac14,2", os_data.os_data.tahoe.value, device_probe.NVIDIA.Archs.Kepler, ["SSE4.2", "AVX2"]),
            (False, False),
        )
        self.assertEqual(
            run_defaults("MacBookPro10,1", os_data.os_data.monterey.value, device_probe.Intel.Archs.Ivy_Bridge, ["SSE4.2"]),
            (False, False),
        )
        self.assertEqual(
            run_defaults("MacPro6,1", os_data.os_data.tahoe.value, device_probe.AMD.Archs.Vega, ["SSE4.2"]),
            (False, False),
        )
        # Already ad-hoc root volume still emits amfi=0x80 for safe upgrade
        self.assertEqual(
            run_defaults("MacPro6,1", os_data.os_data.tahoe.value, device_probe.AMD.Archs.Legacy_GCN_7000, ["SSE4.2"], oclp_sys_signed=False),
            (True, True),
        )

        # Upstream Dortania PatcherSupportPkg still falls back to local ad-hoc -> amfi=0x80
        dortania_url = "https://github.com/dortania/PatcherSupportPkg/releases/download/"
        self.assertEqual(
            run_defaults("MacPro6,1", os_data.os_data.tahoe.value, device_probe.AMD.Archs.Legacy_GCN_7000, ["SSE4.2"], psp_url=dortania_url),
            (True, True),
        )
        self.assertEqual(
            run_defaults("MacPro6,1", os_data.os_data.sequoia.value, device_probe.AMD.Archs.Legacy_GCN_7000, ["SSE4.2"], psp_url=dortania_url),
            (False, False),
        )
        self.assertEqual(
            run_defaults("iMac15,1", os_data.os_data.tahoe.value, device_probe.AMD.Archs.Legacy_GCN_8000, ["SSE4.2", "AVX2"], psp_url=dortania_url),
            (False, False),
        )
        self.assertEqual(
            run_defaults("iMac14,2", os_data.os_data.monterey.value, device_probe.NVIDIA.Archs.Kepler, ["SSE4.2", "AVX2"], psp_url=dortania_url),
            (True, True),
        )
        self.assertEqual(
            run_defaults("MacBookPro10,1", os_data.os_data.monterey.value, device_probe.Intel.Archs.Ivy_Bridge, ["SSE4.2"], psp_url=dortania_url),
            (True, True),
        )
        self.assertEqual(
            run_defaults("MacBookPro12,1", os_data.os_data.tahoe.value, device_probe.Intel.Archs.Broadwell, ["SSE4.2", "AVX2"], psp_url=dortania_url),
            (True, True),
        )
        self.assertEqual(
            run_defaults("MacPro6,1", os_data.os_data.tahoe.value, device_probe.AMD.Archs.Vega, ["SSE4.2"], psp_url=dortania_url),
            (True, True),
        )
        self.assertEqual(
            run_defaults("iMac15,1", os_data.os_data.tahoe.value, device_probe.AMD.Archs.Legacy_GCN_8000, ["SSE4.2", "AVX2"], oclp_sys_signed=False, psp_url=dortania_url),
            (True, True),
        )

    def test_detect_coretrust_anchor_and_dortania_amfipass_gating(self):
        def run_detect(model, gpu_arch, cpu_leafs, boot_args, loaded_kexts, anchor_loaded=False, psp_url=None):
            gpu = types.SimpleNamespace(
                arch=gpu_arch,
                class_code=0x030000,
                device_id=0x679E,
                vendor_id=0x1002,
                disable_metal=False,
                force_compatible=False,
            )
            c = _make_constants_for_host(model, gpus=[gpu])
            if psp_url is not None:
                c.url_patcher_support_pkg = psp_url
            c.detected_os = os_data.os_data.tahoe.value
            c.detected_os_minor = 6
            c.detected_os_build = "25G342"
            c.detected_os_version = "26.7.3"
            c.computer.cpu = types.SimpleNamespace(leafs=cpu_leafs)

            def fake_nvram(var, uuid=None, decode=False):
                if var == "boot-args":
                    return boot_args
                return ""

            with (
                mock.patch("opencore_legacy_patcher.sys_patch.patchsets.detect.utilities.check_kext_loaded", side_effect=lambda b: loaded_kexts.get(b, False)),
                mock.patch("opencore_legacy_patcher.sys_patch.patchsets.detect.utilities.check_coretrust_anchor_loaded", return_value=anchor_loaded),
                mock.patch("opencore_legacy_patcher.detections.amfi_detect.utilities.get_nvram", side_effect=fake_nvram),
                mock.patch("opencore_legacy_patcher.sys_patch.patchsets.detect.utilities.csr_decode", return_value=False),
                mock.patch("opencore_legacy_patcher.sys_patch.patchsets.detect.utilities.check_secure_boot_level", return_value=False),
                mock.patch("opencore_legacy_patcher.sys_patch.patchsets.detect.HardwarePatchsetDetection._validation_check_filevault_is_enabled", return_value=False),
                mock.patch("opencore_legacy_patcher.sys_patch.patchsets.detect.HardwarePatchsetDetection._validation_check_repatching_not_possible", return_value=False),
                mock.patch("opencore_legacy_patcher.sys_patch.patchsets.detect.HardwarePatchsetDetection._validation_check_missing_network_connection", return_value=False),
                mock.patch("opencore_legacy_patcher.sys_patch.patchsets.detect.HardwarePatchsetDetection._is_cached_kernel_debug_kit_present", return_value=True),
                mock.patch("opencore_legacy_patcher.sys_patch.patchsets.detect.HardwarePatchsetDetection._is_cached_metallib_support_pkg_present", return_value=True),
            ):
                det = HardwarePatchsetDetection(
                    c,
                    xnu_major=os_data.os_data.tahoe.value,
                    xnu_minor=6,
                    os_build="25G342",
                    os_version="26.7.3",
                )
            return det.device_properties[HardwarePatchsetValidation.AMFI_ENABLED]

        # PatchCraft PatcherSupportPkg requires CoreTrustAnchor + PatchCraftAnchor (AMFIPass alone is not enough)
        self.assertTrue(run_detect("MacPro6,1", device_probe.AMD.Archs.Legacy_GCN_7000, ["SSE4.2"], "", {"com.dhinakg.AMFIPass": "1.4.1"}, anchor_loaded=False))
        self.assertTrue(run_detect("MacPro6,1", device_probe.AMD.Archs.Legacy_GCN_7000, ["SSE4.2"], "", {"org.legacymackexts.CoreTrustAnchor": "0.1.0"}, anchor_loaded=False))
        self.assertFalse(run_detect("MacPro6,1", device_probe.AMD.Archs.Legacy_GCN_7000, ["SSE4.2"], "", {"org.legacymackexts.CoreTrustAnchor": "0.1.0"}, anchor_loaded=True))
        self.assertFalse(run_detect("MacBookPro12,1", device_probe.Intel.Archs.Broadwell, ["SSE4.2", "AVX2"], "", {"org.legacymackexts.CoreTrustAnchor": "0.1.0"}, anchor_loaded=True))
        self.assertFalse(run_detect("iMac14,2", device_probe.NVIDIA.Archs.Kepler, ["SSE4.2", "AVX2"], "", {"org.legacymackexts.CoreTrustAnchor": "0.1.0"}, anchor_loaded=True))
        self.assertFalse(run_detect("MacPro6,1", device_probe.AMD.Archs.Legacy_GCN_7000, ["SSE4.2"], "amfi=0x80", {}, anchor_loaded=False))

        # Upstream Dortania PatcherSupportPkg retains AMFIPass + local ad-hoc gating
        dortania_url = "https://github.com/dortania/PatcherSupportPkg/releases/download/"
        self.assertTrue(run_detect("MacPro6,1", device_probe.AMD.Archs.Legacy_GCN_7000, ["SSE4.2"], "", {"com.dhinakg.AMFIPass": "1.4.1"}, psp_url=dortania_url))
        self.assertFalse(run_detect("MacPro6,1", device_probe.AMD.Archs.Legacy_GCN_7000, ["SSE4.2"], "amfi=0x80", {"com.dhinakg.AMFIPass": "1.4.1"}, psp_url=dortania_url))
        self.assertFalse(run_detect("iMac15,1", device_probe.AMD.Archs.Legacy_GCN_8000, ["SSE4.2", "AVX2"], "", {"com.dhinakg.AMFIPass": "1.4.1"}, psp_url=dortania_url))
        self.assertTrue(run_detect("MacBookPro12,1", device_probe.Intel.Archs.Broadwell, ["SSE4.2", "AVX2"], "", {"com.dhinakg.AMFIPass": "1.4.1"}, psp_url=dortania_url))
        self.assertTrue(run_detect("iMac14,2", device_probe.NVIDIA.Archs.Kepler, ["SSE4.2", "AVX2"], "", {"com.dhinakg.AMFIPass": "1.4.1"}, psp_url=dortania_url))
        self.assertFalse(run_detect("iMac14,2", device_probe.NVIDIA.Archs.Kepler, ["SSE4.2", "AVX2"], "amfi=0x80", {"com.dhinakg.AMFIPass": "1.4.1"}, psp_url=dortania_url))

    def test_tahoe_modern_audio_defers_to_legacy_audio(self):
        from opencore_legacy_patcher.sys_patch.patchsets.hardware.misc.legacy_audio import LegacyAudio
        from opencore_legacy_patcher.sys_patch.patchsets.hardware.misc.modern_audio import ModernAudio

        def check_audio(model: str, xnu_major: int, applealc_loaded: bool):
            c = _make_constants_for_host(model)
            with mock.patch(
                "opencore_legacy_patcher.sys_patch.patchsets.hardware.misc.legacy_audio.utilities.check_kext_loaded",
                return_value=applealc_loaded,
            ):
                legacy = LegacyAudio(xnu_major, 0, "25G450", c)
                modern = ModernAudio(xnu_major, 0, "25G450", c)
                return (
                    legacy.present(),
                    modern.present(),
                    legacy.requires_kernel_debug_kit(),
                    modern.requires_kernel_debug_kit(),
                )

        # Modern non-T2 Mac on Tahoe uses ModernAudio only
        self.assertEqual(check_audio("iMac14,2", os_data.os_data.tahoe.value, "1.6.3"), (False, True, True, True))

        # Realtek iMac7,1 / iMac8,1 require KDK on Ventura+ (including Sequoia and Tahoe) and must not be overwritten by ModernAudio on Tahoe
        self.assertEqual(check_audio("iMac7,1", os_data.os_data.tahoe.value, "1.6.3"), (True, False, True, True))
        self.assertEqual(check_audio("iMac8,1", os_data.os_data.tahoe.value, ""), (True, False, True, True))
        self.assertEqual(check_audio("iMac7,1", os_data.os_data.sequoia.value, "1.6.3"), (True, False, True, False))
        self.assertEqual(check_audio("iMac7,1", os_data.os_data.monterey.value, "1.6.3"), (True, False, False, False))

        # Pre-2012 Non-GOP Mac without AppleALC ("") uses LegacyAudio (10.13.6); with AppleALC ("1.6.3") uses ModernAudio (26.0 Beta 1)
        self.assertEqual(check_audio("iMac12,1", os_data.os_data.tahoe.value, ""), (True, False, True, True))
        self.assertEqual(check_audio("iMac12,1", os_data.os_data.tahoe.value, "1.6.3"), (False, True, True, True))

        # T2 Mac uses neither LegacyAudio nor ModernAudio
        self.assertEqual(check_audio("MacBookPro16,1", os_data.os_data.tahoe.value, ""), (False, False, True, True))


if __name__ == "__main__":
    unittest.main()
