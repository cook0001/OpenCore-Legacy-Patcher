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
from opencore_legacy_patcher.efi_builder.networking import wired, wireless  # noqa: E402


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

        # MacPro5,1 / MacPro6,1 / Skylake MacBookPro13,1 / T2 Macs -> not enabled
        for model, gpus in [
            ("MacPro5,1", [kepler]),
            ("MacPro6,1", [amd_gcn]),
            ("MacBookPro13,1", [skylake]),
            ("MacBookPro15,1", [skylake]),
        ]:
            enabled, _ = self._run_misc_angle_fixup(model, serial_settings="Minimal", gpus=gpus)
            self.assertFalse(enabled, f"Expected AngleMetalFixup disabled for {model}")

        # T2 Mac even with explicit pre-2016 override -> still disabled
        enabled, _ = self._run_misc_angle_fixup(
            "MacBookPro15,1", serial_settings="Moderate", override_smbios="MacBookPro11,3", gpus=[skylake]
        )
        self.assertFalse(enabled)

        # Malformed or empty SMBIOS strings fail closed
        for bad in ("", "MacBookPro", "MacBookPro11", "MacBookPro11,"):
            self.assertFalse(misc.BuildMiscellaneous._is_angle_blacklisted_smbios(bad))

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
        self.assertEqual(c.anglemetalfixup_version, "0.1.3")
        self.assertTrue(c.angle_metal_compat_dylib_path.is_file(), f"Missing {c.angle_metal_compat_dylib_path}")
        for variant in ("RELEASE", "DEBUG"):
            c.kext_variant = variant
            self.assertTrue(c.anglemetalfixup_path.is_file(), f"Missing {c.anglemetalfixup_path}")
            with zipfile.ZipFile(c.anglemetalfixup_path) as zf:
                names = set(zf.namelist())
                self.assertIn("AngleMetalFixup.kext/Contents/Info.plist", names)
                self.assertIn("AngleMetalFixup.kext/Contents/MacOS/AngleMetalFixup", names)
                macho = zf.read("AngleMetalFixup.kext/Contents/MacOS/AngleMetalFixup")
                self.assertIn(b"bridge-model", macho)
                self.assertIn(b"Mac-937A206F2EE63C01", macho)
                self.assertIn(b"MacBookPro15,1", macho)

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

            self.assertEqual(c.airport_atheros_tahoe_version, "1.0.3")
            self.assertEqual(c.io80211elcap_version, "2.0.2")
            self.assertTrue(c.airport_atheros_tahoe_path.is_file())
            self.assertTrue(c.io80211elcap_path.is_file())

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
        peg0_path = "PciRoot(0x0)/Pci(0x1,0x0)"
        br00_path = f"{peg0_path}/Pci(0x0,0x0)"
        br13_path = f"{br00_path}/Pci(0x1,0x0)"
        xhc1_path = f"{br13_path}/Pci(0x0,0x0)"

        with tempfile.TemporaryDirectory() as tmp:
            c, config = _setup_temp_build_tree(tmp)
            c.custom_model = "MacPro6,1"
            c.computer = types.SimpleNamespace(
                internal_keyboard_type="",
                trackpad_type="",
                pcie_webcam=False,
            )
            config["DeviceProperties"]["Add"][br00_path] = {"existing-prop": b"\xbb"}
            config["DeviceProperties"]["Add"][xhc1_path] = {"custom-prop": b"\xaa"}
            config["NVRAM"]["Add"]["7C436110-AB2A-4BBB-A880-FE41995C9F82"]["boot-args"] = "keepsyms=1"

            misc.BuildMiscellaneous("MacPro6,1", c, config)

            # DeviceProperties across PEG0@1 -> BR00@0 -> BR13@1 -> XHC1@0 preserve existing keys
            self.assertEqual(config["DeviceProperties"]["Add"][peg0_path], {"pci-aspm-default": b"\x00\x00\x00\x00"})
            self.assertEqual(
                config["DeviceProperties"]["Add"][br00_path],
                {
                    "existing-prop": b"\xbb",
                    "pci-aspm-default": b"\x00\x00\x00\x00",
                },
            )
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
                self.assertNotIn(peg0_path, config2["DeviceProperties"]["Add"])
                self.assertNotIn(br00_path, config2["DeviceProperties"]["Add"])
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

            self.assertEqual(c.patcher_support_pkg_version, "0.0.7")
            self.assertEqual(c.t1_key_store_tahoe_version, "1.3.0")
            self.assertEqual(c.legacy_wifi_compat_version, "1.0.1")
            self.assertEqual(c.ioskywalk_version, "1.2.1")
            self.assertEqual(c.io80211legacy_version, "1.0.1")
            self.assertEqual(c.airport_brcmnic_tahoe_version, "1.0.1")
            self.assertEqual(c.airport_atheros_tahoe_version, "1.0.3")
            self.assertEqual(c.io80211elcap_version, "2.0.2")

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
            self.assertTrue((c.kexts_path / "LegacyWiFiCompat-v1.0.1.zip").is_file())
            self.assertTrue((c.kexts_path / "AppleKeyStore-Tahoe-v1.3.0.zip").is_file())

    def test_legacy_wifi_compat_payload_sets_loaded_flag_and_version_parity(self):
        import struct
        import zipfile

        c = constants.Constants()
        zip_path = c.legacy_wifi_compat_path
        self.assertTrue(zip_path.is_file(), f"Missing payload: {zip_path}")

        with zipfile.ZipFile(zip_path) as zf:
            names = zf.namelist()
            self.assertTrue(all(n.startswith("LegacyWiFiCompat.kext/") for n in names), names)
            self.assertFalse(any("__MACOSX" in n or n.endswith(".DS_Store") for n in names), names)
            exec_info = zf.getinfo("LegacyWiFiCompat.kext/Contents/MacOS/LegacyWiFiCompat")
            self.assertEqual((exec_info.external_attr >> 16) & 0o777, 0o755)

            info_plist = plistlib.loads(zf.read("LegacyWiFiCompat.kext/Contents/Info.plist"))
            self.assertEqual(info_plist["CFBundleShortVersionString"], c.legacy_wifi_compat_version)
            self.assertEqual(info_plist["CFBundleVersion"], c.legacy_wifi_compat_version)

            macho = zf.read("LegacyWiFiCompat.kext/Contents/MacOS/LegacyWiFiCompat")

            if sys.platform == "darwin":
                with tempfile.TemporaryDirectory() as tmp:
                    zf.extractall(tmp)
                    kext_dir = Path(tmp) / "LegacyWiFiCompat.kext"
                    proc = subprocess.run(
                        ["codesign", "--verify", "--deep", "--strict", str(kext_dir)],
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        text=True,
                    )
                    self.assertEqual(proc.returncode, 0, proc.stdout)

        magic, _cpu, _sub, _ft, ncmds, _sizeofcmds, _flags, _res = struct.unpack_from("<IIIIIIII", macho, 0)
        self.assertEqual(magic, 0xFEEDFACF)

        segments = []
        symtab = None
        off = 32
        for _ in range(ncmds):
            cmd, cmdsize = struct.unpack_from("<II", macho, off)
            if cmd == 0x19:  # LC_SEGMENT_64
                vmaddr, _vmsize, fileoff, filesize = struct.unpack_from("<QQQQ", macho, off + 24)
                segments.append((vmaddr, fileoff, filesize))
            elif cmd == 0x2:  # LC_SYMTAB
                symtab = struct.unpack_from("<IIII", macho, off + 8)
            off += cmdsize
        self.assertIsNotNone(symtab)

        symoff, nsyms, stroff, _strsize = symtab
        symbols = {}
        for i in range(nsyms):
            n_strx, _n_type, _n_sect, _n_desc, n_value = struct.unpack_from("<IBBHQ", macho, symoff + i * 16)
            end = macho.index(b"\x00", stroff + n_strx)
            name = macho[stroff + n_strx : end].decode("ascii", errors="ignore")
            if name in ("__ZN12_GLOBAL__N_16familyE", "_kmod_info", "_LegacyWiFiCompat_config"):
                symbols[name] = n_value

        def vm_to_file(addr: int) -> int:
            for vmaddr, fileoff, filesize in segments:
                if vmaddr <= addr < vmaddr + filesize:
                    return fileoff + (addr - vmaddr)
            self.fail(f"Address 0x{addr:x} not mapped in any Mach-O segment")

        # KernelPatcher::KextInfo::sys[] starts at +0x18: [Loaded, Reloadable, Disabled, FSOnly, FSFallback, Reserved]
        family_off = vm_to_file(symbols["__ZN12_GLOBAL__N_16familyE"])
        sys_flags = macho[family_off + 0x18 : family_off + 0x1D]
        self.assertEqual(sys_flags[0], 1, "family.sys[Loaded] must be 1 so Lilu patches IO80211FamilyLegacy when waitingForAlreadyLoadedKexts is set")
        self.assertEqual(sys_flags[2], 0, "family.sys[Disabled] must remain 0")
        self.assertEqual(sys_flags[3], 0, "family.sys[FSOnly] must remain 0 for OpenCore-injected kexts")
        self.assertEqual(sys_flags[4], 0, "family.sys[FSFallback] must remain 0 for OpenCore-injected kexts")

        # kmod_info_t.version starts at +0x50
        kmod_off = vm_to_file(symbols["_kmod_info"])
        kmod_ver = macho[kmod_off + 0x50 : kmod_off + 0x90].split(b"\x00", 1)[0].decode("ascii")
        self.assertEqual(kmod_ver, c.legacy_wifi_compat_version)

        # PluginConfiguration.version (Lilu parseModuleVersion: major*100 + minor*10 + patch) at +0x08
        cfg_off = vm_to_file(symbols["_LegacyWiFiCompat_config"])
        cfg_ver = struct.unpack_from("<I", macho, cfg_off + 0x08)[0]
        major, minor, patch = (int(p) for p in c.legacy_wifi_compat_version.split("."))
        self.assertEqual(cfg_ver, major * 100 + minor * 10 + patch)

    def test_bundled_lilu_payload_contains_activation_race_fix(self):
        import plistlib
        import struct

        c = constants.Constants()
        for variant in ("RELEASE", "DEBUG"):
            c.kext_variant = variant
            lilu_zip = c.lilu_path
            self.assertTrue(lilu_zip.is_file(), f"Missing bundled Lilu payload: {lilu_zip}")
            with zipfile.ZipFile(lilu_zip) as zf:
                names = zf.namelist()
                self.assertTrue(all(n.startswith("Lilu.kext/") for n in names), names)
                self.assertFalse(any(".dSYM" in n or "__MACOSX" in n for n in names), names)
                exec_info = zf.getinfo("Lilu.kext/Contents/MacOS/Lilu")
                self.assertEqual((exec_info.external_attr >> 16) & 0o777, 0o755)
                info_plist = plistlib.loads(zf.read("Lilu.kext/Contents/Info.plist"))
                self.assertEqual(info_plist["CFBundleIdentifier"], "as.vit9696.Lilu")
                self.assertEqual(info_plist["CFBundleVersion"], "1.7.3")
                macho = zf.read("Lilu.kext/Contents/MacOS/Lilu")

            # Verify valid x86_64 MH_KEXT_BUNDLE (or fat containing x86_64) carrying
            # the seq_cst fence (`lock orl $0, (%rsp)` = f0 83 0c 24 00) used by the
            # KernelPatcher::activate / onOSKextSaveLoadedKextPanicList synchronization fix.
            magic = struct.unpack_from("<I", macho, 0)[0]
            self.assertIn(magic, (0xFEEDFACF, 0xBEBAFECA), f"Unexpected Mach-O magic 0x{magic:x} in {lilu_zip.name}")
            self.assertIn(b"\xf0\x83\x0c\x24\x00", macho, f"Missing seq_cst fence in {lilu_zip.name}")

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

        for entry in (
            {
                "CFBundleIdentifier": "org.legacymackexts.CoreTrustAnchor",
                "LoadedAnchors": ["dev.patchcraft.root-ca"],
                "CoreTrustHooked": False,
            },
            {
                "CFBundleIdentifier": "org.legacymackexts.CoreTrustAnchor",
                "LoadedAnchors": ["dev.patchcraft.root-ca"],
            },
            {
                "CFBundleIdentifier": "org.legacymackexts.CoreTrustAnchor",
                "LoadedAnchors": ["dev.patchcraft.root-ca"],
                "CoreTrustHooked": 1,
            },
            {
                "CFBundleIdentifier": "org.legacymackexts.CoreTrustAnchor",
                "LoadedAnchors": ["dev.patchcraft.root-ca"],
                "CoreTrustHooked": "true",
            },
        ):
            fake_unhooked = types.SimpleNamespace(returncode=0, stdout=plistlib.dumps([entry]))
            with mock.patch("opencore_legacy_patcher.support.utilities.subprocess.run", return_value=fake_unhooked):
                self.assertFalse(utilities.check_coretrust_anchor_loaded("dev.patchcraft.root-ca"))

        with mock.patch("opencore_legacy_patcher.support.utilities.subprocess.run", return_value=fake_empty):
            self.assertFalse(utilities.check_coretrust_anchor_loaded("dev.patchcraft.root-ca"))

    def test_wireless_allow_brcm_fixup_opt_out_and_fake_id_safety(self):
        pci_path = "PciRoot(0x0)/Pci(0x1C,0x2)/Pci(0x0,0x0)"

        # Default (allow_brcm_fixup=True) enables AirportBrcmFixup + brcmfx-country on AirportBrcmNIC
        with tempfile.TemporaryDirectory() as tmp:
            c, config = _setup_temp_build_tree(tmp)
            wifi = device_probe.Broadcom(0x14E4, 0x43A0, class_code=0x028000, name="ARPT", pci_path=pci_path)
            wifi.country_code = "IT"
            wifi.chipset = device_probe.Broadcom.Chipsets.AirportBrcmNIC
            c.computer = types.SimpleNamespace(wifi=wifi)
            c.validate = False
            wireless.BuildWirelessNetworking("iMac14,2", c, config)
            brcm = next(k for k in config["Kernel"]["Add"] if k["BundlePath"] == "AirportBrcmFixup.kext")
            self.assertTrue(brcm["Enabled"])
            self.assertEqual(config["DeviceProperties"]["Add"][pci_path]["brcmfx-country"], "IT")

        # Opt-out (allow_brcm_fixup=False) skips AirportBrcmFixup, country override, and -brcmfxwowl while keeping modern Wi-Fi
        with tempfile.TemporaryDirectory() as tmp:
            c, config = _setup_temp_build_tree(tmp)
            wifi = device_probe.Broadcom(0x14E4, 0x43A0, class_code=0x028000, name="ARPT", pci_path=pci_path)
            wifi.country_code = "IT"
            wifi.chipset = device_probe.Broadcom.Chipsets.AirportBrcmNIC
            c.computer = types.SimpleNamespace(wifi=wifi)
            c.validate = False
            c.allow_brcm_fixup = False
            c.enable_wake_on_wlan = True
            wireless.BuildWirelessNetworking("iMac14,2", c, config)
            brcm = next(k for k in config["Kernel"]["Add"] if k["BundlePath"] == "AirportBrcmFixup.kext")
            skywalk = next(k for k in config["Kernel"]["Add"] if k["BundlePath"] == "IOSkywalkFamily.kext")
            self.assertFalse(brcm["Enabled"])
            self.assertTrue(skywalk["Enabled"])
            self.assertNotIn(pci_path, config["DeviceProperties"]["Add"])
            boot_args = config["NVRAM"]["Add"]["7C436110-AB2A-4BBB-A880-FE41995C9F82"]["boot-args"].split()
            self.assertFalse(any(arg.startswith("brcmfx-country=") for arg in boot_args))
            self.assertNotIn("-brcmfxwowl", boot_args)

        # Prebuilt assumption for AirportBrcmNIC also respects allow_brcm_fixup=False
        with tempfile.TemporaryDirectory() as tmp:
            c, config = _setup_temp_build_tree(tmp)
            c.custom_model = "iMac14,2"
            c.allow_brcm_fixup = False
            wireless.BuildWirelessNetworking("iMac14,2", c, config)
            brcm = next(k for k in config["Kernel"]["Add"] if k["BundlePath"] == "AirportBrcmFixup.kext")
            skywalk = next(k for k in config["Kernel"]["Add"] if k["BundlePath"] == "IOSkywalkFamily.kext")
            self.assertFalse(brcm["Enabled"])
            self.assertTrue(skywalk["Enabled"])

        # AirPortBrcm4360 fake-ID cards MUST retain AirportBrcmFixup + injector even if allow_brcm_fixup=False
        with tempfile.TemporaryDirectory() as tmp:
            c, config = _setup_temp_build_tree(tmp)
            wifi = device_probe.Broadcom(0x14E4, 0x4331, class_code=0x028000, name="ARPT", pci_path=pci_path)
            wifi.country_code = "IT"
            wifi.chipset = device_probe.Broadcom.Chipsets.AirPortBrcm4360
            c.computer = types.SimpleNamespace(wifi=wifi)
            c.validate = False
            c.allow_brcm_fixup = False
            wireless.BuildWirelessNetworking("iMac12,1", c, config)
            brcm = next(k for k in config["Kernel"]["Add"] if k["BundlePath"] == "AirportBrcmFixup.kext")
            inj = next(
                k for k in config["Kernel"]["Add"]
                if k["BundlePath"] == "AirportBrcmFixup.kext/Contents/PlugIns/AirPortBrcmNIC_Injector.kext"
            )
            self.assertTrue(brcm["Enabled"])
            self.assertTrue(inj["Enabled"])

    def test_wired_allow_i210_ethernet_toggle(self):
        # Default enables CatalinaIntelI210Ethernet with MinKernel 23.0.0 on iMac14,2
        with tempfile.TemporaryDirectory() as tmp:
            c, config = _setup_temp_build_tree(tmp)
            c.custom_model = "iMac14,2"
            wired.BuildWiredNetworking("iMac14,2", c, config)
            i210 = next(k for k in config["Kernel"]["Add"] if k["BundlePath"] == "CatalinaIntelI210Ethernet.kext")
            self.assertTrue(i210["Enabled"])
            self.assertEqual(i210["MinKernel"], "23.0.0")

        # Opt-out skips CatalinaIntelI210Ethernet on both iMac14,2 and hardware-detected pre-Ivy Bridge I210
        with tempfile.TemporaryDirectory() as tmp:
            c, config = _setup_temp_build_tree(tmp)
            c.custom_model = "iMac14,2"
            c.allow_i210_ethernet = False
            wired.BuildWiredNetworking("iMac14,2", c, config)
            i210 = next(k for k in config["Kernel"]["Add"] if k["BundlePath"] == "CatalinaIntelI210Ethernet.kext")
            self.assertFalse(i210["Enabled"])

        with tempfile.TemporaryDirectory() as tmp:
            c, config = _setup_temp_build_tree(tmp)
            nic = device_probe.IntelEthernet(0x8086, 0x1533, class_code=0x020000)
            nic.chipset = device_probe.IntelEthernet.Chipsets.AppleIntelI210Ethernet
            c.computer = types.SimpleNamespace(ethernet=[nic])
            c.allow_i210_ethernet = False
            wired.BuildWiredNetworking("MacPro5,1", c, config)
            i210 = next(k for k in config["Kernel"]["Add"] if k["BundlePath"] == "CatalinaIntelI210Ethernet.kext")
            self.assertFalse(i210["Enabled"])

    def test_misc_minimal_logging_and_debug_precedence(self):
        def _run_debug(minimal_logging=False, opencore_debug=False, kext_debug=False):
            with tempfile.TemporaryDirectory() as tmp:
                c, config = _setup_temp_build_tree(tmp)
                c.minimal_logging = minimal_logging
                c.opencore_debug = opencore_debug
                c.kext_debug = kext_debug
                obj = misc.BuildMiscellaneous.__new__(misc.BuildMiscellaneous)
                obj.model = "iMac14,2"
                obj.constants = c
                obj.config = config
                obj._debug_handling()
                return config

        # Default keeps AppleDebug/ApplePanic/Target=3 and keepsyms=1
        cfg_default = _run_debug()
        self.assertTrue(cfg_default["Misc"]["Debug"]["AppleDebug"])
        self.assertTrue(cfg_default["Misc"]["Debug"]["ApplePanic"])
        self.assertEqual(cfg_default["Misc"]["Debug"]["Target"], 3)
        self.assertIn("keepsyms=1", cfg_default["NVRAM"]["Add"]["7C436110-AB2A-4BBB-A880-FE41995C9F82"]["boot-args"].split())

        # Minimal logging disables baseline debug flags and keepsyms=1 while retaining debug=0x100
        cfg_min = _run_debug(minimal_logging=True)
        self.assertFalse(cfg_min["Misc"]["Debug"]["AppleDebug"])
        self.assertFalse(cfg_min["Misc"]["Debug"]["ApplePanic"])
        self.assertEqual(cfg_min["Misc"]["Debug"]["Target"], 0)
        args_min = cfg_min["NVRAM"]["Add"]["7C436110-AB2A-4BBB-A880-FE41995C9F82"]["boot-args"].split()
        self.assertNotIn("keepsyms=1", args_min)
        self.assertIn("debug=0x100", args_min)

        # Explicit opencore_debug / kext_debug still take precedence over minimal_logging
        cfg_oc = _run_debug(minimal_logging=True, opencore_debug=True)
        self.assertTrue(cfg_oc["Misc"]["Debug"]["AppleDebug"])
        self.assertTrue(cfg_oc["Misc"]["Debug"]["ApplePanic"])
        self.assertEqual(cfg_oc["Misc"]["Debug"]["Target"], 0x43)

        cfg_kext = _run_debug(minimal_logging=True, kext_debug=True)
        args_kext = cfg_kext["NVRAM"]["Add"]["7C436110-AB2A-4BBB-A880-FE41995C9F82"]["boot-args"].split()
        self.assertIn("keepsyms=1", args_kext)
        self.assertIn("-liludbgall", args_kext)

    def test_settings_toggles_defaults_cli_and_resettable(self):
        from opencore_legacy_patcher.support import arguments, defaults
        try:
            from tests._linux_stubs import install_wx_stubs_if_needed
        except ModuleNotFoundError:
            from _linux_stubs import install_wx_stubs_if_needed
        install_wx_stubs_if_needed()
        from opencore_legacy_patcher.wx_gui import gui_settings

        for attr in ("minimal_logging", "allow_brcm_fixup", "allow_i210_ethernet"):
            self.assertIn(attr, gui_settings.SettingsPanel._RESETTABLE_CONSTANTS)

        # GenerateDefaults resets all 3 and restores persisted GUI:* settings
        with tempfile.TemporaryDirectory() as tmp:
            plist_path = Path(tmp) / "settings.plist"
            plistlib.dump(
                {
                    "GUI:minimal_logging": True,
                    "GUI:allow_brcm_fixup": False,
                    "GUI:allow_i210_ethernet": False,
                },
                plist_path.open("wb"),
            )
            c = constants.Constants()
            c.minimal_logging = True
            c.allow_brcm_fixup = False
            c.allow_i210_ethernet = False
            c.computer = types.SimpleNamespace(
                real_model="iMac14,2",
                gpus=[],
                cpu=types.SimpleNamespace(leafs=["SSE4.2", "AVX2"]),
                wifi=None,
                ethernet=[],
                usb_controllers=[],
                storage=[],
                firmware_vendor="Apple",
                opencore_version="",
                oclp_version="",
                oclp_sys_signed=True,
                rosetta_active=False,
                third_party_sata_ssd=False,
                internal_keyboard_type="",
            )
            with mock.patch("opencore_legacy_patcher.support.global_settings.GlobalEnviromentSettings") as mock_ges:
                mock_ges.return_value.global_settings_plist = plist_path
                defaults.GenerateDefaults("iMac14,2", True, c, ignore_settings_file=True)
                self.assertFalse(c.minimal_logging)
                self.assertTrue(c.allow_brcm_fixup)
                self.assertTrue(c.allow_i210_ethernet)

                defaults.GenerateDefaults("iMac14,2", True, c, ignore_settings_file=False)
                self.assertTrue(c.minimal_logging)
                self.assertFalse(c.allow_brcm_fixup)
                self.assertFalse(c.allow_i210_ethernet)

        # CLI flags wire cleanly into BuildOpenCore
        c_cli = constants.Constants()
        c_cli.computer = types.SimpleNamespace(real_model="iMac14,2")
        parsed = types.SimpleNamespace(
            validate=False, ocpbp=False, target_vol=None, unpatch_target_vol=None,
            sync_esp=False, offline_assets_dir=None, build=True, patch_sys_vol=False,
            unpatch_sys_vol=False, prepare_for_update=False, cache_os=False, auto_patch=False,
            model="iMac14,2", verbose=False, debug_oc=False, debug_kext=False,
            minimal_logging=True, hide_picker=False, disable_sip=False, disable_smb=False,
            vault=False, firewire=False, nvme=False, wlan=False,
            no_brcm_fixup=True, no_i210_ethernet=True, disable_tb=False, force_surplus=False,
            moderate_smbios=False, smbios_spoof=None, support_all=False,
        )
        with (
            mock.patch("opencore_legacy_patcher.support.arguments.defaults.GenerateDefaults"),
            mock.patch("opencore_legacy_patcher.support.arguments.build.BuildOpenCore") as mock_build,
        ):
            arguments.arguments(c_cli, parsed_args=parsed)
        mock_build.assert_called_once()
        self.assertTrue(c_cli.minimal_logging)
        self.assertFalse(c_cli.allow_brcm_fixup)
        self.assertFalse(c_cli.allow_i210_ethernet)

    def test_full_imac142_build_with_opt_out_toggles_passes_ocvalidate(self):
        from opencore_legacy_patcher.efi_builder import build

        with tempfile.TemporaryDirectory() as tmp:
            c = constants.Constants()
            c.current_path = Path(tmp)
            c.custom_model = "iMac14,2"
            c.validate = True
            c.allow_brcm_fixup = False
            c.allow_i210_ethernet = False
            c.minimal_logging = True
            c.serial_settings = "Minimal"
            c.computer = types.SimpleNamespace(
                real_model="iMac14,2",
                gpus=[],
                wifi=None,
                ethernet=[],
                storage=[],
                usb_controllers=[],
            )
            with mock.patch("opencore_legacy_patcher.efi_builder.build.utilities.cls"):
                build.BuildOpenCore("iMac14,2", c)
            config = plistlib.loads(c.plist_path.read_bytes())

            kext_bundles = {k["BundlePath"] for k in config["Kernel"]["Add"]}
            self.assertNotIn("AirportBrcmFixup.kext", kext_bundles)
            self.assertNotIn("CatalinaIntelI210Ethernet.kext", kext_bundles)
            self.assertFalse((c.kexts_path / "AirportBrcmFixup.kext").exists())
            self.assertFalse((c.kexts_path / "CatalinaIntelI210Ethernet.kext").exists())
            self.assertFalse(config["Misc"]["Debug"]["AppleDebug"])
            self.assertFalse(config["Misc"]["Debug"]["ApplePanic"])
            self.assertEqual(config["Misc"]["Debug"]["Target"], 0)
            boot_args = config["NVRAM"]["Add"]["7C436110-AB2A-4BBB-A880-FE41995C9F82"]["boot-args"].split()
            self.assertNotIn("keepsyms=1", boot_args)
            self.assertIn("debug=0x100", boot_args)

            if sys.platform == "darwin" and c.ocvalidate_path.exists():
                proc = subprocess.run(
                    [str(c.ocvalidate_path), str(c.plist_path)],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                )
                self.assertEqual(proc.returncode, 0, proc.stdout)

    def test_t1_and_t2_macs_preserve_native_datahub_across_spoof_modes(self):
        from opencore_legacy_patcher.datasets import model_array
        from opencore_legacy_patcher.efi_builder import build, smbios

        template = plistlib.loads(constants.Constants().plist_template.read_bytes())
        fake_macserial = mock.MagicMock(stdout=b"C02TEST00001 | C0200000000TEST01\n")

        def run_smbios(model, level, sn="", mlb=""):
            with tempfile.TemporaryDirectory() as tmp:
                c = constants.Constants()
                c.current_path = Path(tmp)
                c.kexts_path.mkdir(parents=True, exist_ok=True)
                for src_dir, dst_dir in (
                    ("AppleGraphicsPowerManagement", c.agpm_contents_folder),
                    ("AppleGraphicsDevicePolicy", c.agdp_contents_folder),
                    ("AppleMuxControl", c.amc_contents_folder),
                ):
                    dst = Path(dst_dir)
                    dst.mkdir(parents=True, exist_ok=True)
                    shutil.copy(Path(c.plist_folder_path) / src_dir / "Info.plist", dst / "Info.plist")
                c.custom_model = model
                c.allow_oc_everywhere = model in model_array.T2Macs
                c.serial_settings = level
                c.custom_serial_number = sn
                c.custom_board_serial_number = mlb
                c.disallow_cpufriend = True
                c.computer = types.SimpleNamespace(real_model=model)
                config = copy.deepcopy(template)
                with mock.patch("opencore_legacy_patcher.efi_builder.smbios.subprocess.run", return_value=fake_macserial):
                    b = smbios.BuildSMBIOS(model, c, config)
                    b.set_smbios()
                return config

        spoof_cases = (
            ("None", "", "", False),
            ("None", "C02CUSTOM001", "C0200000000CUSTOM", True),
            ("Minimal", "", "", True),
            ("Moderate", "", "", True),
            ("Advanced", "", "", True),
        )
        for model in (*model_array.T1Macs, *model_array.T2Macs):
            for level, sn, mlb, expect_update in spoof_cases:
                with self.subTest(model=model, level=level, custom_sn=bool(sn)):
                    config = run_smbios(model, level, sn, mlb)
                    self.assertFalse(config["UEFI"]["ProtocolOverrides"]["DataHub"])
                    self.assertEqual(config["PlatformInfo"]["UpdateDataHub"], expect_update)

        for model in ("MacBookPro13,1", "MacBookPro14,1", "iMac14,2", "MacPro6,1"):
            for level, sn, mlb, expect_override in (
                ("None", "", "", False),
                ("Minimal", "", "", False),
                ("None", "C02CUSTOM001", "C0200000000CUSTOM", True),
                ("Moderate", "", "", True),
                ("Advanced", "", "", True),
            ):
                with self.subTest(model=model, level=level, custom_sn=bool(sn)):
                    config = run_smbios(model, level, sn, mlb)
                    self.assertEqual(config["UEFI"]["ProtocolOverrides"]["DataHub"], expect_override)

        with tempfile.TemporaryDirectory() as tmp:
            c = constants.Constants()
            c.current_path = Path(tmp)
            c.custom_model = "MacBookPro14,3"
            c.serial_settings = "Moderate"
            c.validate = True
            c.computer = types.SimpleNamespace(
                real_model="MacBookPro14,3",
                gpus=[],
                wifi=None,
                ethernet=[],
                storage=[],
                usb_controllers=[],
            )
            with mock.patch("opencore_legacy_patcher.efi_builder.build.utilities.cls"):
                build.BuildOpenCore("MacBookPro14,3", c)
            config = plistlib.loads(c.plist_path.read_bytes())
            self.assertFalse(config["UEFI"]["ProtocolOverrides"]["DataHub"])
            self.assertTrue(config["PlatformInfo"]["UpdateDataHub"])
            if sys.platform == "darwin" and c.ocvalidate_path.exists():
                proc = subprocess.run(
                    [str(c.ocvalidate_path), str(c.plist_path)],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                )
                self.assertEqual(proc.returncode, 0, proc.stdout)


if __name__ == "__main__":
    unittest.main()
