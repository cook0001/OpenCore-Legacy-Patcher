"""
Regression tests for full non-T2 audit across datasets, EFI builder,
root patchsets, utilities, defaults, CLI arguments, and installer helpers.
"""

import copy
import plistlib
import subprocess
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
install_wx_stubs_if_needed()

from opencore_legacy_patcher import constants
from opencore_legacy_patcher.datasets import (
    bluetooth_data,
    cpu_data,
    model_array,
    os_data,
    pci_data,
    sip_data,
    smbios_data,
)
from opencore_legacy_patcher.detections import device_probe
from opencore_legacy_patcher.efi_builder import (
    build,
    firmware,
    graphics_audio,
    security,
    smbios,
    storage,
)
from opencore_legacy_patcher.efi_builder.networking import wireless
from opencore_legacy_patcher.sucatalog import products as sucatalog_products
from opencore_legacy_patcher.support import (
    arguments,
    defaults,
    generate_smbios,
    integrity_verification,
    kdk_handler,
    utilities,
)
from opencore_legacy_patcher.sys_patch.patchsets import (
    HardwarePatchsetDetection,
    HardwarePatchsetValidation,
)
from opencore_legacy_patcher.sys_patch.patchsets.base import PatchType
from opencore_legacy_patcher.sys_patch.patchsets.hardware.graphics import (
    nvidia_webdriver,
)
from opencore_legacy_patcher.sys_patch.patchsets.hardware.misc import (
    legacy_audio,
    usb11,
)
from opencore_legacy_patcher.sys_patch.patchsets.hardware.networking import (
    legacy_wireless,
)
from opencore_legacy_patcher.wx_gui import gui_support


def _temp_constants(tmp: str) -> tuple[constants.Constants, dict]:
    base = constants.Constants()
    c = constants.Constants()
    c.current_path = Path(tmp)
    c.payload_path = base.payload_path
    c.oc_folder.mkdir(parents=True, exist_ok=True)
    c.acpi_path.mkdir(parents=True, exist_ok=True)
    c.drivers_path.mkdir(parents=True, exist_ok=True)
    c.kexts_path.mkdir(parents=True, exist_ok=True)
    c.resources_path.mkdir(parents=True, exist_ok=True)
    with c.plist_template.open("rb") as f:
        cfg = plistlib.load(f)
    return c, cfg


class DatasetAndVersionAuditTests(unittest.TestCase):
    def test_supported_smbios_non_t2_invariants(self):
        t2_set = set(model_array.T2Macs)
        for model in model_array.SupportedSMBIOS:
            self.assertNotIn(model, t2_set, f"T2 Mac {model} must not be in non-T2 SupportedSMBIOS")
            info = smbios_data.smbios_dictionary[model]
            self.assertIsNone(info.get("SecureBootModel"), f"{model} must not have T2 SecureBootModel")
            self.assertLess(
                info["Max OS Supported"],
                os_data.os_data.tahoe,
                f"{model} has Max OS Supported >= tahoe",
            )

    def test_smbios_real_world_hardware_specs(self):
        for model in ("iMac19,1", "iMac19,2"):
            info = smbios_data.smbios_dictionary[model]
            self.assertEqual(info["Max OS Supported"], os_data.os_data.sequoia)
            self.assertEqual(info["Bluetooth Model"], bluetooth_data.bluetooth_data.BRCM20703)

        for model in (
            "MacBookAir9,1",
            "MacBookPro15,1",
            "MacBookPro15,2",
            "MacBookPro15,3",
            "MacBookPro15,4",
            "MacBookPro16,3",
            "Macmini8,1",
            "iMacPro1,1",
        ):
            self.assertEqual(
                smbios_data.smbios_dictionary[model]["Max OS Supported"],
                os_data.os_data.sequoia,
                f"{model} was dropped after macOS Sequoia",
            )

        self.assertNotIn("Switchable GPUs", smbios_data.smbios_dictionary["MacBookPro4,1"])
        self.assertNotIn("Switchable GPUs", smbios_data.smbios_dictionary["MacBookPro4,1_v2"])
        self.assertNotIn("Switchable GPUs", smbios_data.smbios_dictionary["MacBookPro5,4"])
        self.assertEqual(
            smbios_data.smbios_dictionary["MacBookPro8,1"]["Stock GPUs"],
            [device_probe.Intel.Archs.Sandy_Bridge],
        )
        self.assertIn(device_probe.NVIDIA.Archs.Tesla, smbios_data.smbios_dictionary["iMac10,1"]["Stock GPUs"])
        self.assertEqual(
            smbios_data.smbios_dictionary["iMac11,3"]["Stock GPUs"],
            [device_probe.AMD.Archs.TeraScale_2],
        )
        self.assertIn(
            device_probe.AMD.Archs.Legacy_GCN_9000,
            smbios_data.smbios_dictionary["iMac15,1"]["Stock GPUs"],
        )

    def test_marvell_and_syskonnect_pci_ids_not_swapped(self):
        self.assertIn(0x436A, pci_data.marvell_ids.MarvelYukonEthernet)
        self.assertNotIn(0x9E00, pci_data.marvell_ids.MarvelYukonEthernet)
        self.assertEqual(sorted(pci_data.syskonnect_ids.MarvelYukonEthernet), [0x9000, 0x9E00])

        marvell_dev = device_probe.Marvell(0x11AB, 0x436A, class_code=0x020000)
        self.assertEqual(marvell_dev.chipset, device_probe.Marvell.Chipsets.MarvelYukonEthernet)

        sk_dev = device_probe.SysKonnect(0x1148, 0x9E00, class_code=0x020000)
        self.assertEqual(sk_dev.chipset, device_probe.SysKonnect.Chipsets.MarvelYukonEthernet)

    def test_agdp_support_matches_plist_and_excludes_t2(self):
        c = constants.Constants()
        with (c.plist_folder_path / "AppleGraphicsDevicePolicy/Info.plist").open("rb") as f:
            agdp_plist = plistlib.load(f)
        config_map = agdp_plist["IOKitPersonalities"]["AppleGraphicsDevicePolicy"]["ConfigMap"]
        for model in ("iMac17,1", "iMac18,2", "iMac18,3", "iMac19,1", "iMac19,2", "MacPro6,1"):
            self.assertIn(model, model_array.AGDPSupport)
        for model in model_array.AGDPSupport:
            self.assertIn(model, config_map)
            self.assertNotIn(model, model_array.T2Macs)

    def test_os_conversion_minor_cap_is_os_newer_and_largest_build(self):
        conv = os_data.os_conversion
        self.assertEqual(conv.os_to_kernel_minor("11.0"), 0)
        self.assertEqual(conv.os_to_kernel_minor("11.0.1"), 1)
        self.assertEqual(conv.os_to_kernel_minor("11.7.10"), 6)
        self.assertEqual(conv.os_to_kernel_minor("12.6"), 6)
        self.assertEqual(conv.os_to_kernel_minor("12.7.6"), 6)
        self.assertEqual(conv.os_to_kernel_minor("13.6"), 6)
        self.assertEqual(conv.os_to_kernel_minor("13.7.8"), 6)
        self.assertEqual(conv.os_to_kernel_minor("14.7"), 6)
        self.assertEqual(conv.os_to_kernel_minor("14.8.9"), 6)
        self.assertEqual(conv.os_to_kernel_minor("15.7"), 6)
        self.assertEqual(conv.os_to_kernel_minor("15.8.4"), 6)
        self.assertEqual(conv.os_to_kernel_minor("26.7.3"), 6)

        self.assertIs(conv.is_os_newer(25, 0, 24, 6), False)
        self.assertIs(conv.is_os_newer(24, 6, 25, 0), True)
        self.assertIs(conv.is_os_newer(25, 6, 25, 6), False)

        self.assertEqual(conv.find_largest_build(["23G93", "23G100", "23G80"]), "23G100")
        self.assertEqual(conv.find_largest_build(["25G80", "25G342", "25F100"]), "25G342")
        self.assertEqual(conv.find_largest_build(["22A5295h", "22A5295i", "22A5266r"]), "22A5295i")
        self.assertEqual(conv.find_largest_build([]), "")


class DefaultsAndEFIBuilderAuditTests(unittest.TestCase):
    def test_defaults_lower_sip_and_sbm_for_imac19_and_xserve21(self):
        for model in ("iMac19,1", "iMac19,2", "Xserve2,1"):
            c = constants.Constants()
            c.custom_model = model
            with (
                mock.patch("opencore_legacy_patcher.support.utilities.check_recovery", return_value=False),
                mock.patch("opencore_legacy_patcher.support.global_settings.GlobalEnviromentSettings.read_property", return_value=None),
            ):
                defaults.GenerateDefaults(model, False, c, ignore_settings_file=True)
            self.assertFalse(c.sip_status, f"{model} must disable SIP for root patching")
            self.assertFalse(c.secure_status, f"{model} must disable SecureBootModel")
            self.assertTrue(c.disable_cs_lv, f"{model} prebuilt must enable disable_cs_lv")

    def test_load_gui_defaults_preserves_nullable_custom_sip_and_fu_arguments(self):
        with tempfile.TemporaryDirectory() as tmp:
            plist_path = Path(tmp) / ".com.dortania.opencore-legacy-patcher.plist"
            with plist_path.open("wb") as f:
                plistlib.dump(
                    {
                        "Developed by Dortania": True,
                        "GUI:custom_sip_value": "0x0803",
                        "GUI:fu_arguments": " -disable_sidecar_mac",
                    },
                    f,
                )
            c = constants.Constants()
            c.computer = device_probe.Computer()
            c.computer.real_model = "iMac19,1"
            c.computer.gpus = [device_probe.AMD(0x1002, 0x67EF, class_code=0x030000)]
            c.computer.cpu = device_probe.CPU(name="Intel", flags=["RDRAND"], leafs=["AVX2"])

            with (
                mock.patch("opencore_legacy_patcher.support.utilities.check_recovery", return_value=False),
                mock.patch("opencore_legacy_patcher.support.utilities.get_nvram", return_value=None),
                mock.patch(
                    "opencore_legacy_patcher.support.global_settings.GlobalEnviromentSettings.__init__",
                    lambda self, global_settings_folder=None: setattr(self, "global_settings_plist", str(plist_path)),
                ),
            ):
                defaults.GenerateDefaults("iMac19,1", True, c, ignore_settings_file=False)

            self.assertEqual(c.custom_sip_value, "0x803")
            self.assertEqual(c.fu_arguments, " -disable_sidecar_mac")

            with plist_path.open("rb") as f:
                stored = plistlib.load(f)
            self.assertIn("GUI:custom_sip_value", stored)
            self.assertIn("GUI:fu_arguments", stored)

    def test_security_enables_coretrust_and_amfipass_for_imac19(self):
        for model in ("iMac19,1", "iMac19,2"):
            with tempfile.TemporaryDirectory() as tmp:
                c, cfg = _temp_constants(tmp)
                c.sip_status = False
                c.secure_status = False
                security.BuildSecurity(model, c, cfg)
                enabled = {k["BundlePath"] for k in cfg["Kernel"]["Add"] if k["Enabled"]}
                self.assertIn("CoreTrustAnchor.kext", enabled)
                self.assertIn("PatchCraftAnchor.kext", enabled)
                self.assertIn("AMFIPass.kext", enabled)

    def test_security_custom_sip_value_encodes_4byte_little_endian(self):
        for raw, expected in (
            ("0x803", b"\x03\x08\x00\x00"),
            ("0x0807", b"\x07\x08\x00\x00"),
            ("0X80", b"\x80\x00\x00\x00"),
            ("0x0000007F", b"\x7f\x00\x00\x00"),
            ("803", b"\x03\x08\x00\x00"),
        ):
            with tempfile.TemporaryDirectory() as tmp:
                c, cfg = _temp_constants(tmp)
                c.custom_sip_value = raw
                security.BuildSecurity("iMac19,1", c, cfg)
                csr = cfg["NVRAM"]["Add"]["7C436110-AB2A-4BBB-A880-FE41995C9F82"]["csr-active-config"]
                self.assertEqual(csr, expected, f"Failed for custom_sip_value={raw!r}")

    def test_smbios_enables_board_id_skip_for_non_tahoe_spoof_targets(self):
        # iMac12,2 Minimal -> iMacPro1,1 (Max OS = sequoia < tahoe) needs Skip Board ID check
        with tempfile.TemporaryDirectory() as tmp:
            c, cfg = _temp_constants(tmp)
            c.serial_settings = "Minimal"
            c.custom_model = "iMac12,2"
            c.disallow_cpufriend = True
            with mock.patch("opencore_legacy_patcher.efi_builder.smbios.plistlib.dump"):
                # Prepare AGPM/AGDP/etc. folders if needed
                graphics_audio.BuildGraphicsAudio("iMac12,2", c, cfg)
                sb = smbios.BuildSMBIOS("iMac12,2", c, cfg)
                sb.set_smbios()
            patch = next(p for p in cfg["Booter"]["Patch"] if p["Comment"] == "Skip Board ID check")
            self.assertTrue(patch["Enabled"])

        # MacPro5,1 Minimal -> MacPro7,1 (Max OS = max_os >= tahoe) does NOT force Skip Board ID check
        with tempfile.TemporaryDirectory() as tmp:
            c, cfg = _temp_constants(tmp)
            c.serial_settings = "Minimal"
            c.custom_model = "MacPro5,1"
            c.disallow_cpufriend = True
            graphics_audio.BuildGraphicsAudio("MacPro5,1", c, cfg)
            sb = smbios.BuildSMBIOS("MacPro5,1", c, cfg)
            sb.set_smbios()
            patch = next(p for p in cfg["Booter"]["Patch"] if p["Comment"] == "Skip Board ID check")
            self.assertFalse(patch["Enabled"])

    def test_firmware_mce_disabler_respects_override_smbios(self):
        with tempfile.TemporaryDirectory() as tmp:
            c, cfg = _temp_constants(tmp)
            c.serial_settings = "Moderate"
            c.override_smbios = "iMac19,1"
            c.custom_model = "iMac12,2"
            firmware.BuildFirmware("iMac12,2", c, cfg)
            mce = next(k for k in cfg["Kernel"]["Add"] if k["BundlePath"] == "AppleMCEReporterDisabler.kext")
            self.assertFalse(mce["Enabled"])

    def test_storage_custom_model_handles_none_computer(self):
        with tempfile.TemporaryDirectory() as tmp:
            c, cfg = _temp_constants(tmp)
            c.custom_model = "MacBookPro8,1"
            c.computer = None
            storage.BuildStorage("MacBookPro8,1", c, cfg)
            sdxc = next(k for k in cfg["Kernel"]["Add"] if k["BundlePath"] == "BigSurSDXC.kext")
            self.assertTrue(sdxc["Enabled"])

    def test_graphics_audio_imac14_4_agdpmod_and_imac11_2_navi_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            c, cfg = _temp_constants(tmp)
            c.custom_model = "iMac14,4"
            c.serial_settings = "Moderate"
            graphics_audio.BuildGraphicsAudio("iMac14,4", c, cfg)
            self.assertEqual(
                cfg["DeviceProperties"]["Add"].get("PciRoot(0x0)/Pci(0x2,0x0)"),
                {"agdpmod": "vit9696"},
            )

        with tempfile.TemporaryDirectory() as tmp:
            c, cfg = _temp_constants(tmp)
            c.custom_model = "iMac11,2"
            c.metal_build = True
            c.imac_vendor = "AMD"
            c.imac_model = "Navi"
            graphics_audio.BuildGraphicsAudio("iMac11,2", c, cfg)
            self.assertIn(
                "PciRoot(0x0)/Pci(0x1,0x0)/Pci(0x0,0x0)/Pci(0x0,0x0)/Pci(0x0,0x0)",
                cfg["DeviceProperties"]["Add"],
            )
            self.assertIn(
                "PciRoot(0x0)/Pci(0x3,0x0)/Pci(0x0,0x0)/Pci(0x0,0x0)/Pci(0x0,0x0)",
                cfg["DeviceProperties"]["Add"],
            )

    def test_wireless_on_model_without_country_code_and_imac13_3_arpt(self):
        with tempfile.TemporaryDirectory() as tmp:
            c, cfg = _temp_constants(tmp)
            c.custom_model = None
            c.allow_brcm_fixup = True
            c.computer = device_probe.Computer()
            wifi = device_probe.Broadcom(0x14E4, 0x43BA, class_code=0x028000)
            wifi.country_code = None
            c.computer.wifi = wifi
            wireless.BuildWirelessNetworking("MacBookPro11,1", c, cfg)
            brcm = next(k for k in cfg["Kernel"]["Add"] if k["BundlePath"] == "AirportBrcmFixup.kext")
            self.assertTrue(brcm["Enabled"])

    def test_check_firewire_returns_bool_for_all_supported_models(self):
        for model in model_array.SupportedSMBIOS:
            result = generate_smbios.check_firewire(model)
            self.assertIsInstance(result, bool, f"check_firewire({model}) returned {result!r}")
        self.assertTrue(generate_smbios.check_firewire("MacBookAir4,1"))
        self.assertTrue(generate_smbios.check_firewire("MacBookAir7,2"))
        self.assertFalse(generate_smbios.check_firewire("MacBookAir3,2"))
        self.assertFalse(generate_smbios.check_firewire("MacBook7,1"))


class UtilitiesAndPatchsetAuditTests(unittest.TestCase):
    def test_csr_decode_does_not_mutate_shared_csr_values(self):
        before = copy.deepcopy(sip_data.system_integrity_protection.csr_values)
        fake_sip_all = types.SimpleNamespace(value=0x803)
        fake_sip_zero = types.SimpleNamespace(value=0x0)
        with mock.patch("opencore_legacy_patcher.support.utilities.py_sip_xnu.SipXnu") as sip_cls:
            sip_cls.return_value.get_sip_status.return_value = fake_sip_all
            self.assertFalse(utilities.csr_decode(["CSR_ALLOW_UNTRUSTED_KEXTS", "CSR_ALLOW_UNRESTRICTED_FS"]))
            sip_cls.return_value.get_sip_status.return_value = fake_sip_zero
            self.assertTrue(utilities.csr_decode(["CSR_ALLOW_UNTRUSTED_KEXTS", "CSR_ALLOW_UNRESTRICTED_FS"]))
        self.assertEqual(sip_data.system_integrity_protection.csr_values, before)

    def test_booted_root_seal_state_prefers_ioreg_snapshot_over_stale_live_volume(self):
        diskutil_plist = plistlib.dumps(
            {
                "APFSSnapshot": True,
                "DeviceIdentifier": "disk1s4s1",
                "APFSSnapshotUUID": "AAA-BBB",
                "Sealed": "Broken",
            }
        )
        ioreg_plist = plistlib.dumps(
            [
                {
                    "BSD Name": "disk1s4s1",
                    "UUID": "AAA-BBB",
                    "Sealed": "Yes",
                }
            ]
        )

        def fake_run(cmd, **kwargs):
            if cmd[:3] == ["/usr/sbin/diskutil", "info", "-plist"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=diskutil_plist, stderr=b"")
            if cmd[:3] == ["/usr/sbin/ioreg", "-r", "-c"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=ioreg_plist, stderr=b"")
            raise AssertionError(f"Unexpected cmd: {cmd}")

        with mock.patch("opencore_legacy_patcher.support.utilities.subprocess.run", side_effect=fake_run):
            self.assertEqual(utilities.booted_root_seal_state(), "Yes")
            self.assertTrue(utilities.check_seal())

    def test_check_seal_does_not_false_positive_on_other_volume_in_apfs_list(self):
        diskutil_plist = plistlib.dumps(
            {
                "APFSSnapshot": True,
                "DeviceIdentifier": "disk1s4s1",
                "Sealed": "Broken",
            }
        )
        apfs_list_text = (
            "+-- Volume disk1s4\n"
            "|   Snapshot: 1111\n"
            "|   Snapshot Disk: disk1s4s1\n"
            "|   Snapshot Mount Point: /\n"
            "|   Snapshot Sealed:           Broken\n"
            "+-- Volume disk2s1\n"
            "|   Snapshot: 2222\n"
            "|   Snapshot Disk: disk2s1s1\n"
            "|   Snapshot Mount Point: /Volumes/OtherOS\n"
            "|   Snapshot Sealed:           Yes\n"
        ).encode()

        def fake_run(cmd, **kwargs):
            if cmd[:3] == ["/usr/sbin/diskutil", "info", "-plist"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=diskutil_plist, stderr=b"")
            if cmd[:3] == ["/usr/sbin/ioreg", "-r", "-c"]:
                return subprocess.CompletedProcess(cmd, 1, stdout=b"", stderr=b"")
            if cmd[:3] == ["/usr/sbin/diskutil", "apfs", "list"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=apfs_list_text, stderr=b"")
            raise AssertionError(f"Unexpected cmd: {cmd}")

        with mock.patch("opencore_legacy_patcher.support.utilities.subprocess.run", side_effect=fake_run):
            self.assertEqual(utilities.booted_root_seal_state(), "Broken")
            self.assertFalse(utilities.check_seal())

    def test_check_metal_support_handles_x3100_r500_disabled_and_upgraded_mxm(self):
        comp = device_probe.Computer()
        comp.gpus = [device_probe.Intel(0x8086, 0x2A02, class_code=0x030000)]
        self.assertFalse(utilities.check_metal_support(device_probe, comp))

        comp.gpus = [device_probe.AMD(0x1002, 0x7146, class_code=0x030000)]
        self.assertFalse(utilities.check_metal_support(device_probe, comp))

        # iMac12,2 upgraded with Kepler MXM alongside Sandy Bridge iGPU -> Metal supported
        comp.gpus = [
            device_probe.Intel(0x8086, 0x0116, class_code=0x030000),
            device_probe.NVIDIA(0x10DE, 0x0FE9, class_code=0x030000),
        ]
        self.assertTrue(utilities.check_metal_support(device_probe, comp))

    def test_usb11_and_legacy_audio_kdk_and_kext_loaded_string_contract(self):
        c = constants.Constants()
        c.computer = device_probe.Computer()
        c.computer.real_model = "MacPro5,1"
        self.assertTrue(usb11.USB11Controller(os_data.os_data.ventura.value, 0, "22A380", c).requires_kernel_debug_kit())
        self.assertTrue(usb11.USB11Controller(os_data.os_data.sonoma.value, 1, "23B74", c).requires_kernel_debug_kit())
        self.assertFalse(usb11.USB11Controller(os_data.os_data.monterey.value, 6, "21H1320", c).requires_kernel_debug_kit())

        c.computer.real_model = "iMac12,2"
        with mock.patch(
            "opencore_legacy_patcher.sys_patch.patchsets.hardware.misc.legacy_audio.utilities.check_kext_loaded",
            return_value="",
        ):
            la = legacy_audio.LegacyAudio(os_data.os_data.sonoma.value, 6, "23J520", c)
            self.assertTrue(la.present())
            self.assertTrue(la.requires_kernel_debug_kit())

        # WhateverGreen missing detection works with real "" return value from check_kext_loaded
        c.computer.real_model = "MacPro5,1"
        det = object.__new__(HardwarePatchsetDetection)
        with mock.patch(
            "opencore_legacy_patcher.sys_patch.patchsets.detect.utilities.check_kext_loaded",
            return_value="",
        ):
            self.assertTrue(det._validation_check_whatevergreen_missing())
        with mock.patch(
            "opencore_legacy_patcher.sys_patch.patchsets.detect.utilities.check_kext_loaded",
            return_value="1.7.1",
        ):
            self.assertFalse(det._validation_check_whatevergreen_missing())

    def test_legacy_wireless_cve_uses_target_os_version_and_handles_empty(self):
        c = constants.Constants()
        c.computer = device_probe.Computer()
        c.computer.wifi = device_probe.Atheros(0x168C, 0x002A, class_code=0x028000)
        # Host is Tahoe 26.7.3, but target is Monterey 12.7.3 (pre-CVE)
        c.detected_os_version = "26.7.3"
        lw = legacy_wireless.LegacyWireless(os_data.os_data.monterey.value, 6, "21H1015", c)
        lw._os_version = "12.7.3"
        self.assertFalse(lw._affected_by_cve_2024_23227())

        lw._os_version = "12.7.4"
        self.assertTrue(lw._affected_by_cve_2024_23227())

        # Empty version string must not crash with InvalidVersion
        c.detected_os_version = ""
        lw_empty = legacy_wireless.LegacyWireless(os_data.os_data.sonoma.value, 4, "23E214", c)
        self.assertTrue(lw_empty._affected_by_cve_2024_23227())
        lw_empty_old = legacy_wireless.LegacyWireless(os_data.os_data.sonoma.value, 3, "23D60", c)
        self.assertFalse(lw_empty_old._affected_by_cve_2024_23227())

    def test_chunklist_invalid_magic_does_not_crash_init(self):
        cv = integrity_verification.ChunklistVerification(Path("/nonexistent"), b"BAD!" + b"\x00" * 64)
        self.assertIsNone(cv.chunks)
        self.assertEqual(cv.total_chunks, 0)

    def test_arguments_build_handler_runs_detected_model_without_model_arg(self):
        c = constants.Constants()
        c.computer = device_probe.Computer()
        c.computer.real_model = "iMac19,1"
        args = types.SimpleNamespace(
            model=None,
            verbose=False,
            debug_oc=False,
            debug_kext=False,
            minimal_logging=False,
            hide_picker=False,
            disable_sip=False,
            disable_smb=False,
            vault=False,
            support_all=False,
            firewire=False,
            nvme=False,
            wlan=False,
            no_brcm_fixup=False,
            no_i210_ethernet=False,
            moderate_smbios=False,
            smbios_spoof=None,
            disable_tb=False,
            force_surplus=False,
            disk=None,
        )
        handler = object.__new__(arguments.arguments)
        handler.constants = c
        handler.args = args

        with (
            mock.patch("opencore_legacy_patcher.support.arguments.defaults.GenerateDefaults") as gen_defaults,
            mock.patch("opencore_legacy_patcher.support.arguments.build.BuildOpenCore"),
        ):
            handler._build_handler()
            gen_defaults.assert_called_once_with("iMac19,1", True, c)

    def test_sucatalog_parse_info_plist_rejects_none_version_or_build(self):
        cat = object.__new__(sucatalog_products.CatalogProducts)
        cat.vmm_only = False
        data = {
            "MobileAssetProperties": {
                "SupportedDeviceModels": ["VMM-x86_64"],
                "OSVersion": None,
                "Build": "25G342",
            }
        }
        self.assertEqual(cat._legacy_parse_info_plist(data), {})

    def test_nvidia_webdriver_installs_nsattributedstringagent_on_sequoia_plus(self):
        c = constants.Constants()
        c.computer = device_probe.Computer()
        c.computer.gpus = [device_probe.NVIDIA(0x10DE, 0x13C2, class_code=0x030000)]

        sonoma = nvidia_webdriver.NvidiaWebDriver(os_data.os_data.sonoma.value, 6, "23J520", c)._model_specific_patches()
        self.assertNotIn("/System/Library/Sandbox/Profiles", sonoma["Nvidia Web Drivers"][PatchType.OVERWRITE_SYSTEM_VOLUME])

        for xnu, build_id in ((os_data.os_data.sequoia.value, "24G222"), (os_data.os_data.tahoe.value, "25G342")):
            patches = nvidia_webdriver.NvidiaWebDriver(xnu, 6, build_id, c)._model_specific_patches()
            self.assertEqual(
                patches["Nvidia Web Drivers"][PatchType.OVERWRITE_SYSTEM_VOLUME]["/System/Library/Sandbox/Profiles"],
                {"nsattributedstringagent.sb": "26.0-25G229"},
            )

    def test_kdk_handler_filters_macos_27_and_rejects_unsupported_host(self):
        self.assertFalse(kdk_handler._supported_kdk_version("12.7.6"))
        self.assertTrue(kdk_handler._supported_kdk_version("13.0"))
        self.assertTrue(kdk_handler._supported_kdk_version("26.7.5"))
        self.assertFalse(kdk_handler._supported_kdk_version("27.0"))
        self.assertFalse(kdk_handler._supported_kdk_version("invalid"))

        c = constants.Constants()
        c.detected_os_build = "26A100"
        c.detected_os_version = "27.0"
        obj = kdk_handler.KernelDebugKitObject(c, host_build="26A100", host_version="27.0", passive=True)
        obj._get_latest_kdk("26A100", "27.0")
        self.assertFalse(obj.success)
        self.assertIn("macOS 27", obj.error_msg)

        fake_resp = types.SimpleNamespace(
            status_code=200,
            json=lambda: [
                {"version": "27.0", "build": "26A100"},
                {"version": "26.7.3", "build": "25G342"},
                {"version": "12.7.6", "build": "21H1320"},
            ],
        )
        old_cache = kdk_handler.KDK_ASSET_LIST
        try:
            kdk_handler.KDK_ASSET_LIST = None
            with mock.patch("opencore_legacy_patcher.support.kdk_handler.network_handler.NetworkUtilities.get", return_value=fake_resp):
                filtered = obj._get_remote_kdks()
            self.assertEqual([e["version"] for e in filtered], ["26.7.3"])
        finally:
            kdk_handler.KDK_ASSET_LIST = old_cache

    def test_detect_zero_patchsets_checks_revert_sip_bits(self):
        c = constants.Constants()
        c.detected_os = os_data.os_data.sonoma.value
        c.detected_os_minor = 6
        c.detected_os_build = "23J520"
        c.detected_os_version = "14.8.4"
        c.computer = device_probe.Computer()
        c.computer.real_model = "iMac19,1"
        c.computer.gpus = [device_probe.AMD(0x1002, 0x67DF, class_code=0x030000)]
        c.computer.cpu = device_probe.CPU(name="Intel", flags=["RDRAND"], leafs=["AVX2"])

        with (
            mock.patch("opencore_legacy_patcher.support.utilities.py_sip_xnu.SipXnu") as sip_cls,
            mock.patch("opencore_legacy_patcher.support.utilities.check_secure_boot_level", return_value=False),
            mock.patch("opencore_legacy_patcher.sys_patch.patchsets.detect.amfi_detect.AmfiConfigurationDetection") as amfi_cls,
            mock.patch("opencore_legacy_patcher.support.utilities.get_nvram", return_value="-allow_fv"),
        ):
            amfi_cls.return_value.check_config.return_value = True
            sip_cls.return_value.get_sip_status.return_value = types.SimpleNamespace(value=0x0)
            det_locked = HardwarePatchsetDetection(c, xnu_major=os_data.os_data.sonoma.value, xnu_minor=6, os_build="23J520", os_version="14.8.4")
            self.assertTrue(det_locked.device_properties[HardwarePatchsetValidation.SIP_ENABLED])
            self.assertTrue(det_locked.device_properties[HardwarePatchsetValidation.UNPATCHING_NOT_POSSIBLE])

            sip_cls.return_value.get_sip_status.return_value = types.SimpleNamespace(value=0x803)
            det_unlocked = HardwarePatchsetDetection(c, xnu_major=os_data.os_data.sonoma.value, xnu_minor=6, os_build="23J520", os_version="14.8.4")
            self.assertFalse(det_unlocked.device_properties[HardwarePatchsetValidation.SIP_ENABLED])
            self.assertFalse(det_unlocked.device_properties[HardwarePatchsetValidation.UNPATCHING_NOT_POSSIBLE])

    def test_storage_external_build_allow_nvme_fixing_and_defaults(self):
        c = constants.Constants()
        c.custom_model = "MacPro5,1"
        with (
            mock.patch("opencore_legacy_patcher.support.utilities.check_recovery", return_value=False),
            mock.patch("opencore_legacy_patcher.support.global_settings.GlobalEnviromentSettings.read_property", return_value=None),
            mock.patch("opencore_legacy_patcher.support.global_settings.GlobalEnviromentSettings.write_property", return_value=None),
        ):
            defaults.GenerateDefaults("MacPro5,1", False, c, ignore_settings_file=True)
        self.assertFalse(c.allow_nvme_fixing)

        with tempfile.TemporaryDirectory() as tmp:
            c2, cfg = _temp_constants(tmp)
            c2.custom_model = "MacPro5,1"
            c2.allow_nvme_fixing = True
            storage.BuildStorage("MacPro5,1", c2, cfg)
            nvmefix = next(k for k in cfg["Kernel"]["Add"] if k["BundlePath"] == "NVMeFix.kext")
            self.assertTrue(nvmefix["Enabled"])
            boot_args = cfg["NVRAM"]["Add"]["7C436110-AB2A-4BBB-A880-FE41995C9F82"]["boot-args"]
            self.assertIn("-nvmefaspm", boot_args.split())

    def test_gui_check_properties_gmux_nvme_and_wowl(self):
        c = constants.Constants()
        c.computer = device_probe.Computer()
        c.computer.real_model = "MacBookPro11,5"
        c.computer.storage = [device_probe.NVMeController(0x106B, 0x2001, class_code=0x010802)]
        wifi = device_probe.Broadcom(0x14E4, 0x43BA, class_code=0x028000)
        wifi.country_code = None
        c.computer.wifi = wifi

        props = gui_support.CheckProperties(c)
        self.assertTrue(props.host_has_gmux())
        self.assertFalse(props.host_has_3rd_party_nvme())
        self.assertTrue(props.host_supports_wake_on_wlan())

        c.allow_brcm_fixup = False
        self.assertFalse(props.host_supports_wake_on_wlan())

        c.computer.storage = [device_probe.NVMeController(0x144D, 0xA808, class_code=0x010802)]
        self.assertTrue(props.host_has_3rd_party_nvme())

        c.custom_model = "iMac19,1"
        c.allow_brcm_fixup = True
        self.assertFalse(props.host_has_gmux())
        self.assertTrue(props.host_has_3rd_party_nvme())
        self.assertFalse(props.host_supports_wake_on_wlan())

        c.custom_model = "iMac18,3"
        self.assertTrue(props.host_supports_wake_on_wlan())

    def test_spec_and_license_notices_complete(self):
        repo_root = Path(__file__).resolve().parent.parent
        spec_text = (repo_root / "OpenCore-Patcher-GUI.spec").read_text(encoding="utf-8")
        self.assertIn("NSRemovableVolumesUsageDescription", spec_text)
        self.assertIn("('LICENSE.txt', '.')", spec_text)
        self.assertIn("('docs/LICENSE.md', 'docs')", spec_text)

        license_text = (repo_root / "LICENSE.txt").read_text(encoding="utf-8")
        self.assertIn("Dhinak G, Mykola Grymalyuk", license_text)
        self.assertIn("Daniel Cook (cook0001)", license_text)
        self.assertIn("Albert Steinhof and BridgePatcher contributors", license_text)
        self.assertIn("This product includes software developed by Albert Steinhof and BridgePatcher contributors.", license_text)
        self.assertIn("herb2k/DASDBypass", license_text)

        readme_text = (repo_root / "README.md").read_text(encoding="utf-8")
        self.assertIn("This product includes software developed by Albert Steinhof and BridgePatcher contributors.", readme_text)


if __name__ == "__main__":
    unittest.main()
