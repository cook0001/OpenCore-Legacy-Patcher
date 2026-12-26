import copy
import plistlib
import shutil
import struct
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock
import zipfile
from pathlib import Path

try:
    from tests._linux_stubs import install_linux_stubs_if_needed
except ModuleNotFoundError:
    from _linux_stubs import install_linux_stubs_if_needed


install_linux_stubs_if_needed()

from opencore_legacy_patcher import constants  # noqa: E402
from opencore_legacy_patcher.detections import device_probe  # noqa: E402
from opencore_legacy_patcher.efi_builder import acpi_builder, graphics_audio, misc, smbios, support, usb_map  # noqa: E402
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

    def _run_misc_angle_fixup(
        self,
        model: str,
        *,
        serial_settings: str = "Minimal",
        override_smbios: str = "Default",
        custom_model: bool = False,
        gpus=None,
        metal_build: bool = False,
        imac_vendor: str = "None",
    ) -> tuple[bool, list[str]]:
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
            kext_enabled = bool(
                support.BuildSupport(model, c, config)
                .get_kext_by_bundle_path("AngleMetalFixup.kext")["Enabled"]
            )
            nvram = config["NVRAM"]["Add"]["4D1FDA02-38C7-4A6A-9CC6-4BCCA8B30102"]
            tokens = nvram.get("revpatch", "").split(",") if nvram.get("revpatch") else []
            return kext_enabled, tokens

    def test_misc_angle_metal_fixup_matrix(self):
        sandy_bridge = device_probe.Intel(0x8086, 0x0102, class_code=0x030000)
        terascale2 = device_probe.AMD(0x1002, 0x6741, class_code=0x030000)
        haswell = device_probe.Intel(0x8086, 0x0D26, class_code=0x030000)
        kepler = device_probe.NVIDIA(0x10DE, 0x0FE9, class_code=0x030000)
        amd_gcn = device_probe.AMD(0x1002, 0x6810, class_code=0x030000)
        skylake = device_probe.Intel(0x8086, 0x1926, class_code=0x030000)

        # Pre-2016 SMBIOS + Metal GPU under Minimal spoofing -> AngleMetalFixup enabled, no RestrictEvents revpatch hacks
        enabled, tokens = self._run_misc_angle_fixup("MacBookPro11,3", serial_settings="Minimal", gpus=[haswell, kepler])
        self.assertTrue(enabled)
        self.assertNotIn("angle", tokens)
        self.assertNotIn("mtl2", tokens)

        # Moderate spoofing bumps MacBookPro11,3 -> MacBookPro14,3 -> SMBIOS gate not needed
        enabled, tokens = self._run_misc_angle_fixup("MacBookPro11,3", serial_settings="Moderate", gpus=[haswell, kepler])
        self.assertFalse(enabled)
        self.assertNotIn("angle", tokens)
        self.assertNotIn("mtl2", tokens)

        # Moderate spoofing with explicit pre-2016 override -> AngleMetalFixup enabled
        enabled, _ = self._run_misc_angle_fixup(
            "MacBookPro11,3", serial_settings="Moderate", override_smbios="MacBookPro11,5", gpus=[haswell, kepler]
        )
        self.assertTrue(enabled)

        # Pre-2016 SMBIOS with AMD GCN Mac2 GPU -> AngleMetalFixup enabled for SMBIOS gate
        enabled, _ = self._run_misc_angle_fixup("iMac15,1", serial_settings="Minimal", gpus=[amd_gcn])
        self.assertTrue(enabled)

        # MacPro5,1 / MacPro6,1 / Skylake MacBookPro13,1 -> not SMBIOS-blacklisted
        for model, gpus in [
            ("MacPro5,1", [kepler]),
            ("MacPro6,1", [amd_gcn]),
            ("MacBookPro13,1", [skylake]),
        ]:
            enabled, _ = self._run_misc_angle_fixup(model, serial_settings="Minimal", gpus=gpus)
            self.assertFalse(enabled, f"Expected AngleMetalFixup disabled for {model}")

        # Stock non-Metal Macs -> disabled
        for model, gpus, custom in [
            ("iMac12,1", [sandy_bridge, terascale2], False),
            ("iMac12,1", [], True),
            ("MacBookPro8,1", [], True),
        ]:
            enabled, _ = self._run_misc_angle_fixup(model, serial_settings="Minimal", gpus=gpus, custom_model=custom)
            self.assertFalse(enabled)

        # MXM Metal upgrade on pre-2016 iMac -> enabled only when metal_build=True
        enabled, _ = self._run_misc_angle_fixup(
            "iMac12,2", serial_settings="Minimal", custom_model=True, metal_build=False, imac_vendor="Nvidia"
        )
        self.assertFalse(enabled)

        for vendor in ("Nvidia", "AMD"):
            enabled, _ = self._run_misc_angle_fixup(
                "iMac12,2", serial_settings="Minimal", custom_model=True, metal_build=True, imac_vendor=vendor
            )
            self.assertTrue(enabled)

    def test_angle_metal_fixup_payloads_present(self):
        c = constants.Constants()
        self.assertEqual(c.restrictevents_version, "1.1.7")
        self.assertEqual(c.anglemetalfixup_version, "0.1.1")
        self.assertTrue(c.angle_metal_compat_dylib_path.is_file(), f"Missing {c.angle_metal_compat_dylib_path}")
        for variant in ("RELEASE", "DEBUG"):
            c.kext_variant = variant
            self.assertTrue(c.anglemetalfixup_path.is_file(), f"Missing {c.anglemetalfixup_path}")
            with zipfile.ZipFile(c.anglemetalfixup_path) as zf:
                names = set(zf.namelist())
                self.assertIn("AngleMetalFixup.kext/Contents/Info.plist", names)
                self.assertIn("AngleMetalFixup.kext/Contents/MacOS/AngleMetalFixup", names)

    @staticmethod
    def _decode_aml_pkg_length(buf: bytes, pos: int) -> tuple[int, int]:
        lead = buf[pos]
        follow = lead >> 6
        if follow == 0:
            return lead & 0x3F, pos + 1
        assert (lead & 0x30) == 0, "Reserved bits 4-5 must be 0 for multi-byte PkgLength"
        length = lead & 0x0F
        shift = 4
        for i in range(1, follow + 1):
            length |= buf[pos + i] << shift
            shift += 8
        return length, pos + 1 + follow

    @staticmethod
    def _decode_aml_namestring(buf: bytes, pos: int) -> tuple[tuple[str, ...], int]:
        assert buf[pos] == 0x5C, f"Expected RootChar '\\' at {pos:#x}"
        pos += 1
        prefix = buf[pos]
        if prefix == 0x2E:
            pos += 1
            count = 2
        elif prefix == 0x2F:
            count = buf[pos + 1]
            pos += 2
        else:
            count = 1
        segs = []
        for _ in range(count):
            segs.append(buf[pos:pos + 4].decode("ascii"))
            pos += 4
        return tuple(segs), pos

    @staticmethod
    def _decode_aml_int(buf: bytes, pos: int) -> tuple[int, int]:
        op = buf[pos]
        if op == 0x00:
            return 0, pos + 1
        if op == 0x01:
            return 1, pos + 1
        if op == 0x0A:
            return buf[pos + 1], pos + 2
        if op == 0x0B:
            return struct.unpack_from("<H", buf, pos + 1)[0], pos + 3
        if op == 0x0C:
            return struct.unpack_from("<I", buf, pos + 1)[0], pos + 5
        raise AssertionError(f"Unexpected AML integer opcode {op:#x} at {pos:#x}")

    def _parse_aml_devices(self, buf: bytes, start: int, end: int) -> list[dict]:
        devices = []
        pos = start
        while pos < end:
            assert buf[pos:pos + 2] == b"\x5b\x82", f"Expected DeviceOp at {pos:#x}"
            pkg_start = pos + 2
            pkg_len, p = self._decode_aml_pkg_length(buf, pkg_start)
            dev_end = pkg_start + pkg_len
            name = buf[p:p + 4].decode("ascii")
            p += 4
            adr = None
            has_sta = False
            children = []
            while p < dev_end:
                if buf[p] == 0x08 and buf[p + 1:p + 5] == b"_ADR":
                    adr, p = self._decode_aml_int(buf, p + 5)
                elif buf[p] == 0x14:
                    m_start = p + 1
                    m_len, mp = self._decode_aml_pkg_length(buf, m_start)
                    assert buf[mp:mp + 5] == b"_STA\x00"
                    has_sta = True
                    p = m_start + m_len
                elif buf[p:p + 2] == b"\x5b\x82":
                    children = self._parse_aml_devices(buf, p, dev_end)
                    p = dev_end
                else:
                    raise AssertionError(f"Unexpected opcode {buf[p]:#x} inside device {name}")
            devices.append({"name": name, "adr": adr, "has_sta": has_sta, "children": children})
            pos = dev_end
        return devices

    def test_acpi_builder_generates_spec_valid_aml_and_merges_shared_bridges(self):
        aml = acpi_builder.build_gpu_bridge_ssdt([
            (("_SB", "PCI0", "IOU0", "PXS1"), [(0, 0), (1, 0), (0, 0)]),
            (("_SB", "PCI0", "IOU0", "PXS1"), [(0, 0), (2, 0), (0, 0)]),
            (("_SB", "PCI0", "IOU1", "PXS2"), [(0, 0), (0, 0)]),
        ])
        sig, length, rev, _cksum, oem_id, table_id, oem_rev, creator_id, _crev = struct.unpack_from("<4sIBB6s8sI4sI", aml, 0)
        self.assertEqual(sig, b"SSDT")
        self.assertEqual(length, len(aml))
        self.assertEqual(rev, 2)
        self.assertEqual(sum(aml) & 0xFF, 0)
        self.assertEqual(oem_id, b"DRTNIA")
        self.assertEqual(table_id, b"GPUBRG\x00\x00")
        self.assertEqual(oem_rev, 0x00001000)
        self.assertEqual(creator_id, b"OCLP")

        # Parse every Scope and nested Device back out of AML bytecode
        scopes = {}
        pos = 36
        while pos < len(aml):
            self.assertEqual(aml[pos], 0x10)
            pkg_start = pos + 1
            pkg_len, p = self._decode_aml_pkg_length(aml, pkg_start)
            scope_end = pkg_start + pkg_len
            scope_name, p = self._decode_aml_namestring(aml, p)
            scopes[scope_name] = self._parse_aml_devices(aml, p, scope_end)
            pos = scope_end
        self.assertEqual(pos, len(aml))

        self.assertIn(("_SB_", "PCI0", "IOU0", "PXS1"), scopes)
        self.assertIn(("_SB_", "PCI0", "IOU1", "PXS2"), scopes)

        # Shared upstream (0,0) under PXS1 merges into one OBR0 with two distinct child bridges
        pxs1_devs = scopes[("_SB_", "PCI0", "IOU0", "PXS1")]
        self.assertEqual(len(pxs1_devs), 1)
        self.assertEqual(pxs1_devs[0]["name"], "OBR0")
        self.assertEqual(pxs1_devs[0]["adr"], 0x00000000)
        self.assertTrue(pxs1_devs[0]["has_sta"])
        self.assertEqual(
            [(c["name"], c["adr"], c["children"][0]["name"], c["children"][0]["adr"]) for c in pxs1_devs[0]["children"]],
            [
                ("OBR0", 0x00010000, "GFX0", 0x00000000),
                ("OBR1", 0x00020000, "GFX0", 0x00000000),
            ],
        )

        # Verify _STA method bytecode matches iasl-compiled SSDT-CPBG.aml layout
        sta_bytes = acpi_builder._encode_darwin_sta_method()
        self.assertEqual(
            sta_bytes,
            bytes.fromhex("141b5f53544100a0105f4f53490d44617277696e00a40a0fa103a400"),
        )

        # When iasl is installed, verify real ACPICA disassembly and clean recompilation
        iasl_bin = shutil.which("iasl")
        if iasl_bin:
            with tempfile.TemporaryDirectory() as tmp:
                tdir = Path(tmp)
                aml_path = tdir / "SSDT-GPU-BRIDGE.aml"
                aml_path.write_bytes(aml)
                dis = subprocess.run([iasl_bin, "-d", str(aml_path)], cwd=tdir, capture_output=True, text=True)
                self.assertEqual(dis.returncode, 0, dis.stdout + dis.stderr)
                dsl_path = tdir / "SSDT-GPU-BRIDGE.dsl"
                self.assertTrue(dsl_path.is_file())
                recomp = subprocess.run(
                    [iasl_bin, "-p", str(tdir / "recompiled"), str(dsl_path)],
                    cwd=tdir,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(recomp.returncode, 0, recomp.stdout + recomp.stderr)
                self.assertIn("0 Errors, 0 Warnings", recomp.stdout)

    def test_macpro_bridged_gpu_generates_ssdt_uses_device_properties_and_is_boot2_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            c, config = _setup_temp_build_tree(tmp)
            bridged_amd = device_probe.AMD(
                vendor_id=0x1002,
                device_id=0x731F,
                class_code=0x030000,
                name="GFX0",
                model="AMD Radeon RX 5700 XT",
                acpi_path=None,
                pci_path="PciRoot(0x0)/Pci(0x3,0x0)/Pci(0x0,0x0)/Pci(0x0,0x0)/Pci(0x0,0x0)",
            )
            c.computer = types.SimpleNamespace(
                real_model="MacPro5,1",
                gpus=[bridged_amd],
                dgpu=bridged_amd,
                igpu=None,
                storage=[],
            )
            c.custom_model = None

            graphics_audio.BuildGraphicsAudio("MacPro5,1", c, config)

            ssdt_file = c.acpi_path / acpi_builder.GPU_BRIDGE_SSDT_FILENAME
            self.assertTrue(ssdt_file.is_file())
            boot1_aml = ssdt_file.read_bytes()
            self.assertEqual(sum(boot1_aml) & 0xFF, 0)

            acpi_entry = support.BuildSupport("MacPro5,1", c, config).get_item_by_kv(
                config["ACPI"]["Add"], "Path", acpi_builder.GPU_BRIDGE_SSDT_FILENAME
            )
            self.assertIsNotNone(acpi_entry)
            self.assertTrue(acpi_entry["Enabled"])

            dp = config["DeviceProperties"]["Add"].get(bridged_amd.pci_path)
            self.assertIsNotNone(dp)
            self.assertEqual(dp["agdpmod"], "pikera")
            self.assertEqual(dp["rebuild-device-tree"], 1)
            self.assertEqual(dp["enable-gva-support"], 1)
            boot_args = config["NVRAM"]["Add"]["7C436110-AB2A-4BBB-A880-FE41995C9F82"]["boot-args"].split()
            self.assertNotIn("agdpmod=pikera", boot_args)
            self.assertNotIn("-wegtree", boot_args)

            # Boot 2: after booting with SSDT-GPU-BRIDGE.aml, IOReg reports /OBR0@0/GFX0@0.
            # Rebuilding OpenCore must still regenerate the exact same SSDT and DeviceProperties.
            c2, config2 = _setup_temp_build_tree(tmp)
            bridged_amd_boot2 = device_probe.AMD(
                vendor_id=0x1002,
                device_id=0x731F,
                class_code=0x030000,
                name="GFX0",
                model="AMD Radeon RX 5700 XT",
                acpi_path="IOACPIPlane:/_SB/PCI0@0/IOU0@30000/PXS1@ffff/OBR0@0/GFX0@0",
                pci_path="PciRoot(0x0)/Pci(0x3,0x0)/Pci(0x0,0x0)/Pci(0x0,0x0)/Pci(0x0,0x0)",
            )
            c2.computer = types.SimpleNamespace(
                real_model="MacPro5,1",
                gpus=[bridged_amd_boot2],
                dgpu=bridged_amd_boot2,
                igpu=None,
                storage=[],
            )
            c2.custom_model = None

            graphics_audio.BuildGraphicsAudio("MacPro5,1", c2, config2)

            boot2_aml = (c2.acpi_path / acpi_builder.GPU_BRIDGE_SSDT_FILENAME).read_bytes()
            self.assertEqual(boot2_aml, boot1_aml)
            self.assertIn(bridged_amd_boot2.pci_path, config2["DeviceProperties"]["Add"])

    def test_macpro_bridged_nvidia_web_driver_and_unknown_slot_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Bridged NVIDIA Maxwell GPU using live ancestor acpi_parent_path on MacPro3,1
            c, config = _setup_temp_build_tree(tmp)
            bridged_nv = device_probe.NVIDIA(
                vendor_id=0x10DE,
                device_id=0x13BB,
                class_code=0x030000,
                name="GFX0",
                model="NVIDIA Quadro K620",
                acpi_path=None,
                acpi_parent_path="IOACPIPlane:/_SB/PCI0@0/NPE3@50000/PXS1@0",
                acpi_missing_hops=[(0, 0), (0, 0)],
                pci_path="PciRoot(0x0)/Pci(0x5,0x0)/Pci(0x0,0x0)/Pci(0x0,0x0)/Pci(0x0,0x0)",
            )
            c.computer = types.SimpleNamespace(
                real_model="MacPro3,1",
                gpus=[bridged_nv],
                dgpu=bridged_nv,
                igpu=None,
                storage=[],
            )
            c.custom_model = None

            graphics_audio.BuildGraphicsAudio("MacPro3,1", c, config)

            self.assertTrue((c.acpi_path / acpi_builder.GPU_BRIDGE_SSDT_FILENAME).is_file())
            dp = config["DeviceProperties"]["Add"][bridged_nv.pci_path]
            self.assertEqual(dp["agdpmod"], "vit9696")
            self.assertEqual(dp["disable-metal"], 1)
            self.assertEqual(dp["force-compat"], 1)
            boot_args = config["NVRAM"]["Add"]["7C436110-AB2A-4BBB-A880-FE41995C9F82"]["boot-args"]
            self.assertNotIn("ngfxgl=1", boot_args)

            # Unresolvable slot with no acpi_path and no acpi_parent_path falls back safely to boot-args
            c_fb, config_fb = _setup_temp_build_tree(tmp)
            unmapped_amd = device_probe.AMD(
                vendor_id=0x1002,
                device_id=0x731F,
                class_code=0x030000,
                name="GFX0",
                acpi_path=None,
                pci_path="PciRoot(0x0)/Pci(0x9,0x0)/Pci(0x0,0x0)/Pci(0x0,0x0)/Pci(0x0,0x0)",
            )
            c_fb.computer = types.SimpleNamespace(
                real_model="MacPro3,1",
                gpus=[unmapped_amd],
                dgpu=unmapped_amd,
                igpu=None,
                storage=[],
            )
            c_fb.custom_model = None

            graphics_audio.BuildGraphicsAudio("MacPro3,1", c_fb, config_fb)

            self.assertIsNone(
                support.BuildSupport("MacPro3,1", c_fb, config_fb).get_item_by_kv(
                    config_fb["ACPI"]["Add"], "Path", acpi_builder.GPU_BRIDGE_SSDT_FILENAME
                )
            )
            self.assertNotIn(unmapped_amd.pci_path, config_fb["DeviceProperties"]["Add"])
            fb_args = config_fb["NVRAM"]["Add"]["7C436110-AB2A-4BBB-A880-FE41995C9F82"]["boot-args"].split()
            self.assertIn("agdpmod=pikera", fb_args)
            self.assertIn("-wegtree", fb_args)

    def test_device_probe_populate_pci_path_captures_ancestor_acpi_path_and_missing_hops(self):
        # Simulated IOService hierarchy: display@0 -> br1 -> pci-bridge@0 -> br2 -> PXS1@0 (has acpi-path) -> br3 -> IOU0@3 -> PCI0
        nodes = {
            "gpu": {"class": "IOPCIDevice", "loc": b"0,0\x00", "acpi": None, "parent": "br1"},
            "br1": {"class": "IOPCIBridge", "parent": "ds_br"},
            "ds_br": {"class": "IOPCIDevice", "loc": b"0,0\x00", "acpi": None, "parent": "br2"},
            "br2": {"class": "IOPCIBridge", "parent": "pxs1"},
            "pxs1": {"class": "IOPCIDevice", "loc": b"0,0\x00", "acpi": "IOACPIPlane:/_SB/PCI0@0/IOU0@30000/PXS1@ffff", "parent": "br3"},
            "br3": {"class": "IOPCIBridge", "parent": "iou0"},
            "iou0": {"class": "IOPCIDevice", "loc": b"3,0\x00", "acpi": "IOACPIPlane:/_SB/PCI0@0/IOU0@30000", "parent": "pci0"},
            "pci0": {"class": "IOACPIPlatformDevice", "uid": 0, "acpi": "IOACPIPlane:/_SB/PCI0@0", "parent": None},
        }

        fake_ioreg = types.SimpleNamespace(
            kCFAllocatorDefault=None,
            kNilOptions=0,
            IOObjectConformsTo=lambda entry, cls: nodes[entry]["class"] == cls.decode(),
            IORegistryEntryGetLocationInPlane=lambda entry, plane, _n: (0, nodes[entry]["loc"]),
            IORegistryEntryCreateCFProperty=lambda entry, key, _a, _o: nodes[entry].get("uid" if key == "_UID" else "acpi"),
            IORegistryEntryCopyPath=lambda entry, plane: nodes[entry].get("acpi"),
            IORegistryEntryGetParentEntry=lambda entry, plane, _n: (0, nodes[entry]["parent"]),
            IOObjectRelease=lambda entry: 0,
            corefoundation_to_native=lambda v: v,
            io_name_t_to_str=lambda b: b.partition(b"\0")[0].decode(),
        )

        dev = device_probe.AMD(vendor_id=0x1002, device_id=0x731F, class_code=0x030000, acpi_path=None)
        with mock.patch.object(device_probe, "ioreg", fake_ioreg):
            dev.populate_pci_path("gpu")

        self.assertEqual(dev.pci_path, "PciRoot(0x0)/Pci(0x3,0x0)/Pci(0x0,0x0)/Pci(0x0,0x0)/Pci(0x0,0x0)")
        self.assertEqual(dev.acpi_parent_path, "IOACPIPlane:/_SB/PCI0@0/IOU0@30000/PXS1@ffff")
        self.assertEqual(dev.acpi_missing_hops, [(0, 0), (0, 0)])

    def test_imac_legacy_gcn_power_gate_emits_direct_and_weg_cail_keys(self):
        expected_cail = {
            "CAIL,CAIL_DisableDrmdmaPowerGating": 1,
            "CAIL,CAIL_DisableGfxCGPowerGating": 1,
            "CAIL,CAIL_DisableUVDPowerGating": 1,
            "CAIL,CAIL_DisableVCEPowerGating": 1,
            "CAIL_DisableDrmdmaPowerGating": 1,
            "CAIL_DisableGfxCGPowerGating": 1,
            "CAIL_DisableUVDPowerGating": 1,
            "CAIL_DisableVCEPowerGating": 1,
        }

        with tempfile.TemporaryDirectory() as tmp:
            # 1. Local iMac12,2 with Pitcairn MXM (HD 7970M, no cail_properties in AMDRadeonX4000)
            c, config = _setup_temp_build_tree(tmp)
            dgpu = device_probe.AMD(
                0x1002,
                0x6800,
                class_code=0x030000,
                name="GFX0",
                acpi_path="IOACPIPlane:/_SB/PCI0@0/P0P2@10000/GFX0@0",
                pci_path="PciRoot(0x0)/Pci(0x1,0x0)/Pci(0x0,0x0)",
            )
            c.computer = types.SimpleNamespace(gpus=[dgpu], igpu=None, dgpu=dgpu)
            graphics_audio.BuildGraphicsAudio("iMac12,2", c, config)
            dp = config["DeviceProperties"]["Add"][dgpu.pci_path]
            for k, v in expected_cail.items():
                self.assertEqual(dp.get(k), v)

            # 2. External iMac11,2 custom build with imac_model=GCN populates both candidate PCI slots
            c2, config2 = _setup_temp_build_tree(tmp)
            c2.custom_model = "iMac11,2"
            c2.metal_build = True
            c2.imac_vendor = "AMD"
            c2.imac_model = "GCN"
            c2.computer = types.SimpleNamespace(gpus=[], igpu=None, dgpu=None)
            graphics_audio.BuildGraphicsAudio("iMac11,2", c2, config2)
            for slot in ("PciRoot(0x0)/Pci(0x1,0x0)/Pci(0x0,0x0)", "PciRoot(0x0)/Pci(0x3,0x0)/Pci(0x0,0x0)"):
                dp2 = config2["DeviceProperties"]["Add"][slot]
                for k, v in expected_cail.items():
                    self.assertEqual(dp2.get(k), v)

            # 3. External iMac12,2 custom Lexa build on a Legacy GCN host must not leak GCN CAIL keys
            c3, config3 = _setup_temp_build_tree(tmp)
            host_dgpu = device_probe.AMD(
                0x1002,
                0x679E,
                class_code=0x030000,
                name="GFX2",
                pci_path="PciRoot(0x0)/Pci(0x3,0x0)/Pci(0x0,0x0)",
            )
            c3.custom_model = "iMac12,2"
            c3.metal_build = True
            c3.imac_vendor = "AMD"
            c3.imac_model = "Lexa"
            c3.computer = types.SimpleNamespace(gpus=[host_dgpu], igpu=None, dgpu=host_dgpu)
            graphics_audio.BuildGraphicsAudio("iMac12,2", c3, config3)
            dp3 = config3["DeviceProperties"]["Add"]["PciRoot(0x0)/Pci(0x1,0x0)/Pci(0x0,0x0)"]
            self.assertEqual(dp3.get("model"), "AMD Radeon Pro WX 3200")
            for k in expected_cail:
                self.assertNotIn(k, dp3)

            # 4. Local iMac11,2 metal_build=True with imac_model=GCN at Pci(0x1,0x0) must not KeyError
            c4, config4 = _setup_temp_build_tree(tmp)
            local_112_dgpu = device_probe.AMD(
                0x1002,
                0x68C1,
                class_code=0x030000,
                name="GFX0",
                pci_path="PciRoot(0x0)/Pci(0x1,0x0)/Pci(0x0,0x0)",
            )
            c4.metal_build = True
            c4.imac_vendor = "AMD"
            c4.imac_model = "GCN"
            c4.computer = types.SimpleNamespace(gpus=[local_112_dgpu], igpu=None, dgpu=local_112_dgpu)
            graphics_audio.BuildGraphicsAudio("iMac11,2", c4, config4)
            dp4 = config4["DeviceProperties"]["Add"]["PciRoot(0x0)/Pci(0x1,0x0)/Pci(0x0,0x0)"]
            for k, v in expected_cail.items():
                self.assertEqual(dp4.get(k), v)
            self.assertNotIn("PciRoot(0x0)/Pci(0x3,0x0)/Pci(0x0,0x0)", config4["DeviceProperties"]["Add"])

    def test_atheros_tahoe_v102_edma_rx_and_tx_patches_present(self):
        with tempfile.TemporaryDirectory() as tmp:
            c, config = _setup_temp_build_tree(tmp)
            c.custom_model = "iMac12,1"
            c.computer = types.SimpleNamespace(wifi=None)

            self.assertEqual(c.airport_atheros_tahoe_version, "1.0.2")
            self.assertTrue(c.airport_atheros_tahoe_path.is_file())

            wireless.BuildWirelessNetworking("iMac12,1", c, config)

            ath_entry = next(
                k for k in config["Kernel"]["Add"]
                if k.get("BundlePath") == "AirPortAtheros40-Tahoe.kext"
            )
            self.assertTrue(ath_entry["Enabled"])
            self.assertEqual(ath_entry["MinKernel"], "25.0.0")

            with zipfile.ZipFile(c.airport_atheros_tahoe_path, "r") as zf:
                binary = zf.read("AirPortAtheros40-Tahoe.kext/Contents/MacOS/AirPortAtheros40")

            # Verify EDMA RX bounce hooks and restored _ath_rx_handler+0x216 instruction
            self.assertEqual(binary[0x20E0:0x20E6], bytes.fromhex("e83b96090090"))
            self.assertEqual(binary[0x2585:0x258C], bytes.fromhex("458bb584360000"))
            self.assertEqual(binary[0x2634:0x2639], bytes.fromhex("e88e900900"))
            self.assertEqual(binary[0x2C15:0x2C1A], bytes.fromhex("e81e8b0900"))
            # Verify TX bounce stub uses rel32 je instead of signed-overflow rel8 74 8a
            self.assertEqual(binary[0x61E76:0x61E7C], bytes.fromhex("0f848b000000"))

    def test_macpro61_fl1100_usb_quirks_and_device_mapper_override(self):
        br13_path = "PciRoot(0x0)/Pci(0x1,0x0)/Pci(0x0,0x0)/Pci(0x1,0x0)"
        xhc1_path = f"{br13_path}/Pci(0x0,0x0)"

        with tempfile.TemporaryDirectory() as tmp:
            c, config = _setup_temp_build_tree(tmp)
            c.custom_model = "MacPro6,1"
            c.computer = types.SimpleNamespace(
                internal_keyboard_type="",
                trackpad_type="",
                pcie_webcam=False,
            )
            config["DeviceProperties"]["Add"][xhc1_path] = {"custom-prop": b"\xaa"}
            config["NVRAM"]["Add"]["7C436110-AB2A-4BBB-A880-FE41995C9F82"]["boot-args"] = "keepsyms=1"

            misc.BuildMiscellaneous("MacPro6,1", c, config)

            # DeviceProperties on BR13@1 and XHC1@0 preserve existing keys
            self.assertEqual(config["DeviceProperties"]["Add"][br13_path], {"pci-aspm-default": b"\x00\x00\x00\x00"})
            self.assertEqual(
                config["DeviceProperties"]["Add"][xhc1_path],
                {
                    "custom-prop": b"\xaa",
                    "pci-aspm-default": b"\x00\x00\x00\x00",
                    "pci-skip-rematch-reset": b"\x01\x00\x00\x00",
                },
            )

            # usb-no-rtd3=1 added once and stays deduplicated on repeated runs
            boot_args = config["NVRAM"]["Add"]["7C436110-AB2A-4BBB-A880-FE41995C9F82"]["boot-args"].split()
            self.assertEqual(boot_args.count("usb-no-rtd3=1"), 1)
            misc.BuildMiscellaneous("MacPro6,1", c, config)
            boot_args_after = config["NVRAM"]["Add"]["7C436110-AB2A-4BBB-A880-FE41995C9F82"]["boot-args"].split()
            self.assertEqual(boot_args_after.count("usb-no-rtd3=1"), 1)

            # SMBIOS post-pass must preserve MacPro6,1-FL1100 without stamping "model" in both native and spoofed modes
            smbios_builder = smbios.BuildSMBIOS("MacPro6,1", c, config)
            smbios_builder.set_smbios()

            for kext_name, expect_tahoe_keys in (("USB-Map.kext", False), ("USB-Map-Tahoe.kext", True)):
                plist_path = c.kexts_path / kext_name / "Contents" / "Info.plist"
                self.assertTrue(plist_path.is_file(), f"Missing {kext_name}")
                with plist_path.open("rb") as f:
                    plist = plistlib.load(f)
                personalities = plist["IOKitPersonalities_x86_64"]

                fl1100 = personalities["MacPro6,1-FL1100"]
                self.assertEqual(fl1100["CFBundleIdentifier"], "com.apple.driver.usb.AppleUSBXHCIPCI")
                self.assertEqual(fl1100["IOClass"], "AppleUSBXHCIFL1100")
                self.assertEqual(fl1100["IOProviderClass"], "IOPCIDevice")
                self.assertEqual(fl1100["IOPCIPrimaryMatch"], "0x11001b73")
                self.assertEqual(fl1100["IOProbeScore"], 2000)
                self.assertTrue(fl1100["IOPCITunnelCompatible"])
                self.assertNotIn("IOPCIUseDeviceMapper", fl1100)
                self.assertNotIn("model", fl1100)

                xhc1 = personalities["MacPro6,1-XHC1"]
                xhc1_ports = xhc1["IOProviderMergeProperties"]["ports"]
                self.assertEqual(xhc1["model"], "MacPro6,1")
                self.assertEqual(xhc1["IONameMatch"], "XHC1")
                self.assertEqual("usb-port-type" in xhc1_ports["HS01"], expect_tahoe_keys)

                smbios_builder._patch_usb_map(plist_path, "MacPro7,1", "Moderate")
                with plist_path.open("rb") as f:
                    spoofed_plist = plistlib.load(f)
                spoofed = spoofed_plist["IOKitPersonalities_x86_64"]
                self.assertNotIn("model", spoofed["MacPro6,1-FL1100"])
                self.assertEqual(spoofed["MacPro6,1-XHC1"]["model"], "MacPro7,1")
                self.assertEqual(spoofed["MacPro6,1-XHC1"]["IONameMatch"], "SHC1")

            # Non-MacPro6,1 models must not receive MacPro6,1 FL1100 quirks
            with tempfile.TemporaryDirectory() as tmp2:
                c2, config2 = _setup_temp_build_tree(tmp2)
                c2.custom_model = "iMac15,1"
                c2.computer = types.SimpleNamespace(
                    internal_keyboard_type="",
                    trackpad_type="",
                    pcie_webcam=False,
                )
                misc.BuildMiscellaneous("iMac15,1", c2, config2)
                self.assertNotIn(br13_path, config2["DeviceProperties"]["Add"])
                self.assertNotIn(xhc1_path, config2["DeviceProperties"]["Add"])
                self.assertNotIn(
                    "usb-no-rtd3=1",
                    config2["NVRAM"]["Add"]["7C436110-AB2A-4BBB-A880-FE41995C9F82"]["boot-args"].split(),
                )
                with (c2.kexts_path / "USB-Map-Tahoe.kext" / "Contents" / "Info.plist").open("rb") as f:
                    other_plist = plistlib.load(f)
                self.assertNotIn("MacPro6,1-FL1100", other_plist["IOKitPersonalities_x86_64"])

    def test_upstream_apfs_t1_and_rootless_modern_wireless_efi_build(self):
        from opencore_legacy_patcher.efi_builder import firmware

        with tempfile.TemporaryDirectory() as tmp:
            c, config = _setup_temp_build_tree(tmp)
            c.custom_model = "MacBookPro14,3"
            c.computer = types.SimpleNamespace(
                wifi=None,
                internal_keyboard_type="",
                trackpad_type="",
                pcie_webcam=False,
            )

            self.assertEqual(c.patcher_support_pkg_version, "0.0.4")
            self.assertEqual(c.t1_key_store_tahoe_version, "1.3.0")
            self.assertEqual(c.legacy_wifi_compat_version, "1.0.0")
            self.assertEqual(c.ioskywalk_version, "1.2.1")
            self.assertEqual(c.io80211legacy_version, "1.0.1")
            self.assertEqual(c.airport_brcmnic_tahoe_version, "1.0.1")
            self.assertEqual(c.airport_atheros_tahoe_version, "1.0.2")

            firmware.BuildFirmware("MacBookPro14,3", c, config)
            wireless.BuildWirelessNetworking("MacBookPro14,3", c, config)
            misc.BuildMiscellaneous("MacBookPro14,3", c, config)

            # APFS workaround removed: EnableJumpstart is True and apfs_aligned.efi is absent
            self.assertTrue(config["UEFI"]["APFS"]["EnableJumpstart"])
            self.assertFalse(any(d.get("Path") == "apfs_aligned.efi" for d in config["UEFI"]["Drivers"]))

            # Rootless Modern Wireless stack enabled in expected order
            kext_map = {k["BundlePath"]: k for k in config["Kernel"]["Add"]}
            for bp in (
                "LegacyWiFiCompat.kext",
                "IOSkywalkFamily.kext",
                "IO80211FamilyLegacy.kext",
                "IO80211FamilyLegacy.kext/Contents/PlugIns/AirPortBrcmNIC.kext",
                "AirPortBrcmNIC-Tahoe.kext",
                "AppleKeyStore-Tahoe.kext",
            ):
                self.assertTrue(kext_map[bp]["Enabled"], f"{bp} should be enabled")

            self.assertEqual(kext_map["LegacyWiFiCompat.kext"]["MinKernel"], "23.0.0")
            block_map = {b["Identifier"]: b for b in config["Kernel"]["Block"]}
            self.assertTrue(block_map["com.apple.iokit.IOSkywalkFamily"]["Enabled"])
            self.assertTrue((c.kexts_path / "LegacyWiFiCompat-v1.0.0.zip").is_file())
            self.assertTrue((c.kexts_path / "AppleKeyStore-Tahoe-v1.3.0.zip").is_file())

    def test_security_enables_coretrust_and_patchcraft_anchor_in_order(self):
        import zipfile
        from opencore_legacy_patcher.efi_builder import security

        with tempfile.TemporaryDirectory() as tmp:
            c, config = _setup_temp_build_tree(tmp)
            c.custom_model = "MacPro6,1"
            c.sip_status = False
            c.secure_status = False
            c.disable_cs_lv = False
            c.disable_amfi = False
            c.computer = types.SimpleNamespace(
                wifi=None,
                internal_keyboard_type="",
                trackpad_type="",
                pcie_webcam=False,
            )

            security.BuildSecurity("MacPro6,1", c, config)

            bundle_order = [k["BundlePath"] for k in config["Kernel"]["Add"]]
            kext_map = {k["BundlePath"]: k for k in config["Kernel"]["Add"]}
            self.assertTrue(kext_map["CoreTrustAnchor.kext"]["Enabled"])
            self.assertTrue(kext_map["PatchCraftAnchor.kext"]["Enabled"])
            self.assertTrue(kext_map["AMFIPass.kext"]["Enabled"])
            self.assertLess(bundle_order.index("Lilu.kext"), bundle_order.index("CoreTrustAnchor.kext"))
            self.assertLess(bundle_order.index("CoreTrustAnchor.kext"), bundle_order.index("PatchCraftAnchor.kext"))
            self.assertLess(bundle_order.index("PatchCraftAnchor.kext"), bundle_order.index("AMFIPass.kext"))
            self.assertEqual(kext_map["PatchCraftAnchor.kext"]["ExecutablePath"], "")

            ct_zip = c.kexts_path / f"CoreTrustAnchor-v{c.coretrust_anchor_version}-RELEASE.zip"
            pc_zip = c.kexts_path / f"PatchCraftAnchor-v{c.patchcraft_anchor_version}.zip"
            self.assertTrue(ct_zip.is_file())
            self.assertTrue(pc_zip.is_file())
            with zipfile.ZipFile(ct_zip) as zf:
                names = zf.namelist()
                self.assertTrue(all(n.startswith("CoreTrustAnchor.kext/") for n in names), names)
            with zipfile.ZipFile(pc_zip) as zf:
                names = zf.namelist()
                self.assertTrue(all(n.startswith("PatchCraftAnchor.kext/") for n in names), names)

            boot_args = config["NVRAM"]["Add"]["7C436110-AB2A-4BBB-A880-FE41995C9F82"]["boot-args"].split()
            self.assertNotIn("amfi=0x80", boot_args)

    def test_check_coretrust_anchor_loaded_parses_ioreg_xml(self):
        from opencore_legacy_patcher.support import utilities

        xml_payload = plistlib.dumps([
            {
                "CFBundleIdentifier": "org.legacymackexts.CoreTrustAnchor",
                "LoadedAnchors": ["dev.patchcraft.root-ca"],
                "CoreTrustHooked": True,
            }
        ])
        fake_ok = types.SimpleNamespace(returncode=0, stdout=xml_payload)
        fake_empty = types.SimpleNamespace(returncode=0, stdout=plistlib.dumps([]))

        with mock.patch("opencore_legacy_patcher.support.utilities.subprocess.run", return_value=fake_ok):
            self.assertTrue(utilities.check_coretrust_anchor_loaded("dev.patchcraft.root-ca"))
            self.assertFalse(utilities.check_coretrust_anchor_loaded("dev.other.root-ca"))

        with mock.patch("opencore_legacy_patcher.support.utilities.subprocess.run", return_value=fake_empty):
            self.assertFalse(utilities.check_coretrust_anchor_loaded("dev.patchcraft.root-ca"))


if __name__ == "__main__":
    unittest.main()
