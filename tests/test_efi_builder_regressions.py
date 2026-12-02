import copy
import plistlib
import sys
import tempfile
import types
import unittest
import zipfile
from pathlib import Path


def _install_linux_stubs_if_needed() -> None:
    if sys.platform == "darwin":
        return

    if "objc" not in sys.modules:
        objc = types.ModuleType("objc")
        objc.loadBundleFunctions = lambda *args, **kwargs: None
        objc.loadBundleVariables = lambda *args, **kwargs: None
        sys.modules["objc"] = objc

    if "CoreFoundation" not in sys.modules:
        cf = types.ModuleType("CoreFoundation")
        cf.kCFAllocatorDefault = None
        cf.kCFPreferencesAnyHost = None
        cf.kCFPreferencesAnyUser = None
        cf.CFPreferencesCopyValue = lambda *args, **kwargs: None
        cf.CFRelease = lambda *args, **kwargs: None
        sys.modules["CoreFoundation"] = cf

    if "Foundation" not in sys.modules:
        foundation = types.ModuleType("Foundation")
        foundation.NSBundle = type(
            "NSBundle",
            (),
            {
                "bundleWithPath_": classmethod(lambda cls, path: None),
                "bundleWithIdentifier_": classmethod(lambda cls, ident: None),
            },
        )
        foundation.NSUserDefaults = type(
            "NSUserDefaults",
            (),
            {"standardUserDefaults": classmethod(lambda cls: types.SimpleNamespace(dictionaryRepresentation=lambda: {}))},
        )
        sys.modules["Foundation"] = foundation

    if "PyObjCTools" not in sys.modules:
        pyobjctools = types.ModuleType("PyObjCTools")
        conversion = types.ModuleType("PyObjCTools.Conversion")
        conversion.propertyListFromPythonCollection = lambda x: x
        conversion.pythonCollectionFromPropertyList = lambda x: x
        pyobjctools.Conversion = conversion
        sys.modules["PyObjCTools"] = pyobjctools
        sys.modules["PyObjCTools.Conversion"] = conversion

    if "py_sip_xnu" not in sys.modules:
        py_sip_xnu = types.ModuleType("py_sip_xnu")

        class _SipXnu:
            def __init__(self, *args, **kwargs):
                pass

            def get_sip_status(self):
                return types.SimpleNamespace(value=0, can_edit_root=True, can_load_arbitrary_kexts=True)

        py_sip_xnu.SipXnu = _SipXnu
        sys.modules["py_sip_xnu"] = py_sip_xnu

    if "requests" not in sys.modules:
        requests = types.ModuleType("requests")
        exceptions = types.ModuleType("requests.exceptions")

        class RequestException(Exception):
            pass

        exceptions.RequestException = RequestException
        exceptions.Timeout = RequestException
        exceptions.ConnectionError = RequestException
        exceptions.HTTPError = RequestException
        requests.exceptions = exceptions
        requests.RequestException = RequestException
        requests.Response = type("Response", (), {"status_code": 200, "content": b"", "text": "", "headers": {}, "json": lambda self: {}})
        requests.Session = type("Session", (), {"get": lambda self, *a, **kw: requests.Response()})
        requests.get = lambda *args, **kwargs: requests.Response()
        requests.head = lambda *args, **kwargs: requests.Response()
        sys.modules["requests"] = requests
        sys.modules["requests.exceptions"] = exceptions


_install_linux_stubs_if_needed()

from opencore_legacy_patcher import constants  # noqa: E402
from opencore_legacy_patcher.detections import device_probe  # noqa: E402
from opencore_legacy_patcher.efi_builder import graphics_audio, support  # noqa: E402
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


if __name__ == "__main__":
    unittest.main()
