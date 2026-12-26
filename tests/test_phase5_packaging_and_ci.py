import ast
import contextlib
import os
import plistlib
import runpy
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


class _AutoWxModule(types.ModuleType):
    def __init__(self, name: str):
        super().__init__(name)
        self.__path__ = []
        self.Frame = type("Frame", (), {})
        self.Dialog = type("Dialog", (), {})
        self.CheckBox = type("CheckBox", (), {})
        self.Event = object
        self.YES = 2
        self.NO = 8
        self.OK = 4
        self.CANCEL = 16
        self.ID_YES = 5103
        self.ID_NO = 5104
        self.ID_OK = 5100
        self.ID_CANCEL = 5101
        self.YES_NO = 10
        self.NO_DEFAULT = 128
        self.ICON_WARNING = 4
        self.ICON_QUESTION = 8
        self.ICON_INFORMATION = 16
        self.ICON_ERROR = 32
        self.FONTWEIGHT_BOLD = 1
        self.FONTWEIGHT_NORMAL = 0
        self.HORIZONTAL = 1
        self.DEFAULT_FRAME_STYLE = 0
        self.RESIZE_BORDER = 0
        self.MAXIMIZE_BOX = 0
        self.MessageBox = lambda *a, **kw: self.NO
        self.CallAfter = lambda fn, *a, **kw: fn(*a, **kw)
        self.Yield = lambda *a, **kw: None

    def __getattr__(self, item: str):
        return type(item, (), {})


install_linux_stubs_if_needed(include_packaging_stubs=True)

REPO_ROOT = Path(__file__).resolve().parent.parent


class Phase5PackagingAndCITests(unittest.TestCase):
    def test_ocpbp_cli_entrypoint_invokes_headless_main_without_wx(self):
        entry_file = REPO_ROOT / "ocpbp_cli.py"
        self.assertTrue(entry_file.is_file())
        source = entry_file.read_text(encoding="utf-8")
        self.assertIn("application_entry.main(headless=True)", source)
        self.assertNotIn("wx_gui", source)
        self.assertNotIn("import wx", source)

        with mock.patch("opencore_legacy_patcher.application_entry.main") as main_mock:
            runpy.run_path(str(entry_file), run_name="__main__")
        main_mock.assert_called_once_with(headless=True)

    def test_pyinstaller_spec_excludes_gui_and_keeps_ocpbp_payload_free(self):
        spec_file = REPO_ROOT / "OpenCore-Post-Boot-Patcher.spec"
        self.assertTrue(spec_file.is_file())
        spec_src = spec_file.read_text(encoding="utf-8")
        # Ensure AST syntax is clean
        ast.parse(spec_src)

        self.assertIn('"ocpbp_cli.py"', spec_src)
        self.assertIn('name="ocpbp"', spec_src)
        self.assertIn("console=True", spec_src)
        self.assertIn('target_arch="universal2"', spec_src)
        self.assertIn("datas = []", spec_src)
        self.assertNotIn('datas.append(("payloads"', spec_src)
        for excluded in ("wx", "wxPython", "applescript", "AppKit", "opencore_legacy_patcher.wx_gui"):
            self.assertIn(f'"{excluded}"', spec_src)

    def test_application_builder_separates_standard_and_ocpbp_variants(self):
        from ci_tooling.build_modules import application

        with tempfile.TemporaryDirectory() as tmp:
            old_cwd = os.getcwd()
            try:
                os.chdir(tmp)
                dist_dir = Path(tmp) / "dist"
                dist_dir.mkdir()
                fake_ocpbp = dist_dir / "ocpbp"

                headless_cmds = []

                def _fake_headless_cmd(cmd, **kw):
                    headless_cmds.append(cmd)
                    if "./OpenCore-Post-Boot-Patcher.spec" in cmd:
                        fake_ocpbp.write_bytes(b"\xcf\xfa\xed\xfe\x00\x0D\x0A\x00rest")
                    return types.SimpleNamespace(returncode=0)

                with mock.patch("ci_tooling.build_modules.application.subprocess_wrapper.run_and_verify", side_effect=_fake_headless_cmd):
                    application.GenerateHeadlessApplication().generate()

                self.assertIn(b"\x00\x0A\x0A\x00", fake_ocpbp.read_bytes())
                self.assertEqual(len(headless_cmds), 2)
                self.assertIn("./OpenCore-Post-Boot-Patcher.spec", headless_cmds[0])
                self.assertEqual(headless_cmds[1][:4], ["/usr/bin/codesign", "--force", "--sign", "-"])

                Path("payloads/Icon/AppIcons").mkdir(parents=True)
                Path("payloads/Icon/AppIcons/OC-Patcher.icns").write_bytes(b"icns")
                Path("payloads/Icon/AppIcons/Assets.car").write_bytes(b"car")

                # Standard variant: must NOT embed Contents/MacOS/ocpbp and sets OCPBPEnabled=False
                std_app = dist_dir / "OpenCore-Patcher.app"
                (std_app / "Contents/MacOS").mkdir(parents=True)
                (std_app / "Contents/Resources").mkdir(parents=True)
                with (std_app / "Contents/Info.plist").open("wb") as handle:
                    plistlib.dump({"CFBundleName": "OpenCore Legacy Patcher"}, handle)

                std_copies = []
                with (
                    mock.patch("ci_tooling.build_modules.application.generate_copy_arguments", side_effect=lambda s, d: ["cp", str(s), str(d)]),
                    mock.patch("ci_tooling.build_modules.application.subprocess_wrapper.run_and_verify", side_effect=lambda cmd, **kw: std_copies.append(cmd) or types.SimpleNamespace(returncode=0)),
                ):
                    gen_std = application.GenerateApplication(include_ocpbp=False, output_dir=dist_dir)
                    gen_std._embed_git_data()
                    gen_std._embed_resources()

                self.assertFalse(any("ocpbp" in c[2] for c in std_copies))
                std_plist = plistlib.loads((std_app / "Contents/Info.plist").read_bytes())
                self.assertIs(std_plist["OCPBPEnabled"], False)
                self.assertNotIn("OCPBPVersion", std_plist)

                # OCPBP variant: embeds Contents/MacOS/ocpbp and sets OCPBPEnabled=True + OCPBPVersion
                ocpbp_out_dir = dist_dir / "ocpbp-variant"
                ocpbp_app = ocpbp_out_dir / "OpenCore-Patcher.app"
                (ocpbp_app / "Contents/MacOS").mkdir(parents=True)
                (ocpbp_app / "Contents/Resources").mkdir(parents=True)
                with (ocpbp_app / "Contents/Info.plist").open("wb") as handle:
                    plistlib.dump({"CFBundleName": "OpenCore Legacy Patcher"}, handle)

                ocpbp_copies = []
                with (
                    mock.patch("ci_tooling.build_modules.application.generate_copy_arguments", side_effect=lambda s, d: ["cp", str(s), str(d)]),
                    mock.patch("ci_tooling.build_modules.application.subprocess_wrapper.run_and_verify", side_effect=lambda cmd, **kw: ocpbp_copies.append(cmd) or types.SimpleNamespace(returncode=0)),
                ):
                    gen_ocpbp = application.GenerateApplication(include_ocpbp=True, output_dir=ocpbp_out_dir)
                    gen_ocpbp._embed_git_data()
                    gen_ocpbp._embed_resources()

                self.assertTrue(
                    any("dist/ocpbp" in c[1] and c[2].endswith("Contents/MacOS/ocpbp") for c in ocpbp_copies),
                    f"Expected Contents/MacOS/ocpbp copy in {ocpbp_copies}",
                )
                ocpbp_plist = plistlib.loads((ocpbp_app / "Contents/Info.plist").read_bytes())
                self.assertIs(ocpbp_plist["OCPBPEnabled"], True)
                self.assertTrue(ocpbp_plist.get("OCPBPVersion"))
            finally:
                os.chdir(old_cwd)

    def test_build_project_command_and_workflows_cover_dual_variants_and_signing(self):
        build_script = (REPO_ROOT / "Build-Project.command").read_text(encoding="utf-8")
        self.assertIn("--build-variant", build_script)
        self.assertIn("--prepare-ocpbp", build_script)
        self.assertIn("GenerateHeadlessApplication", build_script)
        self.assertIn("OpenCore-Patcher-OCPBP.pkg", build_script)
        self.assertIn("AutoPkg-Assets-OCPBP.pkg", build_script)
        self.assertLess(
            build_script.index("GenerateHeadlessApplication"),
            build_script.index("GenerateApplication"),
            "Headless ocpbp must be built before OpenCore-Patcher-OCPBP.app so it can be embedded",
        )

        validate_yml = (REPO_ROOT / ".github/workflows/validate-external.yml").read_text(encoding="utf-8")
        self.assertIn("python3 -m unittest discover -s tests", validate_yml)
        self.assertIn("python3 ocpbp_cli.py --validate", validate_yml)
        self.assertIn("python3 OpenCore-Patcher-GUI.command --validate", validate_yml)

        release_yml = (REPO_ROOT / ".github/workflows/build-app-wxpython.yml").read_text(encoding="utf-8")
        self.assertIn("Build-Project.command", release_yml)
        self.assertIn("--build-variant all", release_yml)
        self.assertIn("/Library/Frameworks/Python.framework/Versions/3.11/bin/python3", release_yml)
        self.assertIn('lipo -archs "$bin"', release_yml)
        self.assertIn("dist/ocpbp", release_yml)
        self.assertIn("dist/OpenCore-Patcher.app/Contents/MacOS/OpenCore-Patcher", release_yml)
        self.assertIn("dist/ocpbp-variant/OpenCore-Patcher.app/Contents/MacOS/OpenCore-Patcher", release_yml)
        self.assertIn("dist/ocpbp-variant/OpenCore-Patcher.app/Contents/MacOS/ocpbp", release_yml)
        self.assertIn("OpenCore-Patcher.pkg", release_yml)
        self.assertIn("OpenCore-Patcher-OCPBP.pkg", release_yml)
        self.assertIn("AutoPkg-Assets.pkg", release_yml)
        self.assertIn("AutoPkg-Assets-OCPBP.pkg", release_yml)
        self.assertIn("ocpbp-macos-universal2.zip", release_yml)
        self.assertIn("ORG_MAC_DEVELOPER_ID_APPLICATION_IDENTITY", release_yml)
        self.assertIn("xcrun stapler validate", release_yml)

        reqs = (REPO_ROOT / "requirements.txt").read_text(encoding="utf-8")
        self.assertIn("wxpython==4.2.2", reqs)

    def test_gui_flash_panel_gates_ocpbp_by_variant_and_uses_partition3(self):
        wx_stub = _AutoWxModule("wx")
        wx_adv = _AutoWxModule("wx.adv")
        wx_html2 = _AutoWxModule("wx.html2")
        wx_stub.adv = wx_adv
        wx_stub.html2 = wx_html2
        stub_modules = {
            "wx": wx_stub,
            "wx.adv": wx_adv,
            "wx.html2": wx_html2,
            "markdown2": types.ModuleType("markdown2"),
        }

        with mock.patch.dict(sys.modules, stub_modules):
            from opencore_legacy_patcher import constants
            from opencore_legacy_patcher.wx_gui import gui_macos_installer_flash

            # Standard build disables OCPBP UI even if checkbox is somehow present
            gconst_std = constants.Constants()
            gconst_std.ocpbp_bundled_build = False
            gconst_std.custom_model = None
            gconst_std.computer = types.SimpleNamespace(real_model="Hackintosh1,1")
            gconst_std.host_is_hackintosh = True

            panel_std = gui_macos_installer_flash.macOSInstallerFlashPanel.__new__(
                gui_macos_installer_flash.macOSInstallerFlashPanel
            )
            panel_std.constants = gconst_std
            panel_std.build_ocpbp_usb = False
            panel_std.selected_ocpbp_layout = None
            panel_std.ocpbp_checkbox = types.SimpleNamespace(GetValue=lambda: True)
            self.assertFalse(panel_std._is_ocpbp_ui_enabled())

            # OCPBP-bundled build enforces Target Model before erasing
            gconst = constants.Constants()
            gconst.ocpbp_bundled_build = True
            gconst.custom_model = None
            gconst.computer = types.SimpleNamespace(real_model="Hackintosh1,1")
            gconst.host_is_hackintosh = True

            panel = gui_macos_installer_flash.macOSInstallerFlashPanel.__new__(
                gui_macos_installer_flash.macOSInstallerFlashPanel
            )
            panel.constants = gconst
            panel.build_ocpbp_usb = True
            panel.selected_ocpbp_layout = None
            panel.ocpbp_checkbox = types.SimpleNamespace(GetValue=lambda: True)

            disk = {"identifier": "/dev/disk4", "name": "USB 64GB", "size": 64_000_000_000}
            installer = {"Short Name": "Sequoia", "Path": "/Applications/Install macOS Sequoia.app", "OS": 24}

            with mock.patch("opencore_legacy_patcher.wx_gui.gui_macos_installer_flash.wx.MessageBox") as msgbox:
                panel.on_select_disk(disk, installer)

            msgbox.assert_called_once()
            self.assertIn("Target Model", msgbox.call_args.args[1])

            # Verify _install_installer_pkg writes assets to s3 OCPBP mount without /Library/Packages on s2
            with tempfile.TemporaryDirectory() as tmp:
                s2_mount = Path(tmp) / "Install_macOS"
                s3_mount = Path(tmp) / "OCPBP"
                (s2_mount / "System/Library/CoreServices").mkdir(parents=True)
                s3_mount.mkdir(parents=True)
                with (s2_mount / "System/Library/CoreServices/SystemVersion.plist").open("wb") as handle:
                    plistlib.dump({"ProductVersion": "15.2", "ProductBuildVersion": "24C101"}, handle)

                gconst.computer = types.SimpleNamespace(real_model="MacPro6,1")
                gconst.host_is_hackintosh = False
                panel.build_ocpbp_usb = True

                autopkg_mock = mock.Mock()
                populate_mock = mock.Mock(return_value={"mount_path": str(s3_mount)})
                metallib_mock = mock.Mock()
                kdk_mock = mock.Mock()
                panel._auto_package_handler = autopkg_mock
                panel._chainload_metallib = metallib_mock
                panel._kdk_chainload = kdk_mock
                panel._read_disk_mb = mock.Mock(return_value=0.0)

                asset_state = {
                    "stage": "",
                    "detail": "",
                    "download": None,
                    "copy_label": None,
                    "copy_base_mb": 0.0,
                    "failed": [],
                }

                def _grab_mount(part):
                    return str(s2_mount) if part.endswith("s2") else str(s3_mount)

                with (
                    mock.patch("opencore_legacy_patcher.wx_gui.gui_macos_installer_flash.utilities.grab_mount_point_from_disk", side_effect=_grab_mount),
                    mock.patch("opencore_legacy_patcher.wx_gui.gui_macos_installer_flash.macos_installer_handler.InstallerCreation.populate_ocpbp_volume", populate_mock),
                ):
                    panel._install_installer_pkg("/dev/disk4", "disk4", asset_state)

                self.assertFalse((s2_mount / "Library/Packages").exists())
                autopkg_mock.assert_called_once()
                self.assertEqual(autopkg_mock.call_args.args[0], s3_mount)
                populate_mock.assert_called_once()
                self.assertEqual(metallib_mock.call_args.args[2], s3_mount)
                self.assertEqual(kdk_mock.call_args.args[2], s3_mount)

                # Verify _prepare_resources passes ocpbp_enabled=True and layout partition size
                panel.selected_ocpbp_layout = {"installer_size_arg": "19G"}
                with (
                    mock.patch("opencore_legacy_patcher.wx_gui.gui_macos_installer_flash.gui_support.wait_for_thread", side_effect=lambda t: t.join()),
                    mock.patch("opencore_legacy_patcher.wx_gui.gui_macos_installer_flash.macos_installer_handler.InstallerCreation.generate_installer_creation_script", return_value=True) as gen_script,
                ):
                    ok = panel._prepare_resources("/Applications/Install macOS Sequoia.app", "/dev/disk4")
                self.assertTrue(ok)
                gen_script.assert_called_once_with(
                    gconst.payload_path,
                    "/Applications/Install macOS Sequoia.app",
                    "/dev/disk4",
                    ocpbp_enabled=True,
                    installer_partition_size="19G",
                )

                # Verify single-partition mode overrides OCPBP, targets disk4s3 for script/assets/validation
                panel.build_ocpbp_usb = True
                panel.ocpbp_requested = True
                panel.ocpbp_checkbox = None
                part_target = {
                    "identifier": "/dev/disk4s3",
                    "partition": "disk4s3",
                    "name": "SequoiaPart",
                    "size": 25_000_000_000,
                    "fs": "hfs",
                }
                with mock.patch("opencore_legacy_patcher.wx_gui.gui_macos_installer_flash.wx.MessageBox", return_value=wx_stub.NO) as part_msgbox:
                    panel.on_select_disk(disk, installer, target_partition=part_target)
                self.assertFalse(panel.build_ocpbp_usb)
                self.assertEqual(panel.selected_target_partition, "/dev/disk4s3")
                part_msgbox.assert_called_once()
                self.assertIn("disk4s3", part_msgbox.call_args.args[0])
                self.assertIn("remain untouched", part_msgbox.call_args.args[0])

                with (
                    mock.patch("opencore_legacy_patcher.wx_gui.gui_macos_installer_flash.gui_support.wait_for_thread", side_effect=lambda t: t.join()),
                    mock.patch("opencore_legacy_patcher.wx_gui.gui_macos_installer_flash.macos_installer_handler.InstallerCreation.generate_installer_creation_script", return_value=True) as gen_part_script,
                ):
                    ok_part = panel._prepare_resources(
                        "/Applications/Install macOS Sequoia.app",
                        "/dev/disk4",
                        target_partition="/dev/disk4s3",
                    )
                self.assertTrue(ok_part)
                gen_part_script.assert_called_once_with(
                    gconst.payload_path,
                    "/Applications/Install macOS Sequoia.app",
                    "/dev/disk4",
                    target_partition="/dev/disk4s3",
                )

                part_mount = Path(tmp) / "Part_s3"
                (part_mount / "System/Library/CoreServices").mkdir(parents=True)
                with (part_mount / "System/Library/CoreServices/SystemVersion.plist").open("wb") as handle:
                    plistlib.dump({"ProductVersion": "15.2", "ProductBuildVersion": "24C101"}, handle)

                autopkg_part_mock = mock.Mock()
                metallib_part_mock = mock.Mock()
                kdk_part_mock = mock.Mock()
                panel._auto_package_handler = autopkg_part_mock
                panel._chainload_metallib = metallib_part_mock
                panel._kdk_chainload = kdk_part_mock
                asset_state_part = {
                    "stage": "",
                    "detail": "",
                    "download": None,
                    "copy_label": None,
                    "copy_base_mb": 0.0,
                    "failed": [],
                }
                with mock.patch(
                    "opencore_legacy_patcher.wx_gui.gui_macos_installer_flash.utilities.grab_mount_point_from_disk",
                    side_effect=lambda dev: str(part_mount) if dev == "/dev/disk4s3" else "",
                ):
                    panel._install_installer_pkg("/dev/disk4", "disk4", asset_state_part, installer_partition="/dev/disk4s3")
                self.assertEqual(autopkg_part_mock.call_args.args[0], part_mount / "Library/Packages")
                self.assertEqual(metallib_part_mock.call_args.args[2], part_mount / "Library/Packages")
                self.assertEqual(kdk_part_mock.call_args.args[2], part_mount / "Library/Packages")

                # Verify _validate_installer_pkg reports clean error when mount point cannot be resolved
                with (
                    mock.patch("opencore_legacy_patcher.wx_gui.gui_macos_installer_flash.gui_support.wait_for_thread", side_effect=lambda t: t.join()),
                    mock.patch("opencore_legacy_patcher.wx_gui.gui_macos_installer_flash.utilities.grab_mount_point_from_disk", return_value=""),
                ):
                    err = panel._validate_installer_pkg("/dev/disk4", installer_partition="/dev/disk4s3")
                self.assertIn("/dev/disk4s3", err)

    def test_gui_build_panel_enforces_usb_efi_flags_without_mutating_session_constants(self):
        wx_stub = _AutoWxModule("wx")
        wx_adv = _AutoWxModule("wx.adv")
        wx_html2 = _AutoWxModule("wx.html2")
        wx_stub.adv = wx_adv
        wx_stub.html2 = wx_html2
        stub_modules = {
            "wx": wx_stub,
            "wx.adv": wx_adv,
            "wx.html2": wx_html2,
            "markdown2": types.ModuleType("markdown2"),
        }

        with mock.patch.dict(sys.modules, stub_modules):
            from contextlib import nullcontext
            from opencore_legacy_patcher import constants
            from opencore_legacy_patcher.ocpbp import esp_sync
            from opencore_legacy_patcher.wx_gui import gui_build

            with tempfile.TemporaryDirectory() as tmp:
                gconst = constants.Constants()
                gconst.current_path = Path(tmp)
                gconst.custom_model = "MacPro6,1"
                gconst.sip_status = True
                gconst.secure_status = True
                gconst.ocpbp_usb_efi_enforce = True

                bp = gui_build.BuildPanel.__new__(gui_build.BuildPanel)
                bp.constants = gconst
                bp.log_panel = types.SimpleNamespace(text_box=object())
                bp.build_successful = False

                def _fake_build(model, bconst):
                    self.assertFalse(bconst.sip_status)
                    self.assertFalse(bconst.secure_status)
                    Path(bconst.oc_folder).mkdir(parents=True, exist_ok=True)
                    with Path(bconst.plist_path).open("wb") as handle:
                        plistlib.dump({
                            "NVRAM": {
                                "Add": {esp_sync.APPLE_NVRAM_GUID: {}, esp_sync.OCLP_NVRAM_GUID: {}},
                                "Delete": {},
                            },
                            "Misc": {"Security": {"SecureBootModel": "Default"}},
                            "Kernel": {"Patch": []},
                        }, handle)

                with (
                    mock.patch("opencore_legacy_patcher.wx_gui.gui_build.gui_support.capture_logs", return_value=nullcontext()),
                    mock.patch("opencore_legacy_patcher.wx_gui.gui_build.build.BuildOpenCore", side_effect=_fake_build),
                ):
                    bp._build()

                self.assertTrue(bp.build_successful)
                self.assertTrue(gconst.sip_status)
                self.assertTrue(gconst.secure_status)
                self.assertFalse(gconst.ocpbp_usb_efi_enforce)
                inspected = esp_sync.inspect_efi_config(gconst.plist_path)
                self.assertTrue(inspected["ready_for_root_patch"])

    def test_invalid_target_vol_fails_loudly_and_grab_mount_handles_unmounted(self):
        from opencore_legacy_patcher import constants
        from opencore_legacy_patcher.support import utilities
        from opencore_legacy_patcher.sys_patch.patchsets import HardwarePatchsetDetection

        gconst = constants.Constants()
        gconst.computer = types.SimpleNamespace(real_model="MacPro6,1", gpus=[], wifi=None, ethernet=[], usb_controllers=[], pcie_webcam=False, t1_chip=False, internal_keyboard_type="", trackpad_type="", backlight_type="", gmux_version=None, audio_type="", legacy_audio=False, modern_audio=False, webcam_type="", rosetta_active=False)

        with mock.patch("opencore_legacy_patcher.sys_patch.mount.APFSVolumeResolver.resolve_target", side_effect=RuntimeError("not found")):
            with self.assertRaises(RuntimeError):
                HardwarePatchsetDetection(gconst, target_root="/nonexistent/volume")

        with mock.patch("opencore_legacy_patcher.support.utilities.subprocess.run", return_value=types.SimpleNamespace(returncode=0, stdout=plistlib.dumps({"DeviceIdentifier": "disk4s3"}))):
            self.assertEqual(utilities.grab_mount_point_from_disk("disk4s3"), "")

    def test_wireless_card_initializes_country_code_and_validation_unmount_retries(self):
        from opencore_legacy_patcher import constants
        from opencore_legacy_patcher.detections import device_probe
        from opencore_legacy_patcher.support import validation

        wifi = device_probe.Broadcom(vendor_id=0x14E4, device_id=0x43BA, class_code=0x028000)
        self.assertIsNone(wifi.country_code)
        self.assertIn("country_code=None", repr(wifi))

        with tempfile.TemporaryDirectory() as tmp:
            gconst = constants.Constants()
            payload_dir = Path(tmp) / "payloads"
            gconst.payload_path = payload_dir
            mount_dir = payload_dir / "Universal-Binaries"
            overlay_file = payload_dir / "Universal-Binaries_overlay"
            mount_dir.mkdir(parents=True)
            overlay_file.write_bytes(b"overlay")

            pv = validation.PatcherValidation.__new__(validation.PatcherValidation)
            pv.constants = gconst

            detach_results = [
                types.SimpleNamespace(returncode=16, stdout=b"hdiutil: couldn't eject - Resource busy", stderr=b""),
                types.SimpleNamespace(returncode=0, stdout=b"", stderr=b""),
            ]
            with (
                mock.patch("opencore_legacy_patcher.support.validation.Path.is_mount", side_effect=[True, True, False]),
                mock.patch("opencore_legacy_patcher.support.validation.subprocess.run", side_effect=detach_results + [types.SimpleNamespace(returncode=0, stdout=b"", stderr=b"")]) as run_mock,
                mock.patch("opencore_legacy_patcher.support.validation.time.sleep") as sleep_mock,
            ):
                pv._unmount_dmg()

            self.assertEqual(sleep_mock.call_count, 1)
            self.assertEqual(run_mock.call_count, 3)
            self.assertIn("detach", [str(x) for x in run_mock.call_args_list[0].args[0]])
            self.assertIn("/bin/rm", [str(x) for x in run_mock.call_args_list[2].args[0]])

    def test_sign_notarize_retries_transient_upload_timeout_and_rejects_invalid_immediately(self):
        from ci_tooling.build_modules.sign_notarize import SignAndNotarize

        with tempfile.TemporaryDirectory() as tmp:
            pkg = Path(tmp) / "AutoPkg-Assets.pkg"
            pkg.write_bytes(b"pkg")

            sn = SignAndNotarize(
                path=pkg,
                signing_identity="Developer ID Installer: Example",
                notarization_keychain_profile="AppSign",
            )

            # Transient S3 connect timeout retries and succeeds on second attempt, then staples.
            transient_results = [
                types.SimpleNamespace(returncode=1, stdout="", stderr="Error: abortedUpload(..., error: HTTPClientError.connectTimeout)"),
                types.SimpleNamespace(returncode=0, stdout="  id: abc-123\n  status: Accepted\n", stderr=""),
                types.SimpleNamespace(returncode=0, stdout="The staple and validate action worked!\n", stderr=""),
            ]
            with (
                mock.patch("ci_tooling.build_modules.sign_notarize.subprocess.run", side_effect=transient_results) as run_mock,
                mock.patch("ci_tooling.build_modules.sign_notarize.time.sleep") as sleep_mock,
            ):
                sn._notarize_and_staple(["--keychain-profile", "AppSign"])

            self.assertEqual(run_mock.call_count, 3)
            sleep_mock.assert_called_once_with(15)

            # Real notarization rejection (has submission id) must NOT retry and fetches notarytool log.
            invalid_results = [
                types.SimpleNamespace(returncode=0, stdout="  id: sub-999\n  status: Invalid\n", stderr=""),
                types.SimpleNamespace(returncode=0, stdout='{"status": "Invalid", "issues": []}', stderr=""),
            ]
            with (
                mock.patch("ci_tooling.build_modules.sign_notarize.subprocess.run", side_effect=invalid_results) as run_mock,
                mock.patch("ci_tooling.build_modules.sign_notarize.time.sleep") as sleep_mock,
            ):
                with self.assertRaises(RuntimeError) as ctx:
                    sn._notarize_and_staple(["--keychain-profile", "AppSign"])

            self.assertIn('"status": "Invalid"', str(ctx.exception))
            self.assertEqual(run_mock.call_count, 2)
            self.assertEqual(sleep_mock.call_count, 0)

    def test_notify_patchcraft_site_skips_test_release_tags(self):
        wf = (REPO_ROOT / ".github/workflows/notify-patchcraft-site.yml").read_text(encoding="utf-8")
        self.assertIn("!contains(github.event.release.tag_name, '-test')", wf)
        self.assertIn('contains("-test")', wf)

    def test_gui_install_oc_windows_esp_warning_cancel_and_confirm(self):
        wx_stub = _AutoWxModule("wx")
        wx_adv = _AutoWxModule("wx.adv")
        wx_html2 = _AutoWxModule("wx.html2")
        wx_stub.adv = wx_adv
        wx_stub.html2 = wx_html2
        wx_stub.YES_NO = 0x10
        wx_stub.NO_DEFAULT = 0x20
        wx_stub.ICON_WARNING = 0x40
        wx_stub.ID_YES = 5103
        wx_stub.ID_NO = 5104
        wx_stub.OK = 0x04

        dialogs = []

        class _FakeMessageDialog:
            next_result = wx_stub.ID_NO

            def __init__(self, parent, message, caption, style):
                self.message = message
                self.caption = caption
                self.style = style
                self.labels = None
                self.destroyed = False
                dialogs.append(self)

            def SetYesNoLabels(self, yes_label, no_label):
                self.labels = (yes_label, no_label)

            def ShowModal(self):
                return self.next_result

            def Destroy(self):
                self.destroyed = True

        wx_stub.MessageDialog = _FakeMessageDialog

        fake_modules = {
            "wx": wx_stub,
            "wx.adv": wx_adv,
            "wx.html2": wx_html2,
            "applescript": types.ModuleType("applescript"),
            "markdown2": types.ModuleType("markdown2"),
        }

        with mock.patch.dict(sys.modules, fake_modules):
            for mod_name in (
                "opencore_legacy_patcher.wx_gui",
                "opencore_legacy_patcher.wx_gui.gui_install_oc",
                "opencore_legacy_patcher.wx_gui.gui_support",
            ):
                sys.modules.pop(mod_name, None)

            from opencore_legacy_patcher import constants
            from opencore_legacy_patcher.wx_gui import gui_install_oc, gui_support

            with tempfile.TemporaryDirectory() as tmp:
                efi_mount = Path(tmp) / "EFI_WIN"
                (efi_mount / "EFI/Microsoft/Boot").mkdir(parents=True)
                (efi_mount / "EFI/Microsoft/Boot/bootmgfw.efi").write_bytes(b"MZ")

                gconst = constants.Constants()
                gconst.boot_efi = True
                gconst.custom_model = None
                gconst.update_stage = gui_support.AutoUpdateStages.INACTIVE

                panel = gui_install_oc.InstallOCPanel.__new__(gui_install_oc.InstallOCPanel)
                panel.constants = gconst
                panel.app = mock.Mock()
                panel.active_step = None
                panel.result = False
                panel._set_step = mock.Mock()

                mount_info = {
                    "partition": "disk0s1",
                    "mount_path": efi_mount,
                    "sd_type": "APPLE SSD",
                    "ssd_type": True,
                    "disk_type": "SATA",
                }

                # Cancel path: prompts, unmounts, does not install, does not prompt reboot
                installer_cancel = mock.Mock()
                installer_cancel.mount_efi.return_value = mount_info
                installer_cancel.has_windows_bootloader.return_value = True
                _FakeMessageDialog.next_result = wx_stub.ID_NO
                dialogs.clear()

                with (
                    mock.patch("opencore_legacy_patcher.wx_gui.gui_install_oc.gui_support.LogOutputPanel", return_value=mock.Mock(text_box=mock.Mock())),
                    mock.patch("opencore_legacy_patcher.wx_gui.gui_install_oc.install.disk_installation", return_value=installer_cancel),
                    mock.patch("opencore_legacy_patcher.wx_gui.gui_install_oc.gui_support.wait_for_thread", side_effect=lambda t: t.join()),
                    mock.patch("opencore_legacy_patcher.wx_gui.gui_install_oc.gui_support.capture_logs", side_effect=lambda tb: contextlib.nullcontext()),
                    mock.patch("opencore_legacy_patcher.wx_gui.gui_install_oc.gui_support.RestartHost") as restart_mock,
                ):
                    panel._run_install("disk0s1")

                self.assertFalse(panel.result)
                self.assertEqual(len(dialogs), 1)
                self.assertIn("disk0s1", dialogs[0].message)
                self.assertIn("EFI/BOOT/BOOTx64.efi", dialogs[0].message)
                self.assertEqual(dialogs[0].labels, ("Install Anyway", "Cancel"))
                self.assertTrue(dialogs[0].destroyed)
                installer_cancel.log_windows_bootloader_warning.assert_called_once_with("disk0s1")
                installer_cancel.unmount_efi.assert_called_once_with(efi_mount)
                installer_cancel.install_to_mounted_efi.assert_not_called()
                restart_mock.assert_not_called()

                # Confirm path: prompts, proceeds to install_to_mounted_efi, does not double-unmount
                installer_ok = mock.Mock()
                installer_ok.mount_efi.return_value = mount_info
                installer_ok.has_windows_bootloader.return_value = True
                installer_ok.install_to_mounted_efi.return_value = True
                _FakeMessageDialog.next_result = wx_stub.ID_YES
                dialogs.clear()

                with (
                    mock.patch("opencore_legacy_patcher.wx_gui.gui_install_oc.gui_support.LogOutputPanel", return_value=mock.Mock(text_box=mock.Mock())),
                    mock.patch("opencore_legacy_patcher.wx_gui.gui_install_oc.install.disk_installation", return_value=installer_ok),
                    mock.patch("opencore_legacy_patcher.wx_gui.gui_install_oc.gui_support.wait_for_thread", side_effect=lambda t: t.join()),
                    mock.patch("opencore_legacy_patcher.wx_gui.gui_install_oc.gui_support.capture_logs", side_effect=lambda tb: contextlib.nullcontext()),
                    mock.patch("opencore_legacy_patcher.wx_gui.gui_install_oc.gui_support.RestartHost") as restart_mock,
                ):
                    panel._run_install("disk0s1")

                self.assertTrue(panel.result)
                self.assertEqual(len(dialogs), 1)
                installer_ok.install_to_mounted_efi.assert_called_once_with(mount_info)
                installer_ok.unmount_efi.assert_not_called()
                restart_mock.assert_called_once()

    def test_gui_tahoe_fusion_drive_warnings_in_download_and_flash(self):
        wx_stub = _AutoWxModule("wx")
        wx_adv = _AutoWxModule("wx.adv")
        wx_html2 = _AutoWxModule("wx.html2")
        wx_stub.adv = wx_adv
        wx_stub.html2 = wx_html2
        wx_stub.YES_NO = 0x10
        wx_stub.CANCEL = 0x20
        wx_stub.ICON_WARNING = 0x40
        wx_stub.ID_YES = 5103
        wx_stub.ID_NO = 5104
        wx_stub.ID_CANCEL = 5101
        wx_stub.OK = 0x04

        dialogs = []

        class _FakeMessageDialog:
            next_result = wx_stub.ID_CANCEL

            def __init__(self, parent, message, caption, style):
                self.message = message
                self.caption = caption
                self.style = style
                self.labels = None
                self.destroyed = False
                dialogs.append(self)

            def SetYesNoCancelLabels(self, yes_label, no_label, cancel_label):
                self.labels = (yes_label, no_label, cancel_label)

            def ShowModal(self):
                return self.next_result

            def Destroy(self):
                self.destroyed = True

        wx_stub.MessageDialog = _FakeMessageDialog

        fake_modules = {
            "wx": wx_stub,
            "wx.adv": wx_adv,
            "wx.html2": wx_html2,
            "applescript": types.ModuleType("applescript"),
            "markdown2": types.ModuleType("markdown2"),
        }

        with mock.patch.dict(sys.modules, fake_modules):
            for mod_name in (
                "opencore_legacy_patcher.wx_gui",
                "opencore_legacy_patcher.wx_gui.gui_macos_installer_download",
                "opencore_legacy_patcher.wx_gui.gui_macos_installer_flash",
                "opencore_legacy_patcher.wx_gui.gui_support",
            ):
                sys.modules.pop(mod_name, None)

            from opencore_legacy_patcher import constants
            from opencore_legacy_patcher.wx_gui import gui_macos_installer_download, gui_macos_installer_flash

            gconst = constants.Constants()
            gconst.computer = types.SimpleNamespace(real_model="iMac19,1")
            gconst.custom_model = None

            # 1) Catalog download panel: Tahoe + Fusion -> warns, Cancel aborts, View Issue opens #1167
            dl_panel = gui_macos_installer_download.macOSInstallerCatalogPanel.__new__(
                gui_macos_installer_download.macOSInstallerCatalogPanel
            )
            dl_panel.constants = gconst
            dl_panel.app = mock.Mock()
            dl_panel.list = mock.Mock()
            dl_panel.list.GetFirstSelected.return_value = 0

            tahoe_entry = {
                "Version": "26.7.3",
                "Build": "25G342",
                "InstallAssistant": {"XNUMajor": 25, "Size": 16_000_000_000, "URL": "https://example.invalid/InstallAssistant.pkg"},
            }
            sequoia_entry = {
                "Version": "15.5",
                "Build": "24F74",
                "InstallAssistant": {"XNUMajor": 24, "Size": 15_000_000_000, "URL": "https://example.invalid/InstallAssistant.pkg"},
            }

            _FakeMessageDialog.next_result = wx_stub.ID_CANCEL
            dialogs.clear()
            with (
                mock.patch("opencore_legacy_patcher.wx_gui.gui_macos_installer_download.utilities.detect_fusion_drive", return_value=True),
                mock.patch("opencore_legacy_patcher.wx_gui.gui_macos_installer_download.utilities.get_free_space") as space_mock,
            ):
                dl_panel._on_download_installer([tahoe_entry])
            self.assertEqual(len(dialogs), 1)
            self.assertIn("Fusion Drive", dialogs[0].message)
            self.assertTrue(dialogs[0].destroyed)
            space_mock.assert_not_called()

            # View GitHub Issue opens #1167 and aborts download
            _FakeMessageDialog.next_result = wx_stub.ID_YES
            dialogs.clear()
            with (
                mock.patch("opencore_legacy_patcher.wx_gui.gui_macos_installer_download.utilities.detect_fusion_drive", return_value=True),
                mock.patch("opencore_legacy_patcher.wx_gui.gui_macos_installer_download.webbrowser.open") as web_mock,
                mock.patch("opencore_legacy_patcher.wx_gui.gui_macos_installer_download.utilities.get_free_space") as space_mock,
            ):
                dl_panel._on_download_installer([tahoe_entry])
            web_mock.assert_called_once_with("https://github.com/dortania/OpenCore-Legacy-Patcher/issues/1167")
            space_mock.assert_not_called()

            # Sequoia on Fusion Drive does NOT trigger Tahoe Fusion warning
            dialogs.clear()
            with (
                mock.patch("opencore_legacy_patcher.wx_gui.gui_macos_installer_download.utilities.detect_fusion_drive", return_value=True),
                mock.patch("opencore_legacy_patcher.wx_gui.gui_macos_installer_download.utilities.get_free_space", return_value=0),
            ):
                dl_panel._on_download_installer([sequoia_entry])
            # Only the Insufficient Space dialog is shown, not the Fusion warning
            self.assertEqual(len(dialogs), 1)
            self.assertEqual(dialogs[0].caption, "Insufficient Space")

            # Custom model (external target) skips host Fusion warning
            gconst.custom_model = "MacPro6,1"
            dialogs.clear()
            with (
                mock.patch("opencore_legacy_patcher.wx_gui.gui_macos_installer_download.utilities.detect_fusion_drive", return_value=True),
                mock.patch("opencore_legacy_patcher.wx_gui.gui_macos_installer_download.utilities.get_free_space", return_value=0),
            ):
                dl_panel._on_download_installer([tahoe_entry])
            self.assertEqual(len(dialogs), 1)
            self.assertEqual(dialogs[0].caption, "Insufficient Space")

            # 2) Flash panel: local Tahoe installer + Fusion -> warns, Cancel aborts, Continue proceeds, rescan skips warning
            gconst.custom_model = None
            flash_panel = gui_macos_installer_flash.macOSInstallerFlashPanel.__new__(
                gui_macos_installer_flash.macOSInstallerFlashPanel
            )
            flash_panel.constants = gconst
            flash_panel.app = mock.Mock()
            flash_panel._set_step = mock.Mock()
            flash_panel._show_disk_list = mock.Mock()
            flash_panel._show_installer_list = mock.Mock()

            local_tahoe = {
                "Short Name": "Tahoe",
                "Version": "26.7.3",
                "Build": "25G342",
                "Path": "/Applications/Install macOS Tahoe.app",
                "OS": 25,
            }

            _FakeMessageDialog.next_result = wx_stub.ID_CANCEL
            dialogs.clear()
            with mock.patch("opencore_legacy_patcher.wx_gui.gui_macos_installer_flash.utilities.detect_fusion_drive", return_value=True):
                flash_panel.on_select(local_tahoe)
            self.assertEqual(len(dialogs), 1)
            self.assertIn("Fusion Drive", dialogs[0].message)
            flash_panel._set_step.assert_not_called()

            _FakeMessageDialog.next_result = wx_stub.ID_NO
            dialogs.clear()
            with (
                mock.patch("opencore_legacy_patcher.wx_gui.gui_macos_installer_flash.utilities.detect_fusion_drive", return_value=True),
                mock.patch("opencore_legacy_patcher.wx_gui.gui_macos_installer_flash.gui_support.IndeterminateProgressPanel", return_value=mock.Mock()),
                mock.patch("opencore_legacy_patcher.wx_gui.gui_macos_installer_flash.gui_support.wait_for_thread", side_effect=lambda t: t.join()),
                mock.patch("opencore_legacy_patcher.wx_gui.gui_macos_installer_flash.macos_installer_handler.InstallerCreation.list_disk_to_format", return_value={}),
            ):
                flash_panel.on_select(local_tahoe)
                # Rescan skips warning
                flash_panel.on_select(local_tahoe, skip_fusion_warning=True)
            self.assertEqual(len(dialogs), 1)
            self.assertEqual(flash_panel._show_disk_list.call_count, 2)

    def test_release_workflows_deduplicate_prereleases_and_serialize_runs(self):
        for workflow_name, group_prefix in (
            ("build-app-wxpython.yml", "build-app-wxpython"),
            ("validate-external.yml", "validate-external"),
        ):
            text = (REPO_ROOT / ".github/workflows" / workflow_name).read_text(encoding="utf-8")
            self.assertIn("types: [published]", text)
            self.assertNotIn("prereleased", text)
            self.assertIn(f"group: {group_prefix}-${{{{ github.ref }}}}", text)
            self.assertIn("cancel-in-progress: ${{ github.event_name == 'pull_request' }}", text)

        release_yml = (REPO_ROOT / ".github/workflows/build-app-wxpython.yml").read_text(encoding="utf-8")
        self.assertIn(
            "if: github.event_name == 'release' && github.event.action == 'published'",
            release_yml,
        )
        self.assertIn(
            "skipping GitHub Release asset upload so unsigned artifacts are never published",
            release_yml,
        )
        self.assertNotIn("EXISTING_ASSETS", release_yml)

    def test_dmg_compat_rewraps_aes_keyblob_to_3des_and_is_idempotent(self):
        import hashlib
        import struct
        from ci_tooling.build_modules import disk_images
        from opencore_legacy_patcher.support import dmg_compat

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            # Non-encrcdsa file is ignored without error
            plain = root / "plain.dmg"
            plain.write_bytes(b"not-encrypted")
            self.assertFalse(dmg_compat.ensure_legacy_dmg_keyblob(plain))

            # Build a realistic 2-keyslot encrcdsa v2 header (password slot + secondary slot)
            salt = bytes(range(20))
            iv_8 = b"\x11\x22\x33\x44\x55\x66\x77\x88"
            iv_32 = iv_8 + b"\x00" * 24
            kdf_iter = 1000
            key_blob_plain = bytes(range(41))
            derived = hashlib.pbkdf2_hmac("sha1", b"password", salt, kdf_iter, dklen=24)

            if sys.platform == "darwin":
                aes_wrapped = dmg_compat._cccrypt(
                    dmg_compat._CC_ENCRYPT, dmg_compat._CC_ALG_AES, derived, iv_32[:16], key_blob_plain
                )
                crypto_cm = contextlib.nullcontext()
            else:
                aes_wrapped = b"A" * 48
                fake_des_wrapped = b"D" * 48

                def _fake_cccrypt(op, alg, key, iv, data):
                    self.assertEqual(key, derived)
                    if op == dmg_compat._CC_DECRYPT:
                        self.assertEqual(alg, dmg_compat._CC_ALG_AES)
                        self.assertEqual(iv, iv_32[:16])
                        self.assertEqual(data, aes_wrapped)
                        return key_blob_plain
                    self.assertEqual(op, dmg_compat._CC_ENCRYPT)
                    self.assertEqual(alg, dmg_compat._CC_ALG_3DES)
                    self.assertEqual(iv, iv_8)
                    self.assertEqual(data, key_blob_plain)
                    return fake_des_wrapped

                crypto_cm = mock.patch.object(dmg_compat, "_cccrypt", side_effect=_fake_cccrypt)

            buf = bytearray(0x400)
            buf[0:8] = b"encrcdsa"
            struct.pack_into(">I", buf, 8, 2)
            struct.pack_into(">I", buf, 72, 2)
            struct.pack_into(">IQQ", buf, 76, 1, 0x74, 0x268)
            struct.pack_into(">IQQ", buf, 96, 3, 0x2DC, 0x80)
            buf[0x2DC:0x35C] = b"\xAB" * 0x80

            pw_off = 0x74
            struct.pack_into(">4I", buf, pw_off, 103, 0, kdf_iter, len(salt))
            buf[pw_off + 0x10:pw_off + 0x10 + len(salt)] = salt
            struct.pack_into(">I", buf, pw_off + 0x30, 8)
            buf[pw_off + 0x34:pw_off + 0x54] = iv_32
            struct.pack_into(">5I", buf, pw_off + 0x54, 192, 0x80000001, 7, 6, len(aes_wrapped))
            buf[pw_off + 0x68:pw_off + 0x68 + len(aes_wrapped)] = aes_wrapped

            fake_dmg = root / "test.dmg"
            fake_dmg.write_bytes(buf)

            with crypto_cm:
                self.assertTrue(dmg_compat.ensure_legacy_dmg_keyblob(fake_dmg))
                after = fake_dmg.read_bytes()
                # Secondary keyslot untouched
                self.assertEqual(after[0x2DC:0x35C], b"\xAB" * 0x80)
                key_bits, blob_algo, blob_pad, blob_mode, blob_sz = struct.unpack_from(">5I", after, pw_off + 0x54)
                self.assertEqual((key_bits, blob_algo, blob_pad, blob_mode), (192, 0x00000011, 7, 6))
                des_wrapped = after[pw_off + 0x68:pw_off + 0x68 + blob_sz]
                if sys.platform == "darwin":
                    recovered = dmg_compat._cccrypt(
                        dmg_compat._CC_DECRYPT, dmg_compat._CC_ALG_3DES, derived, iv_8, des_wrapped
                    )
                    self.assertEqual(recovered, key_blob_plain)
                else:
                    self.assertEqual(des_wrapped, fake_des_wrapped)

                # Second pass is idempotent
                self.assertFalse(dmg_compat.ensure_legacy_dmg_keyblob(fake_dmg))
                self.assertEqual(fake_dmg.read_bytes(), after)

                # Cached DMGs in disk_images.py also get checked for legacy keyblob compatibility
                prev_cwd = Path.cwd()
                try:
                    os.chdir(root)
                    (root / "payloads").mkdir()
                    cached_payloads = root / "payloads.dmg"
                    cached_payloads.write_bytes(buf)
                    cached_ub = root / "Universal-Binaries.dmg"
                    cached_ub.write_bytes(buf)
                    os.utime(root / "payloads", (1000, 1000))
                    os.utime(cached_payloads, (2000, 2000))

                    gen = disk_images.GenerateDiskImages(reset_dmg_cache=False)
                    gen._generate_payloads_dmg()
                    gen._download_resources()

                    for dmg_file in (cached_payloads, cached_ub):
                        algo = struct.unpack_from(">I", dmg_file.read_bytes(), pw_off + 0x58)[0]
                        self.assertEqual(algo, 0x00000011)
                finally:
                    os.chdir(prev_cwd)

    def test_reroute_payloads_routes_downloads_outside_payloads_dmg_and_cleans_installer_pkg(self):
        from opencore_legacy_patcher import constants
        from opencore_legacy_patcher.support import reroute_payloads

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_dmg = root / "payloads.dmg"
            fake_dmg.write_bytes(b"dmg")

            c = constants.Constants()
            c.launcher_script = None
            c.launcher_binary = str(root / "OpenCore-Patcher")
            c.original_path = root

            with (
                mock.patch.object(reroute_payloads.RoutePayloadDiskImage, "_unmount_active_dmgs"),
                mock.patch("opencore_legacy_patcher.support.reroute_payloads.subprocess.run", return_value=types.SimpleNamespace(returncode=0, stdout=b"")),
                mock.patch("opencore_legacy_patcher.support.reroute_payloads.atexit.register"),
            ):
                router = reroute_payloads.RoutePayloadDiskImage(c)
                try:
                    self.assertTrue(c.download_path.is_dir())
                    self.assertEqual(c.download_path, c.current_path / "downloads")
                    self.assertNotEqual(c.download_path, c.payload_path)
                    self.assertEqual(c.installer_pkg_path.parent, c.download_path)
                    self.assertEqual(c.installer_pkg_zip_path.parent, c.download_path)
                    self.assertEqual(c.kdk_download_path.parent, c.download_path)
                    self.assertEqual(c.metallib_download_path.parent, c.download_path)
                finally:
                    router.temp_dir.cleanup()

        # Verify installer extraction reads from download_path and unlinks InstallAssistant.pkg on success
        wx_stub = _AutoWxModule("wx")
        wx_stub.OK = 0x04
        wx_stub.YES = 0x02
        wx_stub.YES_NO = 0x0A
        wx_stub.ICON_ERROR = 0x200
        wx_stub.ICON_QUESTION = 0x400
        wx_stub.MessageBox = mock.Mock(return_value=0)
        wx_adv = _AutoWxModule("wx.adv")
        wx_html2 = _AutoWxModule("wx.html2")

        with mock.patch.dict(sys.modules, {"wx": wx_stub, "wx.adv": wx_adv, "wx.html2": wx_html2}):
            sys.modules.pop("opencore_legacy_patcher.wx_gui.gui_macos_installer_download", None)
            sys.modules.pop("opencore_legacy_patcher.wx_gui.gui_support", None)
            from opencore_legacy_patcher.wx_gui import gui_macos_installer_download

            with tempfile.TemporaryDirectory() as tmp:
                dl_dir = Path(tmp) / "downloads"
                dl_dir.mkdir()
                pkg_file = dl_dir / "InstallAssistant.pkg"
                pkg_file.write_bytes(b"pkg")

                c = constants.Constants()
                c._download_path_override = dl_dir

                panel = gui_macos_installer_download.macOSInstallerCatalogPanel.__new__(
                    gui_macos_installer_download.macOSInstallerCatalogPanel
                )
                panel.constants = c
                panel.app = mock.Mock()
                panel._set_step = mock.Mock()

                seen_paths = []

                def _fake_install(_self, path, on_progress=None, on_phase=None):
                    seen_paths.append(Path(path))
                    return True

                with (
                    mock.patch.object(gui_macos_installer_download.gui_support, "IndeterminateProgressPanel", return_value=mock.Mock()),
                    mock.patch.object(gui_macos_installer_download.macos_installer_handler.InstallerCreation, "install_macOS_installer", _fake_install),
                ):
                    panel._validate_and_extract("abc", "abc")

                self.assertEqual(seen_paths, [pkg_file])
                self.assertFalse(pkg_file.exists())

    def test_gui_callafter_guards_deleted_widgets_and_dedupes_download_progress(self):
        from opencore_legacy_patcher import constants

        self.assertEqual(constants.Constants().thread_sleep_interval, 0.05)

        wx_stub = _AutoWxModule("wx")
        wx_stub.CallAfter = lambda fn, *args, **kwargs: fn(*args, **kwargs)
        wx_stub.Yield = mock.Mock()
        wx_adv = _AutoWxModule("wx.adv")
        wx_html2 = _AutoWxModule("wx.html2")

        with mock.patch.dict(sys.modules, {"wx": wx_stub, "wx.adv": wx_adv, "wx.html2": wx_html2}):
            sys.modules.pop("opencore_legacy_patcher.wx_gui.gui_support", None)
            sys.modules.pop("opencore_legacy_patcher.wx_gui.gui_download", None)
            from opencore_legacy_patcher.wx_gui import gui_support, gui_download

            class _FakeWidget:
                def __init__(self, alive=True, deleting=False):
                    self.alive = alive
                    self.deleting = deleting
                    self.appended = []
                    self.values = []

                def __bool__(self):
                    return self.alive

                def IsBeingDeleted(self):
                    return self.deleting

                def AppendText(self, text):
                    if not self.alive:
                        raise RuntimeError("wrapped C/C++ object of type TextCtrl has been deleted")
                    self.appended.append(text)

                def SetValue(self, value):
                    if not self.alive:
                        raise RuntimeError("wrapped C/C++ object of type Gauge has been deleted")
                    self.values.append(value)

            live_text = _FakeWidget(alive=True, deleting=False)
            deleting_text = _FakeWidget(alive=True, deleting=True)
            dead_text = _FakeWidget(alive=False, deleting=False)

            gui_support.ThreadHandler(live_text)._append_safe(live_text, "hello\n")
            gui_support.ThreadHandler(deleting_text)._append_safe(deleting_text, "skip\n")
            gui_support.ThreadHandler(dead_text)._append_safe(dead_text, "skip\n")
            self.assertEqual(live_text.appended, ["hello\n"])
            self.assertEqual(deleting_text.appended, [])
            self.assertEqual(dead_text.appended, [])

            live_gauge = _FakeWidget(alive=True)
            dead_gauge = _FakeWidget(alive=False)
            cb_live = gui_support.GaugePulseCallback.__new__(gui_support.GaugePulseCallback)
            cb_live.pulse_thread_active = True
            cb_live.gauge = live_gauge
            cb_live._set_value_safe(42)
            self.assertEqual(live_gauge.values, [42])

            cb_dead = gui_support.GaugePulseCallback.__new__(gui_support.GaugePulseCallback)
            cb_dead.pulse_thread_active = True
            cb_dead.gauge = dead_gauge
            cb_dead._set_value_safe(42)
            self.assertEqual(dead_gauge.values, [])

            # DownloadPanel deduplicates repeated scaled percentage SetValue calls
            panel = gui_download.DownloadPanel.__new__(gui_download.DownloadPanel)
            panel.constants = constants.Constants()
            panel.constants.thread_sleep_interval = 0
            panel.app = mock.Mock()
            panel.item_name = "Test"
            panel.user_cancelled = False
            panel.progress_bar = mock.Mock()
            panel.amount_label = mock.Mock()

            polls = iter([True, True, True, False])
            pcts = iter([25.1, 25.12, 26.0])
            dl_obj = mock.Mock()
            dl_obj.is_active.side_effect = lambda: next(polls)
            dl_obj.get_percent.side_effect = lambda: next(pcts)
            dl_obj.get_time_remaining.return_value = 10
            dl_obj.downloaded_file_size = 250
            dl_obj.total_file_size = 1000
            dl_obj.get_speed.return_value = 100
            dl_obj.download_complete = True
            panel.download_obj = dl_obj

            self.assertTrue(panel.run())
            self.assertEqual(
                [call.args[0] for call in panel.progress_bar.SetValue.call_args_list],
                [251, 260],
            )


if __name__ == "__main__":
    unittest.main()
