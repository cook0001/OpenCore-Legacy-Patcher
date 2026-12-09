import copy
import plistlib
import sys
import tempfile
import types
import unittest
import zipfile
from pathlib import Path

try:
    from tests._linux_stubs import install_linux_stubs_if_needed
except ModuleNotFoundError:
    from _linux_stubs import install_linux_stubs_if_needed


install_linux_stubs_if_needed()

from opencore_legacy_patcher import constants  # noqa: E402
from opencore_legacy_patcher.detections import device_probe  # noqa: E402
from opencore_legacy_patcher.efi_builder import graphics_audio, misc, support  # noqa: E402
from opencore_legacy_patcher.efi_builder.networking import wireless  # noqa: E402


def _setup_temp_build_tree(tmp: str) -> tuple[constants.Constants, dict]:
    c = constants.Constants()
    c.current_path = Path(tmp)
    c.oc_folder.mkdir(parents=True, exist_ok=True)
    c.acpi_path.mkdir(parents=True, exist_ok=True)
    c.drivers_path.mkdir(parents=True, exist_ok=True)
    c.kexts_path.mkdir(parents=True, exist_ok=True)
    with c.plist_template.open("rb") as f:
        config = copy.deepcopy(plistlib.load(f))
    return c, config


class EfiBuilderRegressionTests(unittest.TestCase):
    def test_graphics_audio_mbp113_preserves_dgpu_device_id_and_skips_imac_revision(self):
        with tempfile.TemporaryDirectory() as tmp:
            c, config = _setup_temp_build_tree(tmp)
            igpu = device_probe.Intel(
                0x8086,
                0x0D26,
                class_code=0x030000,
                name="IGPU",
                acpi_path="IOACPIPlane:/_SB/PCI0@0/IGPU@20000",
                pci_path="PciRoot(0x0)/Pci(0x2,0x0)",
            )
            dgpu = device_probe.NVIDIA(
                0x10DE,
                0x0FE9,
                class_code=0x030000,
                name="GFX0",
                acpi_path="IOACPIPlane:/_SB/PCI0@0/PEG0@10000/GFX0@0",
                pci_path="PciRoot(0x0)/Pci(0x1,0x0)/Pci(0x0,0x0)",
            )
            c.computer = types.SimpleNamespace(gpus=[igpu, dgpu], igpu=igpu, dgpu=dgpu)
            c.serial_settings = "Minimal"

            graphics_audio.BuildGraphicsAudio("MacBookPro11,3", c, config)

            self.assertEqual(c.computer.dgpu.device_id, 0x0FE9)
            self.assertFalse(any(k.startswith("Hardware-iMac-dGPU-") for k in config["#Revision"]))
            self.assertNotIn("PciRoot(0x0)/Pci(0x1,0x0)/Pci(0x0,0x0)", config["DeviceProperties"]["Add"])

    def test_graphics_audio_imac122_skips_igpu_for_rx5500xt_mxm_detection(self):
        with tempfile.TemporaryDirectory() as tmp:
            c, config = _setup_temp_build_tree(tmp)
            igpu = device_probe.Intel(
                0x8086,
                0x0102,
                class_code=0x038000,
                name="IGPU",
                acpi_path="IOACPIPlane:/_SB/PCI0@0/IGPU@20000",
                pci_path="PciRoot(0x0)/Pci(0x2,0x0)",
            )
            dgpu = device_probe.AMD(
                0x1002,
                0x7340,
                class_code=0x030000,
                name="GFX0",
                acpi_path="IOACPIPlane:/_SB/PCI0@0/P0P2@10000/GFX0@0",
                pci_path="PciRoot(0x0)/Pci(0x1,0x0)/Pci(0x0,0x0)/Pci(0x0,0x0)/Pci(0x0,0x0)",
            )
            c.computer = types.SimpleNamespace(gpus=[igpu, dgpu], igpu=igpu, dgpu=dgpu)

            graphics_audio.BuildGraphicsAudio("iMac12,2", c, config)

            self.assertEqual(c.computer.dgpu.device_id, 0x7340)
            self.assertEqual(config["#Revision"].get("Hardware-iMac-dGPU-1"), "1002:7340")
            self.assertNotIn("Hardware-iMac-dGPU-2", config["#Revision"])
            self.assertIn("ATY,bin_image", config["DeviceProperties"]["Add"][dgpu.pci_path])

    def test_wireless_wake_on_wlan_does_not_duplicate_boot_arg(self):
        with tempfile.TemporaryDirectory() as tmp:
            c, config = _setup_temp_build_tree(tmp)
            wifi = device_probe.Broadcom(
                0x14E4,
                0x43A0,
                class_code=0x028000,
                name="ARPT",
                pci_path="PciRoot(0x0)/Pci(0x1C,0x2)/Pci(0x0,0x0)",
            )
            wifi.country_code = "US"
            c.computer = types.SimpleNamespace(wifi=wifi)
            c.enable_wake_on_wlan = True

            wireless.BuildWirelessNetworking("MacBookPro11,3", c, config)

            boot_args = config["NVRAM"]["Add"]["7C436110-AB2A-4BBB-A880-FE41995C9F82"]["boot-args"].split()
            self.assertEqual(boot_args.count("-brcmfxwowl"), 1)

    def test_build_support_cleanup_removes_dsym_bundles_from_kexts_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            c, config = _setup_temp_build_tree(tmp)
            c.opencore_zip_copied.write_bytes(b"")

            zip_path = c.kexts_path / "RestrictEvents-test.zip"
            with zipfile.ZipFile(zip_path, "w") as zf:
                zf.writestr("RestrictEvents.kext/Contents/Info.plist", "<plist/>")
                zf.writestr("RestrictEvents.kext.dSYM/Contents/Resources/DWARF/RestrictEvents", b"dwarf")

            support.BuildSupport("MacBookPro11,3", c, config).cleanup()

            self.assertTrue((c.kexts_path / "RestrictEvents.kext").is_dir())
            self.assertFalse((c.kexts_path / "RestrictEvents.kext.dSYM").exists())

    def test_angle_smbios_blacklist_boundaries(self):
        check = misc.BuildMiscellaneous._is_angle_blacklisted_smbios
        for blocked in [
            "MacBookAir5,2",
            "MacBookAir7,2",
            "MacBookPro9,1",
            "MacBookPro11,5",
            "MacBookPro12,1",
            "MacBook8,1",
            "MacBook8,1_v2",
            "Macmini6,2",
            "Macmini7,1",
            "iMac12,2",
            "iMac15,1",
            "iMac16,2",
        ]:
            self.assertTrue(check(blocked), f"Expected {blocked} to be blacklisted by ANGLE")

        for allowed in [
            "MacBookAir8,1",
            "MacBookPro13,1",
            "MacBookPro14,3",
            "MacBook9,1",
            "Macmini8,1",
            "iMac17,1",
            "iMac18,3",
            "iMacPro1,1",
            "MacPro5,1",
            "MacPro6,1",
            "MacPro7,1",
        ]:
            self.assertFalse(check(allowed), f"Expected {allowed} not to be blacklisted by ANGLE")

    def _run_misc_revpatch(self, model: str, *, serial_settings: str = "Minimal", override_smbios: str = "Default",
                           custom_model: bool = False, gpus=None, metal_build: bool = False,
                           imac_vendor: str = "None") -> tuple[list[str], dict]:
        with tempfile.TemporaryDirectory() as tmp:
            c, config = _setup_temp_build_tree(tmp)
            c.serial_settings = serial_settings
            c.override_smbios = override_smbios
            c.custom_model = custom_model
            c.metal_build = metal_build
            c.imac_vendor = imac_vendor
            c.computer = types.SimpleNamespace(
                gpus=gpus or [],
                internal_keyboard_type=None,
                trackpad_type=None,
                pcie_webcam=False,
                wifi=None,
            )
            c.fu_status = False
            misc.BuildMiscellaneous(model, c, config)
            nvram = config["NVRAM"]["Add"]["4D1FDA02-38C7-4A6A-9CC6-4BCCA8B30102"]
            tokens = nvram.get("revpatch", "").split(",") if nvram.get("revpatch") else []
            return tokens, config

    def test_misc_revpatch_angle_and_mtl2_matrix(self):
        sandy_bridge = device_probe.Intel(0x8086, 0x0102, class_code=0x030000)
        terascale2 = device_probe.AMD(0x1002, 0x6741, class_code=0x030000)
        haswell = device_probe.Intel(0x8086, 0x0D26, class_code=0x030000)
        kepler = device_probe.NVIDIA(0x10DE, 0x0FE9, class_code=0x030000)
        amd_gcn = device_probe.AMD(0x1002, 0x6810, class_code=0x030000)
        amd_polaris = device_probe.AMD(0x1002, 0x67DF, class_code=0x030000)
        skylake = device_probe.Intel(0x8086, 0x1926, class_code=0x030000)

        # Pre-2016 SMBIOS + Mac1 GPUs under Minimal spoofing -> both angle and mtl2
        tokens, config = self._run_misc_revpatch("MacBookPro11,3", serial_settings="Minimal", gpus=[haswell, kepler])
        self.assertIn("angle", tokens)
        self.assertIn("mtl2", tokens)
        self.assertTrue(
            support.BuildSupport("MacBookPro11,3", constants.Constants(), config)
            .get_kext_by_bundle_path("RestrictEvents.kext")["Enabled"]
        )

        # Moderate spoofing bumps MacBookPro11,3 -> MacBookPro14,3 (not SMBIOS-blacklisted), still needs mtl2
        tokens, _ = self._run_misc_revpatch("MacBookPro11,3", serial_settings="Moderate", gpus=[haswell, kepler])
        self.assertNotIn("angle", tokens)
        self.assertIn("mtl2", tokens)

        # Moderate spoofing with explicit pre-2016 override_smbios still needs angle
        tokens, _ = self._run_misc_revpatch(
            "MacBookPro11,3", serial_settings="Moderate", override_smbios="MacBookPro11,5", gpus=[haswell, kepler]
        )
        self.assertIn("angle", tokens)
        self.assertIn("mtl2", tokens)

        # Pre-2016 SMBIOS with AMD Mac2 GPU -> angle only, no mtl2
        tokens, _ = self._run_misc_revpatch("iMac15,1", serial_settings="Minimal", gpus=[amd_gcn])
        self.assertIn("angle", tokens)
        self.assertNotIn("mtl2", tokens)

        # MacPro6,1 with AMD FirePro (Mac2) -> neither angle nor mtl2
        tokens, _ = self._run_misc_revpatch("MacPro6,1", serial_settings="Minimal", gpus=[amd_gcn])
        self.assertNotIn("angle", tokens)
        self.assertNotIn("mtl2", tokens)

        # MacPro5,1 local with Kepler -> mtl2 only; local with Polaris -> neither; external -> mtl2
        tokens, _ = self._run_misc_revpatch("MacPro5,1", serial_settings="Minimal", gpus=[kepler])
        self.assertNotIn("angle", tokens)
        self.assertIn("mtl2", tokens)

        tokens, _ = self._run_misc_revpatch("MacPro5,1", serial_settings="Minimal", gpus=[amd_polaris])
        self.assertNotIn("angle", tokens)
        self.assertNotIn("mtl2", tokens)

        tokens, _ = self._run_misc_revpatch("MacPro5,1", serial_settings="Minimal", custom_model=True)
        self.assertNotIn("angle", tokens)
        self.assertIn("mtl2", tokens)

        # Stock non-Metal Macs -> neither angle nor mtl2
        tokens, _ = self._run_misc_revpatch("iMac12,1", serial_settings="Minimal", gpus=[sandy_bridge, terascale2])
        self.assertNotIn("angle", tokens)
        self.assertNotIn("mtl2", tokens)

        tokens, _ = self._run_misc_revpatch("iMac12,1", serial_settings="Minimal", custom_model=True)
        self.assertNotIn("angle", tokens)
        self.assertNotIn("mtl2", tokens)

        tokens, _ = self._run_misc_revpatch("MacBookPro8,1", serial_settings="Minimal", custom_model=True)
        self.assertNotIn("angle", tokens)
        self.assertNotIn("mtl2", tokens)

        # Stale imac_vendor without metal_build enabled must not emit angle or mtl2
        tokens, _ = self._run_misc_revpatch(
            "iMac12,2", serial_settings="Minimal", custom_model=True, metal_build=False, imac_vendor="Nvidia"
        )
        self.assertNotIn("angle", tokens)
        self.assertNotIn("mtl2", tokens)

        # iMac12,2 with MXM Nvidia Kepler (external or pre-swap host build) -> both angle and mtl2
        tokens, _ = self._run_misc_revpatch(
            "iMac12,2", serial_settings="Minimal", custom_model=True, metal_build=True, imac_vendor="Nvidia"
        )
        self.assertIn("angle", tokens)
        self.assertIn("mtl2", tokens)

        tokens, _ = self._run_misc_revpatch(
            "iMac12,2", serial_settings="Minimal", gpus=[sandy_bridge, terascale2], metal_build=True, imac_vendor="Nvidia"
        )
        self.assertIn("angle", tokens)
        self.assertIn("mtl2", tokens)

        # iMac12,2 external build with MXM AMD Metal GPU -> angle only, no mtl2
        tokens, _ = self._run_misc_revpatch(
            "iMac12,2", serial_settings="Minimal", custom_model=True, metal_build=True, imac_vendor="AMD"
        )
        self.assertIn("angle", tokens)
        self.assertNotIn("mtl2", tokens)

        # Skylake MacBookPro13,1 (2016+, Mac2) -> neither angle nor mtl2
        tokens, _ = self._run_misc_revpatch("MacBookPro13,1", serial_settings="Minimal", gpus=[skylake])
        self.assertNotIn("angle", tokens)
        self.assertNotIn("mtl2", tokens)

    def test_restrictevents_anglefix_archives_present(self):
        c = constants.Constants()
        self.assertEqual(c.restrictevents_version, "1.1.7-AngleFix")
        for dbg in (False, True):
            c.kext_debug = dbg
            self.assertTrue(c.restrictevents_path.is_file(), f"Missing {c.restrictevents_path}")
            with zipfile.ZipFile(c.restrictevents_path) as zf:
                names = set(zf.namelist())
                self.assertIn("RestrictEvents.kext/Contents/Info.plist", names)
                self.assertIn("RestrictEvents.kext/Contents/MacOS/RestrictEvents", names)


if __name__ == "__main__":
    unittest.main()
