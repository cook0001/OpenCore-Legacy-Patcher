import importlib.util
import io
import json
import os
import plistlib
import subprocess
import sys
import tempfile
import unittest
import zipfile
from contextlib import redirect_stdout
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
COLLECTOR_SCRIPT = REPO_ROOT / "tools/diagnostics/Collect-OCLP-Diagnostics.command"
TRIAGE_SCRIPT = REPO_ROOT / "tools/diagnostics/triage_bundle.py"


def _load_triage_module():
    spec = importlib.util.spec_from_file_location("triage_bundle", TRIAGE_SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def _build_synthetic_bundle(root: Path, include_leaks: bool = False) -> Path:
    bundle_dir = root / "oclp-diag-MacPro6,1-20261129-120000"
    (bundle_dir / "hardware").mkdir(parents=True)
    (bundle_dir / "system").mkdir(parents=True)
    (bundle_dir / "oclp/logs").mkdir(parents=True)
    (bundle_dir / "efi/esp_disk0s1").mkdir(parents=True)
    (bundle_dir / "logs/diagnostic_reports").mkdir(parents=True)
    (bundle_dir / "logs/unified_filtered").mkdir(parents=True)
    (bundle_dir / "logs/unified_full").mkdir(parents=True)
    (bundle_dir / "offline_target/oclp_logs").mkdir(parents=True)
    (bundle_dir / "offline_target/diagnostic_reports").mkdir(parents=True)
    (bundle_dir / "screenshots").mkdir(parents=True)

    manifest = {
        "schema_version": 1,
        "collector_version": "1.0.0",
        "captured_utc": "2026-11-29T18:00:00Z",
        "bundle_name": bundle_dir.name,
        "environment": {
            "is_recovery": False,
            "has_gui": True,
            "elevated": True,
            "elevation_method": "osascript",
        },
        "host": {
            "real_model": "MacPro6,1",
            "reported_model": "MacPro6,1",
            "build_model": "MacPro6,1",
            "macos_version": "26.1",
            "macos_build": "25B123",
            "xnu_release": "25.1.0",
            "oclp_nvram_version": "3.0.0",
            "opencore_nvram_version": "REL-104-2026-01-01",
            "root_patch_status": "3.0.0 (2026-11-28)",
        },
        "issue": {
            "stage": "Graphics / Metal / OpenCL / Video acceleration",
            "note": "WindowServer resets after sleep",
        },
        "counts": {
            "efi_trees": 1,
            "opencore_logs": 1,
            "patcher_logs": 1,
            "diagnostic_reports": 1,
            "var_logs": 1,
            "screenshots_captured": 1,
            "images_attached": 0,
        },
        "warnings": [],
    }
    (bundle_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    (bundle_dir / "SUMMARY.md").write_text("# OCLP Diagnostic Bundle Summary\n", encoding="utf-8")

    (bundle_dir / "hardware/hardware_summary.txt").write_text(
        "CPU:                 Intel Xeon E5-1680 v2 (16 logical cores)\n"
        "Memory:              64 GB\n",
        encoding="utf-8",
    )
    sp_text = (
        "Graphics/Displays:\n\n"
        "    AMD FirePro D700:\n\n"
        "      Chipset Model: AMD FirePro D700\n"
        "      VRAM (Total): 6 GB\n"
        "      Vendor: AMD (0x1002)\n"
        "      Device ID: 0x6798\n"
        "      Metal Support: Metal 2\n"
    )
    if include_leaks:
        sp_text += "\n      Serial Number (system): C02TESTSERIAL9\n      Hardware UUID: 11111111-2222-3333-4444-555555555555\n"
    (bundle_dir / "hardware/system_profiler.txt").write_text(sp_text, encoding="utf-8")

    pci_tree = [
        {
            "IORegistryEntryName": "GFX0",
            "vendor-id": (0x1002).to_bytes(4, "little"),
            "device-id": (0x6798).to_bytes(4, "little"),
            "class-code": (0x030000).to_bytes(4, "little"),
            "IOName": "display",
        },
        {
            "IORegistryEntryName": "ARPT",
            "vendor-id": (0x14E4).to_bytes(4, "little"),
            "device-id": (0x43A0).to_bytes(4, "little"),
            "class-code": (0x028000).to_bytes(4, "little"),
            "IOName": "pci14e4,43a0",
        },
    ]
    (bundle_dir / "hardware/ioreg_pci.plist").write_bytes(plistlib.dumps(pci_tree))

    (bundle_dir / "system/os_and_security.txt").write_text(
        "System Integrity Protection status: disabled.\n"
        "Authenticated Root status: disabled\n"
        "FileVault is Off.\n"
        "boot-args:         keepsyms=1 debug=0x100 -lilubetaall\n"
        "csr-active-config: 03080000\n",
        encoding="utf-8",
    )
    (bundle_dir / "system/dmesg.txt").write_text(
        "GPU Reset detected on AMD FirePro D700\n",
        encoding="utf-8",
    )

    root_manifest = {
        "OpenCore Legacy Patcher": "3.0.0",
        "Time Patched": "2026-11-28 10:00:00",
        "AMD Legacy GCN": True,
        "Modern Wireless": True,
    }
    (bundle_dir / "oclp/root_patch_manifest.plist").write_bytes(plistlib.dumps(root_manifest))
    (bundle_dir / "oclp/oclp_state.txt").write_text(
        "=== /Library/Developer/KDKs ===\n"
        "drwxr-xr-x 3 root wheel 96 Nov 28 10:00 KDK_26.1_25B123.kdk\n"
        "=== /Library/Application Support/Dortania ===\n",
        encoding="utf-8",
    )
    oclp_log = "INFO Starting patch\nERROR Failed to load metallib\n"
    if include_leaks:
        oclp_log += "Path: /Users/alice/Desktop/secret.txt user alice@personal.org\n"
    (bundle_dir / "oclp/logs/OpenCore-Patcher_3.0.0.log").write_text(oclp_log, encoding="utf-8")

    cfg = {
        "PlatformInfo": {
            "Generic": {
                "SystemProductName": "MacPro6,1",
            }
        },
        "Misc": {"Security": {"SecureBootModel": "Disabled"}},
        "NVRAM": {
            "Add": {
                "7C436110-AB2A-4BBB-A880-FE41995C9F82": {
                    "boot-args": "keepsyms=1 debug=0x100",
                    "csr-active-config": b"\x03\x08\x00\x00",
                }
            }
        },
        "Kernel": {
            "Add": [
                {"BundlePath": "Lilu.kext", "Enabled": True},
                {"BundlePath": "WhateverGreen.kext", "Enabled": True},
                {"BundlePath": "Disabled.kext", "Enabled": False},
            ]
        },
        "ACPI": {
            "Add": [
                {"Path": "SSDT-PCI.aml", "Enabled": True},
            ]
        },
    }
    if include_leaks:
        cfg["PlatformInfo"]["Generic"]["SystemSerialNumber"] = "C02LEAKED123"
    (bundle_dir / "efi/esp_disk0s1/config.plist").write_bytes(plistlib.dumps(cfg))
    (bundle_dir / "efi/esp_disk0s1/opencore-2026-11-29.txt").write_text(
        "00:000 00:000 OC: Booting OpenCore\n"
        "00:120 00:010 OC: Failure loading kext Test.kext - Not Found\n",
        encoding="utf-8",
    )

    (bundle_dir / "logs/diagnostic_reports/kernel-2026-11-29.panic").write_text(
        '{"procName":"kernel","bug_type":"210"}\n'
        'panic(cpu 2 caller 0xffffff8000123456): AMDRadeonX4000 watchdog timeout\n',
        encoding="utf-8",
    )
    (bundle_dir / "logs/unified_filtered/graphics_and_metal.log").write_text(
        "2026-11-29 12:00:01 WindowServer fault during Metal swap\n",
        encoding="utf-8",
    )
    (bundle_dir / "logs/unified_full/unified_boot_full.log").write_text(
        "2026-11-29 12:00:02 full unified log sentinel UNIQUE_NEEDLE_42\n",
        encoding="utf-8",
    )
    (bundle_dir / "offline_target/target_info.txt").write_text("Target System Root: /Volumes/TestOS\n", encoding="utf-8")
    (bundle_dir / "offline_target/oclp_logs/OpenCore-Patcher_offline.log").write_text("INFO offline log\n", encoding="utf-8")
    (bundle_dir / "screenshots/screen_display_1.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 2048)

    return bundle_dir


class TestTriageBundleCLI(unittest.TestCase):
    def setUp(self) -> None:
        self.triage = _load_triage_module()

    def test_triage_single_zip_and_json_output(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            bundle_dir = _build_synthetic_bundle(td_path)
            zip_path = td_path / f"{bundle_dir.name}.zip"
            with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
                for p in bundle_dir.rglob("*"):
                    if p.is_file():
                        zf.write(p, p.relative_to(td_path))

            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = self.triage.main([str(zip_path), "--json"])
            self.assertEqual(rc, 0)
            report = json.loads(buf.getvalue())
            self.assertEqual(report["manifest"]["host"]["real_model"], "MacPro6,1")
            self.assertEqual(report["root_patches"]["applied_patchsets"], ["AMD Legacy GCN", "Modern Wireless"])
            self.assertEqual(report["kdks"], ["KDK_26.1_25B123.kdk"])
            self.assertEqual(len(report["hardware"]["gpus"]), 1)
            self.assertEqual(report["hardware"]["gpus"][0]["chipset"], "AMD FirePro D700")
            self.assertEqual(len(report["efis"]), 1)
            self.assertEqual(report["efis"][0]["enabled_kexts"], ["Lilu.kext", "WhateverGreen.kext"])
            self.assertEqual(len(report["diagnostic_reports"]), 1)
            self.assertIn("watchdog timeout", report["diagnostic_reports"][0]["summary"])
            self.assertEqual(len(report["screenshots"]), 1)

            # Text output renders cleanly without crashing
            text_out = self.triage.render_text_report(report)
            self.assertIn("MacPro6,1", text_out)
            self.assertIn("AMD FirePro D700", text_out)
            self.assertIn("WindowServer resets after sleep", text_out)

    def test_triage_merges_split_zips_and_grep_and_extract(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            bundle_dir = _build_synthetic_bundle(td_path)
            part1 = td_path / f"{bundle_dir.name}-part1-core.zip"
            part2 = td_path / f"{bundle_dir.name}-part2-unified-log.zip"

            with zipfile.ZipFile(part1, "w", zipfile.ZIP_DEFLATED) as z1, zipfile.ZipFile(
                part2, "w", zipfile.ZIP_DEFLATED
            ) as z2:
                for p in bundle_dir.rglob("*"):
                    if not p.is_file():
                        continue
                    rel = p.relative_to(td_path)
                    if "unified_full" in rel.parts:
                        z2.write(p, rel)
                    else:
                        z1.write(p, rel)
                        if rel.name in ("SUMMARY.md", "manifest.json"):
                            z2.write(p, rel)

            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = self.triage.main([str(part1), str(part2), "--grep", "UNIQUE_NEEDLE_42"])
            self.assertEqual(rc, 0)
            self.assertIn("unified_boot_full.log", buf.getvalue())

            extract_dir = td_path / "merged"
            with redirect_stdout(io.StringIO()):
                rc = self.triage.main([str(part1), str(part2), "--extract", str(extract_dir)])
            self.assertEqual(rc, 0)
            self.assertTrue((extract_dir / bundle_dir.name / "logs/unified_full/unified_boot_full.log").is_file())
            self.assertTrue((extract_dir / bundle_dir.name / "efi/esp_disk0s1/config.plist").is_file())

    def test_redaction_audit_passes_clean_and_flags_leaks(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            clean_dir = _build_synthetic_bundle(td_path / "clean", include_leaks=False)
            leaky_dir = _build_synthetic_bundle(td_path / "leaky", include_leaks=True)

            with self.triage.BundleReader([clean_dir]) as clean_bundle:
                self.assertEqual(self.triage.audit_redaction(clean_bundle), [])

            with self.triage.BundleReader([leaky_dir]) as leaky_bundle:
                findings = self.triage.audit_redaction(leaky_bundle)
                rules = {f["rule"] for f in findings}
                self.assertIn("config_plist_key", rules)
                self.assertIn("serial_number", rules)
                self.assertIn("hardware_uuid", rules)
                self.assertIn("email", rules)
                self.assertIn("user_home_path", rules)


@unittest.skipUnless(sys.platform == "darwin", "Collector script tests require macOS zsh and system utilities")
class TestCollectorScriptMacOS(unittest.TestCase):
    def setUp(self) -> None:
        self.triage = _load_triage_module()

    def test_zsh_syntax_valid(self) -> None:
        res = subprocess.run(["/bin/zsh", "-n", str(COLLECTOR_SCRIPT)], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, msg=res.stderr)

    def test_end_to_end_collector_offline_efi_attach_and_redaction(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            out_dir = td_path / "out"
            out_dir.mkdir()

            # Synthetic EFI with sensitive SMBIOS + NVRAM secrets + OpenCore log
            mock_efi = td_path / "mock_efi"
            (mock_efi / "EFI/OC/Kexts/Lilu.kext/Contents").mkdir(parents=True)
            (mock_efi / "EFI/OC/ACPI").mkdir(parents=True)
            (mock_efi / "EFI/OC/Drivers").mkdir(parents=True)
            (mock_efi / "EFI/OC/Tools").mkdir(parents=True)
            (mock_efi / "EFI/OC/Kexts/Lilu.kext/Contents/Info.plist").write_bytes(
                plistlib.dumps(
                    {
                        "CFBundleIdentifier": "as.vit9696.Lilu",
                        "CFBundleShortVersionString": "1.7.0",
                    }
                )
            )
            mock_cfg = {
                "PlatformInfo": {
                    "Generic": {
                        "SystemProductName": "MacPro6,1",
                        "SystemSerialNumber": "C02SECRET999",
                        "MLB": "C02SECRETMLB99999",
                        "SystemUUID": "AAAAAAAA-BBBB-CCCC-DDDD-EEEEEEEEEEEE",
                        "ROM": b"\x11\x22\x33\x44\x55\x66",
                    }
                },
                "Misc": {"Security": {"SecureBootModel": "Disabled"}},
                "NVRAM": {
                    "Add": {
                        "4D1FDA02-38C7-4A6A-9CC6-4BCCA8B30102": {
                            "OCLP-Spoofed-SN": "C02SPOOF123",
                            "OCLP-Spoofed-MLB": "C02SPOOFMLB",
                        },
                        "7C436110-AB2A-4BBB-A880-FE41995C9F82": {
                            "boot-args": "-v keepsyms=1",
                            "fmm-mobileme-token-FMM": b"secret-token-bytes",
                        },
                    }
                },
                "Kernel": {"Add": [{"BundlePath": "Lilu.kext", "Enabled": True}]},
            }
            (mock_efi / "EFI/OC/config.plist").write_bytes(plistlib.dumps(mock_cfg))
            (mock_efi / "opencore-2026-11-29-120000.txt").write_text(
                "00:000 OC: Booting from /Users/testvictim/Desktop/EFI\n"
                "00:010 OC: Contact testvictim@example.org MAC aa:bb:cc:dd:ee:ff\n"
                "00:020 OC: Shared settings /Users/Shared/.com.dortania.opencore-legacy-patcher.plist\n",
                encoding="utf-8",
            )

            # Synthetic offline target macOS volume with sensitive data
            mock_target = td_path / "MockMacOS"
            (mock_target / "System/Library/CoreServices").mkdir(parents=True)
            (mock_target / "Users/testvictim/Library/Logs/Dortania").mkdir(parents=True)
            (mock_target / "Library/Logs/DiagnosticReports").mkdir(parents=True)
            (mock_target / "private/var/log").mkdir(parents=True)
            (mock_target / "System/Library/CoreServices/SystemVersion.plist").write_bytes(
                plistlib.dumps({"ProductVersion": "26.1", "ProductBuildVersion": "25B123"})
            )
            (mock_target / "System/Library/CoreServices/OpenCore-Legacy-Patcher.plist").write_bytes(
                plistlib.dumps({"OpenCore Legacy Patcher": "3.0.0", "AMD Legacy GCN": True})
            )
            (mock_target / "Users/testvictim/Library/Logs/Dortania/OpenCore-Patcher_3.0.0.log").write_text(
                "ERROR Failed to mount /Users/testvictim/Downloads/KDK.pkg\n"
                "Serial Number (system): C02VICTIMSERIAL\n"
                "Hardware UUID: 99999999-8888-7777-6666-555555555555\n"
                "Computer Name: Victim's MacBook\n"
                "User Name: Test Victim (testvictim)\n"
                "Current Network Information:\n"
                "          MySecretHomeWiFi:\n"
                "            PHY Mode: 802.11ac\n"
                "            Channel: 36\n"
                "Shared path /Users/Shared/keep_me.plist\n",
                encoding="utf-8",
            )
            (mock_target / "Library/Logs/DiagnosticReports/kernel-mock.panic").write_text(
                "panic(cpu 0 caller 0xffffff80001): Mock kernel panic for testvictim@private.net\n",
                encoding="utf-8",
            )
            (mock_target / "private/var/log/install.log").write_text(
                "Nov 29 12:00:00 installer: SSID=HomeWiFiSecret Passphrase=SuperSecretPassword\n",
                encoding="utf-8",
            )

            # Synthetic panic photo attachment
            mock_photo = td_path / "panic_photo.png"
            mock_photo.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x01" * 128)

            res = subprocess.run(
                [
                    "/bin/zsh",
                    str(COLLECTOR_SCRIPT),
                    "--non-interactive",
                    "--no-sudo",
                    "--no-screenshots",
                    "--no-unified-log",
                    "--no-reveal",
                    "--out",
                    str(out_dir),
                    "--efi",
                    str(mock_efi),
                    "--target",
                    str(mock_target),
                    "--attach",
                    str(mock_photo),
                    "--stage",
                    "Booting macOS (pre-login / kernel panic)",
                    "--note",
                    "Tested by testvictim@private.net at /Users/testvictim/test",
                ],
                capture_output=True,
                text=True,
                timeout=120,
            )
            self.assertEqual(res.returncode, 0, msg=f"STDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}")

            zips = list(out_dir.glob("oclp-diag-*.zip"))
            self.assertEqual(len(zips), 1, msg=f"Expected 1 zip, got {zips}")

            with self.triage.BundleReader(zips) as bundle:
                manifest = json.loads(bundle.read_text("manifest.json"))
                self.assertEqual(manifest["schema_version"], 1)
                self.assertEqual(manifest["issue"]["stage"], "Booting macOS (pre-login / kernel panic)")
                self.assertNotIn("testvictim", manifest["issue"]["note"])
                self.assertIn("[REDACTED_EMAIL]", manifest["issue"]["note"])
                self.assertIn("/Users/[REDACTED]", manifest["issue"]["note"])

                # Verify sanitized config.plist removed all sensitive SMBIOS/NVRAM keys
                efi_cfgs = [f for f in bundle.list_files("efi/") if f.endswith("config.plist")]
                self.assertTrue(efi_cfgs)
                sanitized_cfg = bundle.read_plist(efi_cfgs[0])
                generic = sanitized_cfg["PlatformInfo"]["Generic"]
                for key in ("SystemSerialNumber", "MLB", "SystemUUID", "ROM"):
                    self.assertNotIn(key, generic)
                self.assertEqual(generic["SystemProductName"], "MacPro6,1")
                self.assertNotIn("OCLP-Spoofed-SN", sanitized_cfg["NVRAM"]["Add"]["4D1FDA02-38C7-4A6A-9CC6-4BCCA8B30102"])
                self.assertEqual(
                    sanitized_cfg["NVRAM"]["Add"]["7C436110-AB2A-4BBB-A880-FE41995C9F82"]["fmm-mobileme-token-FMM"],
                    b"",
                )

                # Verify IORegistry XML dumps are still valid plists and contain zero real platform serials
                for xml_rel in ("hardware/ioreg_pci.plist", "hardware/ioreg_devicetree.plist"):
                    raw_xml = bundle.read_bytes(xml_rel)
                    self.assertIsNotNone(raw_xml)
                    if raw_xml.strip():
                        parsed = plistlib.loads(raw_xml)
                        self.assertIsNotNone(parsed)

                # Verify offline target redaction preserved /Users/Shared while scrubbing secrets
                off_log = bundle.read_text("offline_target/oclp_logs/OpenCore-Patcher_3.0.0.log")
                self.assertIn("/Users/Shared/keep_me.plist", off_log)
                self.assertIn("/Users/[REDACTED]/Downloads/KDK.pkg", off_log)
                self.assertNotIn("C02VICTIMSERIAL", off_log)
                self.assertNotIn("99999999-8888-7777-6666-555555555555", off_log)
                self.assertNotIn("Victim's MacBook", off_log)
                self.assertNotIn("Test Victim", off_log)
                self.assertNotIn("MySecretHomeWiFi", off_log)

                off_var = bundle.read_text("offline_target/var_log/install.log")
                self.assertNotIn("HomeWiFiSecret", off_var)
                self.assertNotIn("SuperSecretPassword", off_var)

                oc_log = [f for f in bundle.list_files("efi/") if f.endswith("opencore-2026-11-29-120000.txt")][0]
                oc_text = bundle.read_text(oc_log)
                self.assertIn("/Users/Shared/.com.dortania.opencore-legacy-patcher.plist", oc_text)
                self.assertNotIn("aa:bb:cc:dd:ee:ff", oc_text)
                self.assertNotIn("testvictim", oc_text)

                # Verify attached image captured
                shots = [f for f in bundle.list_files("screenshots/") if f.endswith(".png")]
                self.assertEqual(len(shots), 1)

                # Verify zero unredacted sensitive identifiers leaked anywhere in the live bundle
                findings = self.triage.audit_redaction(bundle)
                self.assertEqual(findings, [], msg=f"Redaction audit findings: {findings}")

    def test_split_default_and_no_split_flag(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            out_single = td_path / "out_single"
            out_split = td_path / "out_split"
            out_single.mkdir()
            out_split.mkdir()

            # Attach an incompressible 2 MB random blob: --no-split keeps ONE zip, --split-mb 1 splits cleanly
            big_img = td_path / "big_capture.png"
            big_img.write_bytes(os.urandom(2 * 1024 * 1024))

            res_single = subprocess.run(
                [
                    "/bin/zsh",
                    str(COLLECTOR_SCRIPT),
                    "--non-interactive",
                    "--no-sudo",
                    "--no-screenshots",
                    "--no-unified-log",
                    "--no-reveal",
                    "--no-split",
                    "--attach",
                    str(big_img),
                    "--out",
                    str(out_single),
                ],
                capture_output=True,
                text=True,
                timeout=120,
            )
            self.assertEqual(res_single.returncode, 0, msg=f"STDOUT:\n{res_single.stdout}\nSTDERR:\n{res_single.stderr}")
            single_zips = sorted(out_single.glob("oclp-diag-*.zip"))
            self.assertEqual(len(single_zips), 1, msg=f"Expected single zip with --no-split, got {single_zips}")

            res_split = subprocess.run(
                [
                    "/bin/zsh",
                    str(COLLECTOR_SCRIPT),
                    "--non-interactive",
                    "--no-sudo",
                    "--no-screenshots",
                    "--no-unified-log",
                    "--no-reveal",
                    "--split-mb",
                    "1",
                    "--attach",
                    str(big_img),
                    "--out",
                    str(out_split),
                ],
                capture_output=True,
                text=True,
                timeout=120,
            )
            self.assertEqual(res_split.returncode, 0, msg=f"STDOUT:\n{res_split.stdout}\nSTDERR:\n{res_split.stderr}")
            zips = sorted(out_split.glob("oclp-diag-*.zip"))
            names = [z.name for z in zips]
            self.assertTrue(any("part1-core.zip" in n for n in names), msg=f"Expected split parts, got {names}")
            self.assertTrue(any("part3-screenshots.zip" in n for n in names), msg=f"Expected screenshots part, got {names}")

            # Verify triage_bundle.py cleanly reads the merged split zips
            report_buf = io.StringIO()
            with redirect_stdout(report_buf):
                rc = self.triage.main([str(z) for z in zips] + ["--json"])
            self.assertEqual(rc, 0)
            report = json.loads(report_buf.getvalue())
            self.assertEqual(len(report["screenshots"]), 1)

    def test_offline_target_unified_logs_and_hang_capture(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            out_dir = td_path / "out"
            out_dir.mkdir()

            mock_target = td_path / "MockTarget"
            (mock_target / "System/Library/CoreServices").mkdir(parents=True)
            (mock_target / "Library/Logs/DiagnosticReports/Retired").mkdir(parents=True)
            (mock_target / "private/var/log").mkdir(parents=True)
            (mock_target / "private/var/db").mkdir(parents=True)

            (mock_target / "System/Library/CoreServices/SystemVersion.plist").write_bytes(
                plistlib.dumps({"ProductVersion": "26.1", "ProductBuildVersion": "25B123"})
            )
            # Intentionally omit private/var/db/.AppleSetupDone to simulate Hello screen freeze
            (mock_target / "Library/Logs/DiagnosticReports/Setup Assistant_2026-11-29.hang").write_text(
                "Process:         Setup Assistant [412]\n"
                "Path:            /Users/victim/Test\n"
                "Event:           hang\n",
                encoding="utf-8",
            )
            (mock_target / "Library/Logs/DiagnosticReports/WindowServer_2026-11-29.spin").write_text(
                "Process:         WindowServer [183]\n"
                "Event:           spin\n",
                encoding="utf-8",
            )
            (mock_target / "Library/Logs/DiagnosticReports/Retired/Retired_2026-11-28.hang").write_text(
                "Process:         loginwindow [150]\n",
                encoding="utf-8",
            )

            # Symlink live system diagnostics + uuidtext so log show --directory decodes real tracev3
            os.symlink("/private/var/db/diagnostics", mock_target / "private/var/db/diagnostics")
            os.symlink("/private/var/db/uuidtext", mock_target / "private/var/db/uuidtext")

            res = subprocess.run(
                [
                    "/bin/zsh",
                    str(COLLECTOR_SCRIPT),
                    "--non-interactive",
                    "--no-sudo",
                    "--no-screenshots",
                    "--no-unified-log",
                    "--no-reveal",
                    "--target",
                    str(mock_target),
                    "--target-log-window",
                    "30m",
                    "--out",
                    str(out_dir),
                ],
                capture_output=True,
                text=True,
                timeout=120,
            )
            self.assertEqual(res.returncode, 0, msg=f"STDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}")
            zips = sorted(out_dir.glob("oclp-diag-*.zip"))
            self.assertTrue(zips, msg="Expected at least one diagnostic zip")

            with self.triage.BundleReader(zips) as bundle:
                target_info = bundle.read_text("offline_target/target_info.txt")
                self.assertIn("MISSING (Setup Assistant / Hello screen has not completed)", target_info)
                self.assertIn("=== Target APFS Snapshots ===", target_info)

                diag_names = [Path(r).name for r in bundle.list_files("offline_target/diagnostic_reports/")]
                self.assertIn("Setup Assistant_2026-11-29.hang", diag_names)
                self.assertIn("WindowServer_2026-11-29.spin", diag_names)
                self.assertIn("Retired_2026-11-28.hang", diag_names)

                hang_text = bundle.read_text("offline_target/diagnostic_reports/Setup Assistant_2026-11-29.hang")
                self.assertNotIn("victim", hang_text)
                self.assertIn("/Users/[REDACTED]/Test", hang_text)

                full_target_log = bundle.read_text("offline_target/unified_logs/target_boot_full.log")
                self.assertGreater(len(full_target_log.splitlines()), 5)
                self.assertIsNotNone(bundle.read_bytes("offline_target/unified_logs/target_setup_graphics_hid.log"))
                self.assertIsNone(bundle.read_bytes("offline_target/unified_logs/RECOVERY_FALLBACK.txt"))

                findings = self.triage.audit_redaction(bundle)
                self.assertEqual(findings, [], msg=f"Redaction audit findings: {findings}")

            report_buf = io.StringIO()
            with redirect_stdout(report_buf):
                rc = self.triage.main([str(z) for z in zips] + ["--json"])
            self.assertEqual(rc, 0)
            report = json.loads(report_buf.getvalue())
            self.assertIsNotNone(report["offline_target"])
            self.assertFalse(report["offline_target"]["setup_assistant_done"])
            unified_names = {u["file"] for u in report["offline_target"]["unified_logs"]}
            self.assertIn("target_boot_full.log", unified_names)
            self.assertIn("target_setup_graphics_hid.log", unified_names)


if __name__ == "__main__":
    unittest.main()
