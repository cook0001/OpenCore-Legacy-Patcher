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
    from tests._linux_stubs import install_linux_stubs_if_needed
except ModuleNotFoundError:
    from _linux_stubs import install_linux_stubs_if_needed


install_linux_stubs_if_needed()

from opencore_legacy_patcher import application_entry, constants
from opencore_legacy_patcher.ocpbp import esp_sync, tui
from opencore_legacy_patcher.support import arguments, macos_installer_handler, reroute_payloads, utilities
from opencore_legacy_patcher.sys_patch.mount import mount


class Phase4CLITests(unittest.TestCase):
    def test_check_cli_args_parses_ocpbp_flags(self):
        argv = [
            "ocpbp",
            "--target_vol", "/Volumes/Macintosh HD",
            "--offline_assets_dir", "/Volumes/OCPBP",
            "--passphrase", "secret",
            "--sync_esp",
            "--esp_disk", "disk0s1",
            "--model", "MacPro6,1",
        ]
        with mock.patch.object(sys, "argv", argv):
            parsed = utilities.check_cli_args()

        self.assertIsNotNone(parsed)
        self.assertEqual(parsed.target_vol, "/Volumes/Macintosh HD")
        self.assertEqual(parsed.offline_assets_dir, "/Volumes/OCPBP")
        self.assertEqual(parsed.passphrase, "secret")
        self.assertTrue(parsed.sync_esp)
        self.assertEqual(parsed.esp_disk, "disk0s1")
        self.assertEqual(parsed.model, "MacPro6,1")

    def test_discover_offline_assets_defaults_to_ocpbp_mount(self):
        with tempfile.TemporaryDirectory() as tmp:
            ocpbp_mount = Path(tmp) / "OCPBP"
            ocpbp_mount.mkdir()
            gconst = constants.Constants()
            gconst.ocpbp_volume_mount = ocpbp_mount
            gconst.launcher_binary = None

            found = esp_sync.discover_offline_assets_dir(None, gconst)
            self.assertEqual(found, ocpbp_mount)

            with self.assertRaises(FileNotFoundError):
                esp_sync.discover_offline_assets_dir(Path(tmp) / "missing", gconst)

    def test_arguments_target_vol_and_sync_esp_dispatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            assets_dir = Path(tmp) / "OCPBP"
            assets_dir.mkdir()
            gconst = constants.Constants()
            gconst.computer = types.SimpleNamespace(real_model="MacPro6,1")
            gconst.ocpbp_volume_mount = assets_dir

            patcher_instance = mock.Mock()
            patcher_instance.patch_set_dictionary = {"Graphics": {}}

            def _fake_start_patch():
                gconst.root_patcher_succeeded = True

            patcher_instance.start_patch.side_effect = _fake_start_patch

            sync_manager_instance = mock.Mock()
            sync_manager_instance.sync_internal_esp.return_value = {"mode": "rebuild", "esp_partition": "disk0s1"}

            argv = ["ocpbp", "--target_vol", "/Volumes/Macintosh HD", "--sync_esp", "--passphrase", "pw"]
            with (
                mock.patch.object(sys, "argv", argv),
                mock.patch("opencore_legacy_patcher.support.arguments.sys_patch.PatchSysVolume", return_value=patcher_instance) as patch_cls,
                mock.patch("opencore_legacy_patcher.ocpbp.esp_sync.ESPSyncManager", return_value=sync_manager_instance),
                mock.patch("opencore_legacy_patcher.sys_patch.mount.mount.APFSVolumeResolver.resolve_target", return_value=None),
            ):
                arguments.arguments(gconst)

            patch_cls.assert_called_once()
            self.assertEqual(patch_cls.call_args.kwargs["target_vol"], "/Volumes/Macintosh HD")
            self.assertEqual(patch_cls.call_args.kwargs["offline_assets_dir"], assets_dir)
            self.assertEqual(patch_cls.call_args.kwargs["passphrase"], "pw")
            sync_manager_instance.sync_internal_esp.assert_called_once()

    def test_headless_entry_never_imports_wx_gui(self):
        fake_computer = types.SimpleNamespace(
            real_model="MacPro6,1",
            opencore_path=None,
            firmware_vendor="Apple",
            gpus=[],
            wifi=None,
            oclp_sys_signed=False,
        )
        fake_os = mock.Mock()
        fake_os.detect_kernel_major.return_value = 24
        fake_os.detect_kernel_minor.return_value = 0
        fake_os.detect_os_build.return_value = "24A335"
        fake_os.detect_os_version.return_value = "15.0"

        with (
            mock.patch.object(sys, "argv", ["ocpbp"]),
            mock.patch("opencore_legacy_patcher.detections.os_probe.OSProbe", return_value=fake_os),
            mock.patch("opencore_legacy_patcher.detections.device_probe.Computer.probe", return_value=fake_computer),
            mock.patch("opencore_legacy_patcher.support.utilities.find_disk_off_uuid", return_value=None),
            mock.patch("opencore_legacy_patcher.support.utilities.check_recovery", return_value=True),
            mock.patch("opencore_legacy_patcher.support.defaults.GenerateDefaults"),
            mock.patch("opencore_legacy_patcher.ocpbp.tui.OCPBPTerminalUI.run", return_value=0) as tui_run,
            mock.patch.dict(sys.modules, {"opencore_legacy_patcher.wx_gui": None, "wx": None}),
        ):
            app = application_entry.OpenCoreLegacyPatcher(headless=True)

        self.assertFalse(app.constants.wxpython_variant)
        self.assertTrue(app.constants.ocpbp_cli_mode)
        tui_run.assert_called_once()

    def test_reroute_payloads_prefers_external_offline_payloads_before_dmg(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            offline_dir = root / "Volumes_OCPBP"
            (offline_dir / "payloads").mkdir(parents=True)
            exe_dir = root / "exe"
            exe_dir.mkdir()
            ocpbp_exe = exe_dir / "ocpbp"
            ocpbp_exe.write_bytes(b"bin")
            (exe_dir / "payloads").mkdir()

            gconst = constants.Constants()
            gconst.wxpython_variant = False
            gconst.launcher_script = None
            gconst.launcher_binary = str(ocpbp_exe)
            gconst.original_path = root / "meipass"
            gconst.offline_assets_dir = offline_dir

            with mock.patch("subprocess.run") as subproc:
                reroute_payloads.RoutePayloadDiskImage(gconst)

            subproc.assert_not_called()
            self.assertEqual(gconst.payload_path, offline_dir / "payloads")

            # Without offline_assets_dir, falls back to sibling payloads next to executable
            gconst2 = constants.Constants()
            gconst2.wxpython_variant = False
            gconst2.launcher_script = None
            gconst2.launcher_binary = str(ocpbp_exe)
            gconst2.original_path = root / "meipass"
            gconst2.offline_assets_dir = None

            with mock.patch("subprocess.run") as subproc:
                reroute_payloads.RoutePayloadDiskImage(gconst2)

            subproc.assert_not_called()
            self.assertEqual(gconst2.payload_path.resolve(), (exe_dir / "payloads").resolve())

    def test_reroute_payloads_uses_bundled_payloads_without_hdiutil_in_compiled_ocpbp(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle_root = Path(tmp)
            (bundle_root / "payloads").mkdir()
            gconst = constants.Constants()
            gconst.wxpython_variant = False
            gconst.launcher_script = None
            gconst.original_path = bundle_root
            gconst.current_path = bundle_root

            with mock.patch("subprocess.run") as subproc:
                router = reroute_payloads.RoutePayloadDiskImage(gconst)

            subproc.assert_not_called()
            self.assertEqual(gconst.payload_path, bundle_root / "payloads")
            self.assertNotEqual(gconst.current_path, bundle_root)
            self.assertTrue(Path(router.temp_dir.name).exists())


class Phase4ESPSyncTests(unittest.TestCase):
    def test_enforce_efi_config_flags_and_inspect(self):
        with tempfile.TemporaryDirectory() as tmp:
            plist_path = Path(tmp) / "config.plist"
            initial = {
                "NVRAM": {
                    "Add": {
                        esp_sync.APPLE_NVRAM_GUID: {
                            "csr-active-config": b"\x00\x00\x00\x00",
                            "boot-args": "-v",
                        },
                        esp_sync.OCLP_NVRAM_GUID: {"OCLP-Settings": "-dummy"},
                    },
                    "Delete": {
                        esp_sync.APPLE_NVRAM_GUID: [],
                        esp_sync.OCLP_NVRAM_GUID: [],
                    },
                },
                "Misc": {"Security": {"SecureBootModel": "j137ap"}},
                "Kernel": {"Patch": [{"Comment": "Force FileVault on Broken Seal", "Enabled": False}]},
            }
            with plist_path.open("wb") as handle:
                plistlib.dump(initial, handle)

            before = esp_sync.inspect_efi_config(plist_path)
            self.assertFalse(before["ready_for_root_patch"])
            self.assertFalse(before["sip_allows_root_patch"])
            self.assertFalse(before["secure_boot_disabled"])

            after = esp_sync.enforce_efi_config_flags(plist_path)
            self.assertTrue(after["ready_for_root_patch"])
            self.assertTrue(after["sip_allows_root_patch"])
            self.assertTrue(after["secure_boot_disabled"])
            self.assertTrue(after["allow_fv_enabled"])
            self.assertTrue(after["nvram_deletes_csr"])

            with plist_path.open("rb") as handle:
                saved = plistlib.load(handle)
            self.assertEqual(saved["Misc"]["Security"]["SecureBootModel"], "Disabled")
            self.assertTrue(saved["Kernel"]["Patch"][0]["Enabled"])

    def test_discover_esp_targets_prioritizes_target_internal_disk(self):
        gconst = constants.Constants()
        gconst.booted_oc_disk = "disk4s1"

        fake_disks = {
            "disk4": {
                "disk": "disk4",
                "name": "USB Flash Drive",
                "size": "32.0 GB",
                "partitions": {
                    "disk4s1": {"fs": "msdos", "name": "EFI", "size": 209715200},
                },
            },
            "disk0": {
                "disk": "disk0",
                "name": "APPLE SSD SM0512",
                "size": "500.0 GB",
                "partitions": {
                    "disk0s1": {"fs": "msdos", "name": "EFI", "size": 209715200},
                },
            },
        }

        target_group = mount.TargetVolumeGroup(
            container_disk="disk1",
            system_identifier="disk1s5",
            volume_name="Macintosh HD",
            physical_stores=["disk0s2"],
        )

        installer_mock = mock.Mock()
        installer_mock.list_disks.return_value = fake_disks
        installer_mock.list_partitions.side_effect = lambda d, ds: {
            p: {"partition": p, "name": v["name"], "size": "209.7 MB"}
            for p, v in ds[d]["partitions"].items()
        }

        def _fake_diskutil_info(ident):
            if ident == "disk0s2":
                return {"ParentWholeDisk": "disk0"}
            if ident == "disk0":
                return {"Internal": True, "BusProtocol": "PCI-Express"}
            if ident == "disk4":
                return {"Internal": False, "BusProtocol": "USB"}
            return {}

        with (
            mock.patch("opencore_legacy_patcher.ocpbp.esp_sync.install.disk_installation", return_value=installer_mock),
            mock.patch("opencore_legacy_patcher.ocpbp.esp_sync._diskutil_info", side_effect=_fake_diskutil_info),
        ):
            candidates = esp_sync.ESPSyncManager(gconst).discover_esp_targets(target_group=target_group)

        self.assertEqual([c["partition"] for c in candidates], ["disk0s1", "disk4s1"])
        self.assertTrue(candidates[0]["is_target_disk"])
        self.assertTrue(candidates[0]["is_internal"])
        self.assertTrue(candidates[1]["is_booted_oc"])

    def test_sync_internal_esp_rebuild_enforces_flags_and_installs(self):
        gconst = constants.Constants()
        gconst.computer = types.SimpleNamespace(real_model="MacPro6,1", gpus=[], wifi=None, oclp_sys_signed=False)
        gconst.booted_oc_disk = "disk4s1"

        installed_target = []

        def _fake_build(model, bconst):
            Path(bconst.oc_folder).mkdir(parents=True, exist_ok=True)
            plist = {
                "NVRAM": {
                    "Add": {
                        esp_sync.APPLE_NVRAM_GUID: {"csr-active-config": b"\x03\x08\x00\x00", "boot-args": ""},
                        esp_sync.OCLP_NVRAM_GUID: {"OCLP-Settings": "-allow_fv"},
                    },
                    "Delete": {esp_sync.APPLE_NVRAM_GUID: ["csr-active-config"], esp_sync.OCLP_NVRAM_GUID: []},
                },
                "Misc": {"Security": {"SecureBootModel": "Disabled"}},
                "Kernel": {"Patch": []},
            }
            with Path(bconst.plist_path).open("wb") as handle:
                plistlib.dump(plist, handle)
            self.assertFalse(bconst.sip_status)
            self.assertFalse(bconst.secure_status)

        installer_mock = mock.Mock()
        installer_mock.list_disks.return_value = {
            "disk0": {"disk": "disk0", "name": "Internal SSD", "size": "500 GB", "partitions": {"disk0s1": {"fs": "msdos", "name": "EFI", "size": 209715200}}}
        }
        installer_mock.list_partitions.return_value = {
            "disk0s1": {"partition": "disk0s1", "name": "EFI", "size": "209.7 MB"}
        }

        def _install_oc(part):
            installed_target.append(part)
            return True

        installer_mock.install_opencore.side_effect = _install_oc

        with (
            mock.patch("opencore_legacy_patcher.ocpbp.esp_sync.install.disk_installation", return_value=installer_mock),
            mock.patch("opencore_legacy_patcher.ocpbp.esp_sync._diskutil_info", return_value={"Internal": True, "BusProtocol": "PCI-Express"}),
            mock.patch("opencore_legacy_patcher.ocpbp.esp_sync.defaults.GenerateDefaults"),
            mock.patch("opencore_legacy_patcher.ocpbp.esp_sync.build.BuildOpenCore", side_effect=_fake_build),
        ):
            res = esp_sync.ESPSyncManager(gconst).sync_internal_esp(model="MacPro6,1", mode="rebuild")

        self.assertEqual(res["mode"], "rebuild")
        self.assertEqual(res["esp_partition"], "disk0s1")
        self.assertTrue(res["inspection"]["ready_for_root_patch"])
        self.assertEqual(installed_target, ["disk0s1"])

    def test_sync_internal_esp_clone_copies_and_enforces_flags(self):
        with tempfile.TemporaryDirectory() as tmp:
            src_mount = Path(tmp) / "src_efi"
            dst_mount = Path(tmp) / "dst_efi"
            (src_mount / "EFI/OC").mkdir(parents=True)
            (src_mount / "EFI/BOOT").mkdir(parents=True)
            (src_mount / "System/Library/CoreServices").mkdir(parents=True)
            (src_mount / "System/Library/CoreServices/boot.efi").write_bytes(b"boot")
            (src_mount / "EFI/BOOT/BOOTx64.efi").write_bytes(b"oc")
            dst_mount.mkdir(parents=True)

            src_plist = {
                "NVRAM": {
                    "Add": {
                        esp_sync.APPLE_NVRAM_GUID: {"csr-active-config": b"\x00\x00\x00\x00"},
                        esp_sync.OCLP_NVRAM_GUID: {},
                    },
                    "Delete": {esp_sync.APPLE_NVRAM_GUID: []},
                },
                "Misc": {"Security": {"SecureBootModel": "j160ap"}},
                "Kernel": {"Patch": []},
            }
            with (src_mount / "EFI/OC/config.plist").open("wb") as handle:
                plistlib.dump(src_plist, handle)

            gconst = constants.Constants()
            gconst.booted_oc_disk = "disk4s1"

            def _ensure_mounted(part):
                return (src_mount, False) if part == "disk4s1" else (dst_mount, False)

            with (
                mock.patch.object(esp_sync.ESPSyncManager, "discover_esp_targets", return_value=[{"partition": "disk0s1", "is_target_disk": True, "is_internal": True, "is_booted_oc": False}]),
                mock.patch("opencore_legacy_patcher.ocpbp.esp_sync._ensure_partition_mounted", side_effect=_ensure_mounted),
            ):
                res = esp_sync.ESPSyncManager(gconst).sync_internal_esp(esp_partition="disk0s1", mode="clone")

            self.assertEqual(res["mode"], "clone")
            self.assertTrue((dst_mount / "EFI/OC/config.plist").is_file())
            self.assertTrue(res["inspection"]["ready_for_root_patch"])


class Phase4TUITests(unittest.TestCase):
    def test_tui_unlocks_patches_and_syncs_esp(self):
        with tempfile.TemporaryDirectory() as tmp:
            assets_dir = Path(tmp) / "OCPBP"
            assets_dir.mkdir()
            (assets_dir / "Universal-Binaries.dmg").write_bytes(b"dmg")

            gconst = constants.Constants()
            gconst.computer = types.SimpleNamespace(real_model="MacPro6,1")
            gconst.recovery_status = True
            gconst.offline_assets_dir = assets_dir

            locked_group = mount.TargetVolumeGroup(
                container_disk="disk1",
                system_identifier="disk1s5",
                volume_name="Macintosh HD",
                data_identifier="disk1s1",
                data_volume_name="Macintosh HD - Data",
                system_mount="/Volumes/Macintosh HD",
                filevault_enabled=True,
                data_locked=True,
                physical_stores=["disk0s2"],
            )

            resolver_mock = mock.Mock()
            resolver_mock.discover_volume_groups.return_value = [locked_group]

            def _fake_unlock(grp, passphrase=None, interactive=False):
                self.assertEqual(passphrase, "fv-pass")
                grp.data_locked = False
                grp.data_mount = "/Volumes/Macintosh HD - Data"
                return grp

            resolver_mock.unlock_data_volume.side_effect = _fake_unlock

            patcher_mock = mock.Mock()
            patcher_mock.start_patch.side_effect = lambda: setattr(gconst, "root_patcher_succeeded", True)

            esp_mock = mock.Mock()
            esp_mock.discover_esp_targets.return_value = [
                {"partition": "disk0s1", "disk": "disk0", "disk_name": "Internal SSD", "size": "209 MB", "is_target_disk": True, "is_internal": True, "is_booted_oc": False}
            ]
            esp_mock.sync_internal_esp.return_value = {
                "mode": "rebuild",
                "esp_partition": "disk0s1",
                "inspection": {"csr_active_config_hex": "0x00000803", "secure_boot_model": "Disabled", "allow_fv_enabled": True},
            }

            outputs = []
            # Menu: 2 (Patch) -> 2-confirm security n/a since stub CSR has 0x803 -> prompt y for ESP sync -> pick 1 -> mode 1 -> 0 (Exit)
            answers = iter(["2", "y", "1", "1", "0"])

            with (
                mock.patch("opencore_legacy_patcher.ocpbp.tui.mount.APFSVolumeResolver", return_value=resolver_mock),
                mock.patch("opencore_legacy_patcher.ocpbp.tui.esp_sync.ESPSyncManager", return_value=esp_mock),
                mock.patch("opencore_legacy_patcher.ocpbp.tui.esp_sync.get_live_boot_security_status", return_value={"csr_active_config_hex": "0x00000803", "sip_allows_root_patch": True, "secure_boot_active": False, "ready_for_root_patch": True}),
                mock.patch("opencore_legacy_patcher.ocpbp.tui.sys_patch.PatchSysVolume", return_value=patcher_mock) as patch_cls,
            ):
                ui = tui.OCPBPTerminalUI(
                    gconst,
                    input_fn=lambda _prompt: next(answers),
                    output_fn=outputs.append,
                    passphrase_fn=lambda _prompt: "fv-pass",
                )
                rc = ui.run()

            self.assertEqual(rc, 0)
            resolver_mock.unlock_data_volume.assert_called_once()
            patch_cls.assert_called_once()
            self.assertEqual(patch_cls.call_args.kwargs["target_vol"], "/Volumes/Macintosh HD")
            esp_mock.sync_internal_esp.assert_called_once()


class Phase4USBLayoutTests(unittest.TestCase):
    def test_compute_ocpbp_usb_layout_sizing_and_small_disk_rejection(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = Path(tmp) / "Install macOS Tahoe.app"
            (app / "Contents/SharedSupport").mkdir(parents=True)
            # Small mock payload; layout still enforces 17 GB minimum OCLP-Installer partition
            (app / "Contents/SharedSupport/SharedSupport.dmg").write_bytes(b"0" * 1024)

            small_16gb = macos_installer_handler.compute_ocpbp_usb_layout(15_800_000_000, app)
            self.assertFalse(small_16gb["fits"])
            self.assertIn("Needs at least", small_16gb["reason"])

            large_32gb = macos_installer_handler.compute_ocpbp_usb_layout(32_000_000_000, app)
            self.assertTrue(large_32gb["fits"])
            self.assertEqual(large_32gb["installer_size_arg"], "17G")
            self.assertGreaterEqual(large_32gb["ocpbp_estimated_bytes"], 4_000_000_000)

    def test_generate_installer_creation_script_3partition_vs_legacy(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_root = Path(tmp)
            ia_src = tmp_root / "Install macOS Sequoia.app"
            (ia_src / "Contents/Resources").mkdir(parents=True)
            cim = ia_src / "Contents/Resources/createinstallmedia"
            cim.write_text("#!/bin/sh\necho Install media now available at\n")
            with (ia_src / "Contents/Info.plist").open("wb") as handle:
                plistlib.dump({"DTPlatformVersion": "15.0"}, handle)

            work_tmp = tmp_root / "work_tmp"
            work_tmp.mkdir()
            script_out = tmp_root / "payloads"
            script_out.mkdir()

            def _fake_copy(src, dst):
                dst_path = Path(dst) / Path(src).name if Path(dst).is_dir() else Path(dst)
                if dst_path.exists():
                    shutil.rmtree(dst_path)
                shutil.copytree(src, dst_path)
                return types.SimpleNamespace(returncode=0, stdout=b"")

            def _fake_subproc(cmd, **kw):
                exe = Path(str(cmd[0])).name
                if exe == "cp":
                    return _fake_copy(cmd[-2], cmd[-1])
                return types.SimpleNamespace(returncode=0, stdout=b"")

            creator = macos_installer_handler.InstallerCreation()
            real_run = subprocess.run
            with (
                mock.patch.object(macos_installer_handler, "tmp_dir", types.SimpleNamespace(name=str(work_tmp))),
                mock.patch("opencore_legacy_patcher.support.macos_installer_handler.can_copy_on_write", return_value=True),
                mock.patch("opencore_legacy_patcher.support.macos_installer_handler.subprocess.run", side_effect=_fake_subproc),
            ):
                ok_ocpbp = creator.generate_installer_creation_script(
                    str(script_out),
                    str(ia_src),
                    "/dev/disk4",
                    ocpbp_enabled=True,
                    installer_partition_size="19G",
                )
                self.assertTrue(ok_ocpbp)
                ocpbp_script = (script_out / "Installer.sh").read_text()
                self.assertIn("diskutil partitionDisk /dev/disk4 GPT JHFS+ OCLP-Installer 19G JHFS+ OCPBP R", ocpbp_script)
                self.assertNotIn("eraseDisk", ocpbp_script)
                self.assertIn("--volume /Volumes/OCLP-Installer --nointeraction", ocpbp_script)

                ok_legacy = creator.generate_installer_creation_script(
                    str(script_out),
                    str(ia_src),
                    "/dev/disk4",
                    ocpbp_enabled=False,
                )
                self.assertTrue(ok_legacy)
                legacy_script = (script_out / "Installer.sh").read_text()
                self.assertIn("diskutil eraseDisk HFS+ OCLP-Installer /dev/disk4", legacy_script)

                ok_part = creator.generate_installer_creation_script(
                    str(script_out),
                    str(ia_src),
                    "/dev/disk4",
                    target_partition="/dev/disk4s3",
                )
                self.assertTrue(ok_part)
                part_script = (script_out / "Installer.sh").read_text()
                self.assertIn("/usr/sbin/diskutil eraseVolume JHFS+ OCLP-Installer /dev/disk4s3", part_script)
                self.assertNotIn("eraseDisk", part_script)
                self.assertNotIn("partitionDisk", part_script)
                self.assertIn('/usr/sbin/diskutil info -plist /dev/disk4s3 > "$info_plist"', part_script)
                self.assertIn('--volume "$target_mount" --nointeraction', part_script)
                self.assertNotIn("--applicationpath", part_script)
                if os.path.exists("/bin/sh"):
                    syntax = real_run(["/bin/sh", "-n", str(script_out / "Installer.sh")], capture_output=True)
                    self.assertEqual(syntax.returncode, 0, syntax.stderr.decode(errors="ignore"))

                # Reject combining OCPBP 3-partition mode with single-partition mode
                self.assertFalse(
                    creator.generate_installer_creation_script(
                        str(script_out),
                        str(ia_src),
                        "/dev/disk4",
                        ocpbp_enabled=True,
                        target_partition="/dev/disk4s3",
                    )
                )
                # Reject whole disk or wrong parent disk as target_partition
                self.assertFalse(
                    creator.generate_installer_creation_script(
                        str(script_out),
                        str(ia_src),
                        "/dev/disk4",
                        target_partition="/dev/disk4",
                    )
                )
                self.assertFalse(
                    creator.generate_installer_creation_script(
                        str(script_out),
                        str(ia_src),
                        "/dev/disk4",
                        target_partition="/dev/disk5s3",
                    )
                )

                # Verify DTPlatformVersion < 10.13 passes --applicationpath cleanly
                with (ia_src / "Contents/Info.plist").open("wb") as handle:
                    plistlib.dump({"DTPlatformVersion": "10.12.6"}, handle)
                ok_sierra = creator.generate_installer_creation_script(
                    str(script_out),
                    str(ia_src),
                    "/dev/disk4",
                    target_partition="disk4s3",
                )
                self.assertTrue(ok_sierra)
                sierra_script = (script_out / "Installer.sh").read_text()
                self.assertIn("--applicationpath", sierra_script)

                # Verify non-numeric DTPlatformVersion (e.g. "GM") does not raise
                with (ia_src / "Contents/Info.plist").open("wb") as handle:
                    plistlib.dump({"DTPlatformVersion": "GM"}, handle)
                self.assertTrue(
                    creator.generate_installer_creation_script(
                        str(script_out),
                        str(ia_src),
                        "/dev/disk4",
                        target_partition="disk4s3",
                    )
                )

    def test_normalize_partition_identifier_and_min_partition_bytes(self):
        self.assertEqual(
            macos_installer_handler.normalize_partition_identifier("disk4s3", "/dev/disk4"),
            "/dev/disk4s3",
        )
        self.assertEqual(
            macos_installer_handler.normalize_partition_identifier("/dev/disk12s4", "disk12"),
            "/dev/disk12s4",
        )
        self.assertIsNone(macos_installer_handler.normalize_partition_identifier("/dev/disk4", "/dev/disk4"))
        self.assertIsNone(macos_installer_handler.normalize_partition_identifier("disk5s2", "/dev/disk4"))
        self.assertIsNone(macos_installer_handler.normalize_partition_identifier("disk4s2; rm -rf /", "/dev/disk4"))

        with mock.patch.object(macos_installer_handler, "measure_installer_app_size", return_value=16_500_000_000):
            self.assertEqual(
                macos_installer_handler.compute_min_partition_bytes("/Applications/Install macOS Tahoe.app"),
                17_000_000_000,
            )
        with mock.patch.object(macos_installer_handler, "measure_installer_app_size", return_value=0):
            self.assertEqual(
                macos_installer_handler.compute_min_partition_bytes("/nonexistent"),
                macos_installer_handler.MIN_INSTALLER_PARTITION_BYTES,
            )

    def test_list_disk_to_format_discovers_safe_gpt_partitions_only(self):
        diskutil_list = {
            "AllDisksAndPartitions": [
                {
                    "DeviceIdentifier": "disk0",
                    "Content": "GUID_partition_scheme",
                    "Partitions": [
                        {"DeviceIdentifier": "disk0s1", "Content": "EFI", "Size": 209_715_200},
                        {"DeviceIdentifier": "disk0s2", "Content": "Apple_HFS", "Size": 500_000_000_000},
                    ],
                },
                {
                    "DeviceIdentifier": "disk4",
                    "Content": "GUID_partition_scheme",
                    "Partitions": [
                        {"DeviceIdentifier": "disk4s1", "Content": "EFI", "Size": 209_715_200},
                        {"DeviceIdentifier": "disk4s2", "Content": "Apple_HFS", "Size": 22_000_000_000, "VolumeName": "SequoiaInst"},
                        {"DeviceIdentifier": "disk4s3", "Content": "Microsoft Basic Data", "Size": 25_000_000_000, "VolumeName": "UNMOUNTED_EXFAT"},
                        {"DeviceIdentifier": "disk4s4", "Content": "Apple_APFS", "Size": 40_000_000_000},
                        {"DeviceIdentifier": "disk4s5", "Content": "Apple_Boot", "Size": 650_000_000},
                        {"DeviceIdentifier": "disk4s6", "Content": "Apple_HFS", "Size": 500_000_000, "VolumeName": "Tiny"},
                        {"DeviceIdentifier": "disk4s7", "Content": "Apple_HFS", "Size": 20_000_000_000, "VolumeName": "ReadOnlyPart"},
                    ],
                },
                {
                    "DeviceIdentifier": "disk5",
                    "Content": "FDisk_partition_scheme",
                    "Partitions": [
                        {"DeviceIdentifier": "disk5s1", "Content": "Microsoft Basic Data", "Size": 32_000_000_000},
                    ],
                },
            ]
        }
        info_map = {
            "disk0": {"DeviceNode": "/dev/disk0", "MediaName": "APPLE SSD", "TotalSize": 512_000_000_000, "Internal": True, "Content": "GUID_partition_scheme"},
            "disk4": {"DeviceNode": "/dev/disk4", "MediaName": "SanDisk Extreme", "TotalSize": 128_000_000_000, "Internal": False, "Content": "GUID_partition_scheme"},
            "disk4s2": {"DeviceNode": "/dev/disk4s2", "VolumeName": "SequoiaInst", "TotalSize": 22_000_000_000, "FilesystemType": "hfs", "Content": "Apple_HFS", "Internal": False, "WritableMedia": True, "Writable": True, "WritableVolume": True, "MountPoint": "/Volumes/SequoiaInst"},
            "disk4s3": {"DeviceNode": "/dev/disk4s3", "VolumeName": "UNMOUNTED_EXFAT", "TotalSize": 25_000_000_000, "FilesystemType": "exfat", "Content": "Microsoft Basic Data", "Internal": False, "WritableMedia": True, "Writable": True, "WritableVolume": False, "MountPoint": ""},
            "disk4s6": {"DeviceNode": "/dev/disk4s6", "VolumeName": "Tiny", "TotalSize": 500_000_000, "FilesystemType": "hfs", "Content": "Apple_HFS", "Internal": False, "WritableMedia": True, "Writable": True, "MountPoint": ""},
            "disk4s7": {"DeviceNode": "/dev/disk4s7", "VolumeName": "ReadOnlyPart", "TotalSize": 20_000_000_000, "FilesystemType": "hfs", "Content": "Apple_HFS", "Internal": False, "WritableMedia": False, "Writable": False, "MountPoint": ""},
            "disk5": {"DeviceNode": "/dev/disk5", "MediaName": "MBR Flash", "TotalSize": 32_000_000_000, "Internal": False, "Content": "FDisk_partition_scheme"},
        }

        def _fake_diskutil(cmd, **kw):
            if cmd[1] == "list":
                return types.SimpleNamespace(returncode=0, stdout=plistlib.dumps(diskutil_list))
            if cmd[1] == "info":
                dev = cmd[-1]
                return types.SimpleNamespace(returncode=0, stdout=plistlib.dumps(info_map[dev]))
            raise AssertionError(f"Unexpected command: {cmd}")

        with mock.patch("opencore_legacy_patcher.support.macos_installer_handler.subprocess.run", side_effect=_fake_diskutil):
            found = macos_installer_handler.InstallerCreation().list_disk_to_format()

        self.assertNotIn("disk0", found)
        self.assertIn("disk4", found)
        self.assertIn("disk5", found)

        self.assertTrue(found["disk4"]["has_efi"])
        self.assertEqual(found["disk4"]["scheme"], "GUID_partition_scheme")
        self.assertEqual(set(found["disk4"]["partitions"].keys()), {"disk4s2", "disk4s3"})
        self.assertEqual(found["disk4"]["partitions"]["disk4s3"]["identifier"], "/dev/disk4s3")
        self.assertEqual(found["disk4"]["partitions"]["disk4s3"]["fs"], "exfat")

        # MBR disk is still offered for whole-disk erase, but exposes no single-partition targets
        self.assertFalse(found["disk5"]["has_efi"])
        self.assertEqual(found["disk5"]["partitions"], {})

    def test_populate_ocpbp_volume_stages_assets_and_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            payloads_dir = root / "payloads"
            payloads_dir.mkdir()
            autopkg = payloads_dir / "AutoPkg-Assets.pkg"
            autopkg.write_bytes(b"pkg")

            ub = root / "Universal-Binaries.dmg"
            ub.write_bytes(b"dmg")

            bin_dir = root / "dist"
            bin_dir.mkdir()
            ocpbp_bin = bin_dir / "ocpbp"
            ocpbp_bin.write_bytes(b"#!/bin/sh\necho ocpbp\n")

            ocpbp_mount = root / "Volumes_OCPBP"

            gconst = constants.Constants()
            gconst.original_path = root
            gconst.payload_path = payloads_dir
            gconst.launcher_binary = str(bin_dir / "OpenCore-Patcher")

            def _cp(cmd, **kw):
                src_path = Path(cmd[-2])
                dst_path = Path(cmd[-1])
                if src_path.is_dir():
                    shutil.copytree(src_path, dst_path, dirs_exist_ok=True)
                else:
                    shutil.copy2(src_path, dst_path)
                return types.SimpleNamespace(returncode=0)

            with (
                mock.patch("opencore_legacy_patcher.support.macos_installer_handler.generate_copy_arguments", side_effect=lambda s, d: ["cp", s, d]),
                mock.patch("opencore_legacy_patcher.support.macos_installer_handler.subprocess.run", side_effect=_cp),
            ):
                res = macos_installer_handler.InstallerCreation().populate_ocpbp_volume(
                    gconst,
                    ocpbp_mount,
                    installer_os_version="26.0",
                    installer_build="25A5279m",
                    target_model="MacPro6,1",
                    download_if_missing=False,
                )

            self.assertTrue((ocpbp_mount / "ocpbp").is_file())
            self.assertTrue((ocpbp_mount / "ocpbp.command").is_file())
            self.assertTrue((ocpbp_mount / "payloads").is_dir())
            self.assertEqual(res["payloads"], str(ocpbp_mount / "payloads"))
            self.assertTrue(os.access(ocpbp_mount / "ocpbp.command", os.X_OK))
            self.assertTrue((ocpbp_mount / "AutoPkg-Assets.pkg").is_file())
            self.assertTrue((ocpbp_mount / "Universal-Binaries.dmg").is_file())
            self.assertIsNotNone(res["manifest"])
            with (ocpbp_mount / ".ocpbp-manifest.plist").open("rb") as handle:
                manifest = plistlib.load(handle)
            self.assertEqual(manifest["InstallerOSVersion"], "26.0")
            self.assertEqual(manifest["TargetModel"], "MacPro6,1")


class TestWindowsESPInstallSafeguards(unittest.TestCase):
    def test_has_windows_bootloader_case_insensitive_and_strict(self):
        from opencore_legacy_patcher.support import install

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertFalse(install.disk_installation.has_windows_bootloader(root))

            # Empty EFI/Microsoft dir without bootmgfw.efi should not false-positive
            (root / "EFI/Microsoft/Boot").mkdir(parents=True)
            self.assertFalse(install.disk_installation.has_windows_bootloader(root))

            # Standard casing
            (root / "EFI/Microsoft/Boot/bootmgfw.efi").write_bytes(b"MZ")
            self.assertTrue(install.disk_installation.has_windows_bootloader(root))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "efi/MICROSOFT/boot").mkdir(parents=True)
            (root / "efi/MICROSOFT/boot/BOOTMGFW.EFI").write_bytes(b"MZ")
            self.assertTrue(install.disk_installation.has_windows_bootloader(root))

    def test_mount_efi_rejects_empty_mount_point(self):
        from opencore_legacy_patcher import constants
        from opencore_legacy_patcher.support import install

        gconst = constants.Constants()
        installer = install.disk_installation(gconst)

        def _fake_run(cmd, **kw):
            if cmd[:3] == ["/usr/sbin/diskutil", "info", "-plist"]:
                target = cmd[3]
                if target == "disk0s1":
                    return types.SimpleNamespace(
                        returncode=0,
                        stdout=plistlib.dumps({"ParentWholeDisk": "disk0", "MountPoint": "", "BusProtocol": "SATA"}),
                    )
                return types.SimpleNamespace(
                    returncode=0,
                    stdout=plistlib.dumps({"MediaName": "APPLE SSD", "SolidState": True}),
                )
            return types.SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

        with (
            mock.patch("opencore_legacy_patcher.support.install.subprocess_wrapper.run_as_root", return_value=types.SimpleNamespace(returncode=0, stdout=b"", stderr=b"")),
            mock.patch("opencore_legacy_patcher.support.install.subprocess.run", side_effect=_fake_run),
        ):
            self.assertIsNone(installer.mount_efi("disk0s1"))

    def test_install_opencore_windows_esp_cancel_and_confirm(self):
        from opencore_legacy_patcher import constants
        from opencore_legacy_patcher.support import install

        real_run = subprocess.run

        def _make_env(base: Path):
            mount_dir = base / "Volumes_EFI"
            (mount_dir / "EFI/Microsoft/Boot").mkdir(parents=True)
            (mount_dir / "EFI/Microsoft/Boot/bootmgfw.efi").write_bytes(b"WINBOOT")
            (mount_dir / "EFI/BOOT").mkdir(parents=True)
            (mount_dir / "EFI/BOOT/BOOTx64.efi").write_bytes(b"WINFALLBACK")

            payload_root = base / "payloads"
            (payload_root / "Icon").mkdir(parents=True)
            for name in (".VolumeIcon.icns",):
                (payload_root / "Icon" / name).write_bytes(b"ICNS")

            gconst = constants.Constants()
            gconst.current_path = base
            gconst.payload_path = payload_root
            gconst.recovery_status = False
            gconst.boot_efi = False
            gconst.commit_info = ("refs/tags/3.0.0", "2026-12-08", "")

            oc_rel = gconst.opencore_release_folder
            (oc_rel / "EFI/OC").mkdir(parents=True)
            (oc_rel / "EFI/OC/OpenCore.efi").write_bytes(b"OC")
            (oc_rel / "System/Library/CoreServices").mkdir(parents=True)
            (oc_rel / "System/Library/CoreServices/boot.efi").write_bytes(b"BOOT")
            (payload_root / "Tools").mkdir(parents=True, exist_ok=True)
            (payload_root / "Icon/DriveInternal.icns").write_bytes(b"ICNS")
            (payload_root / "Icon/DriveSSD.icns").write_bytes(b"ICNS")
            (payload_root / "Icon/DriveExternal.icns").write_bytes(b"ICNS")
            (payload_root / "Icon/DriveSD.icns").write_bytes(b"ICNS")
            return gconst, mount_dir

        # Case 1: callback declines -> partition untouched and cleanly unmounted
        with tempfile.TemporaryDirectory() as tmp:
            gconst, mount_dir = _make_env(Path(tmp))
            unmounted = []

            def _fake_run(cmd, **kw):
                if cmd[:3] == ["/usr/sbin/diskutil", "info", "-plist"]:
                    if cmd[3] == "disk0s1":
                        return types.SimpleNamespace(
                            returncode=0,
                            stdout=plistlib.dumps({"ParentWholeDisk": "disk0", "MountPoint": str(mount_dir), "BusProtocol": "SATA"}),
                        )
                    return types.SimpleNamespace(
                        returncode=0,
                        stdout=plistlib.dumps({"MediaName": "APPLE SSD", "SolidState": True}),
                    )
                if cmd[:2] == ["/usr/sbin/diskutil", "umount"]:
                    unmounted.append(Path(cmd[2]))
                    return types.SimpleNamespace(returncode=0, stdout=b"", stderr=b"")
                raise AssertionError(f"Unexpected mutating command on cancel: {cmd}")

            installer = install.disk_installation(gconst)
            with (
                mock.patch("opencore_legacy_patcher.support.install.subprocess_wrapper.run_as_root", return_value=types.SimpleNamespace(returncode=0, stdout=b"", stderr=b"")),
                mock.patch("opencore_legacy_patcher.support.install.subprocess.run", side_effect=_fake_run),
            ):
                ok = installer.install_opencore("disk0s1", confirm_windows_esp=lambda part, mp: False)

            self.assertFalse(ok)
            self.assertEqual(unmounted, [mount_dir])
            self.assertFalse((mount_dir / "EFI/OC").exists())
            self.assertFalse((mount_dir / "System").exists())
            self.assertEqual((mount_dir / "EFI/Microsoft/Boot/bootmgfw.efi").read_bytes(), b"WINBOOT")
            self.assertEqual((mount_dir / "EFI/BOOT/BOOTx64.efi").read_bytes(), b"WINFALLBACK")

        # Case 2: callback confirms -> installs OC while preserving Windows bootloader
        with tempfile.TemporaryDirectory() as tmp:
            gconst, mount_dir = _make_env(Path(tmp))
            unmounted = []
            disklabel_calls = []

            def _fake_run(cmd, **kw):
                if cmd[:3] == ["/usr/sbin/diskutil", "info", "-plist"]:
                    if cmd[3] == "disk0s1":
                        return types.SimpleNamespace(
                            returncode=0,
                            stdout=plistlib.dumps({"ParentWholeDisk": "disk0", "MountPoint": str(mount_dir), "BusProtocol": "SATA"}),
                        )
                    return types.SimpleNamespace(
                        returncode=0,
                        stdout=plistlib.dumps({"MediaName": "APPLE SSD", "SolidState": True}),
                    )
                if cmd[:2] == ["/usr/sbin/diskutil", "umount"]:
                    unmounted.append(Path(cmd[2]))
                    return types.SimpleNamespace(returncode=0, stdout=b"", stderr=b"")
                if cmd[0] == gconst.disklabel_path:
                    disklabel_calls.append(cmd)
                    return types.SimpleNamespace(returncode=0, stdout=b"", stderr=b"")
                return real_run(cmd, **kw)

            installer = install.disk_installation(gconst)
            with (
                mock.patch("opencore_legacy_patcher.support.install.subprocess_wrapper.run_as_root", return_value=types.SimpleNamespace(returncode=0, stdout=b"", stderr=b"")),
                mock.patch("opencore_legacy_patcher.support.install.subprocess.run", side_effect=_fake_run),
                self.assertLogs(level="WARNING") as logs,
            ):
                ok = installer.install_opencore("disk0s1", confirm_windows_esp=lambda part, mp: True)

            self.assertTrue(ok)
            self.assertEqual(unmounted, [mount_dir])
            self.assertTrue((mount_dir / "EFI/OC/OpenCore.efi").is_file())
            self.assertTrue((mount_dir / "System/Library/CoreServices/boot.efi").is_file())
            self.assertEqual((mount_dir / "EFI/Microsoft/Boot/bootmgfw.efi").read_bytes(), b"WINBOOT")
            self.assertEqual(len(disklabel_calls), 1)
            self.assertTrue(any("EFI/Microsoft/Boot/bootmgfw.efi" in line for line in logs.output))

    def test_windows_shared_esp_config_invariants(self):
        from opencore_legacy_patcher import constants
        from opencore_legacy_patcher.efi_builder import build

        with tempfile.TemporaryDirectory() as tmp:
            gconst = constants.Constants()
            gconst.current_path = Path(tmp)
            gconst.custom_model = "MacBookPro9,2"
            gconst.validate = False

            build.BuildOpenCore("MacBookPro9,2", gconst)
            with Path(gconst.plist_path).open("rb") as handle:
                cfg = plistlib.load(handle)

            self.assertIn("\\EFI\\Microsoft\\Boot\\bootmgfw.efi", cfg["Misc"]["BlessOverride"])
            self.assertEqual(cfg["Misc"]["Boot"]["LauncherOption"], "Full")
            self.assertTrue(cfg["Misc"]["Security"]["AllowSetDefault"])
            self.assertTrue(cfg["UEFI"]["Quirks"]["RequestBootVarRouting"])
            self.assertTrue(cfg["Misc"]["Boot"]["PickerAttributes"] & 0x80)


class TestFusionDriveDetection(unittest.TestCase):
    def test_detect_fusion_drive_variants(self):
        from opencore_legacy_patcher.support import utilities

        def _run_with(root_plist, apfs_plist):
            def _fake_run(cmd, **kw):
                if cmd == ["/usr/sbin/diskutil", "info", "-plist", "/"]:
                    if root_plist is None:
                        return types.SimpleNamespace(returncode=1, stdout=b"", stderr=b"err")
                    return types.SimpleNamespace(returncode=0, stdout=plistlib.dumps(root_plist), stderr=b"")
                if cmd == ["/usr/sbin/diskutil", "apfs", "list", "-plist"]:
                    if apfs_plist is None:
                        return types.SimpleNamespace(returncode=1, stdout=b"", stderr=b"err")
                    return types.SimpleNamespace(returncode=0, stdout=plistlib.dumps(apfs_plist), stderr=b"")
                raise AssertionError(f"Unexpected cmd: {cmd}")

            with mock.patch("opencore_legacy_patcher.support.utilities.subprocess.run", side_effect=_fake_run):
                return utilities.detect_fusion_drive()

        # Standard single-store APFS
        self.assertFalse(
            _run_with(
                {"APFSPhysicalStores": [{"APFSPhysicalStore": "disk0s2"}]},
                {"Containers": [{"ContainerReference": "disk1", "Fusion": False, "PhysicalStores": [{"DeviceIdentifier": "disk0s2"}]}]},
            )
        )
        # APFS Fusion root (2 physical stores)
        self.assertTrue(
            _run_with(
                {"APFSPhysicalStores": [{"APFSPhysicalStore": "disk0s2"}, {"APFSPhysicalStore": "disk1s2"}]},
                {"Containers": []},
            )
        )
        # CoreStorage Fusion root
        self.assertTrue(
            _run_with(
                {"CoreStorageLogicalVolumeGroupFusionDrive": True},
                {"Containers": []},
            )
        )
        # Secondary APFS Fusion container flagged via Fusion=True
        self.assertTrue(
            _run_with(
                {"APFSPhysicalStores": [{"APFSPhysicalStore": "disk0s2"}]},
                {"Containers": [{"ContainerReference": "disk3", "Fusion": True, "PhysicalStores": [{"DeviceIdentifier": "disk2s2"}]}]},
            )
        )
        # Secondary APFS Fusion container flagged via 2 PhysicalStores
        self.assertTrue(
            _run_with(
                {"APFSPhysicalStores": [{"APFSPhysicalStore": "disk0s2"}]},
                {"Containers": [{"ContainerReference": "disk3", "PhysicalStores": [{"DeviceIdentifier": "disk1s2"}, {"DeviceIdentifier": "disk2s2"}]}]},
            )
        )
        # Missing/failing diskutil returns False safely
        self.assertFalse(_run_with(None, None))


if __name__ == "__main__":
    unittest.main()
