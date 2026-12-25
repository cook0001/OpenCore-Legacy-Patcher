"""
disk_images.py: Fetch and generate disk images (Universal-Binaries.dmg, payloads.dmg)
"""

import subprocess

from pathlib import Path

from opencore_legacy_patcher import constants
from opencore_legacy_patcher.support import dmg_compat, subprocess_wrapper



class GenerateDiskImages:

    def __init__(self, reset_dmg_cache: bool = False) -> None:
        """
        Initialize
        """
        self.reset_dmg_cache = reset_dmg_cache


    def _delete_extra_binaries(self):
        """
        Delete extra binaries from payloads directory
        """

        whitelist_folders = [
            "ACPI",
            "Config",
            "Drivers",
            "Icon",
            "Kexts",
            "OpenCore",
            "Tools",
            "Launch Services",
        ]

        whitelist_files = []

        print("Deleting extra binaries...")
        for file in Path("payloads").glob(pattern="*"):
            if file.is_dir():
                if file.name in whitelist_folders:
                    continue
                print(f"- Deleting {file.name}")
                subprocess_wrapper.run_and_verify(["/bin/rm", "-rf", file])
            else:
                if file.name in whitelist_files:
                    continue
                print(f"- Deleting {file.name}")
                subprocess_wrapper.run_and_verify(["/bin/rm", "-f", file])



    @staticmethod
    def _payloads_dmg_is_stale(dmg_path: Path, payloads_dir: Path) -> bool:
        """
        Return True if payloads.dmg is missing or older than any entry under payloads_dir
        """
        if not dmg_path.exists():
            return True
        if not payloads_dir.exists():
            return False

        dmg_mtime = dmg_path.lstat().st_mtime
        if payloads_dir.lstat().st_mtime > dmg_mtime:
            return True
        for entry in payloads_dir.rglob("*"):
            try:
                if entry.lstat().st_mtime > dmg_mtime:
                    return True
            except OSError:
                continue
        return False


    def _generate_payloads_dmg(self):
        """
        Generate disk image containing all payloads
        Disk image will be password protected due to issues with
        Apple's notarization system and inclusion of kernel extensions
        """

        dmg_path = Path("./payloads.dmg")
        if dmg_path.exists():
            is_stale = self._payloads_dmg_is_stale(dmg_path, Path("./payloads"))
            if self.reset_dmg_cache is False and not is_stale:
                print("- payloads.dmg already exists, skipping creation")
                if dmg_compat.ensure_legacy_dmg_keyblob(dmg_path):
                    print("- Re-wrapped payloads.dmg keyblob for macOS 12 and older compatibility")
                return

            if is_stale and self.reset_dmg_cache is False:
                print("- payloads.dmg is older than ./payloads, regenerating")
            else:
                print("- Removing old payloads.dmg")
            subprocess_wrapper.run_and_verify(
                ["/bin/rm", "-rf", str(dmg_path)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE
            )

        print("Generating DMG...")
        subprocess_wrapper.run_and_verify([
            '/usr/bin/hdiutil', 'create', './payloads.dmg',
            '-megabytes', '32000',  # Overlays can only be as large as the disk image allows
            '-format', 'UDZO', '-ov',
            '-volname', 'OpenCore Patcher Resources (Base)',
            '-fs', 'HFS+',
            '-layout', 'NONE',
            '-srcfolder', './payloads',
            '-passphrase', 'password', '-encryption'
        ], stdout=subprocess.PIPE, stderr=subprocess.PIPE)

        if dmg_compat.ensure_legacy_dmg_keyblob(dmg_path):
            print("- Re-wrapped payloads.dmg keyblob for macOS 12 and older compatibility")

        print("DMG generation complete")


    def _download_resources(self):
        """
        Download required dependencies
        """

        global_constants = constants.Constants()
        patcher_support_pkg_version = global_constants.patcher_support_pkg_version
        url_patcher_support_pkg = global_constants.url_patcher_support_pkg
        required_resources = [
            "Universal-Binaries.dmg"
        ]

        print("Downloading required resources...")
        for resource in required_resources:
            if Path(f"./{resource}").exists():
                if self.reset_dmg_cache is True:
                    print(f"  - Removing old {resource}")
                    # Just to be safe
                    assert resource, "Resource cannot be empty"
                    assert resource not in ("/", "."), "Resource cannot be root"
                    subprocess_wrapper.run_and_verify(
                        ["/bin/rm", "-rf", f"./{resource}"],
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE
                    )
                else:
                    print(f"- {resource} already exists, skipping download")
                    if dmg_compat.ensure_legacy_dmg_keyblob(Path(f"./{resource}")):
                        print(f"- Re-wrapped {resource} keyblob for macOS 12 and older compatibility")
                    continue

            print(f"- Downloading {resource}...")

            subprocess_wrapper.run_and_verify(
                [
                    "/usr/bin/curl", "-LO",
                    f"{url_patcher_support_pkg}{patcher_support_pkg_version}/{resource}"
                ],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE
            )

            if not Path(f"./{resource}").exists():
                print(f"- {resource} not found")
                raise Exception(f"{resource} not found")

            if dmg_compat.ensure_legacy_dmg_keyblob(Path(f"./{resource}")):
                print(f"- Re-wrapped {resource} keyblob for macOS 12 and older compatibility")


    def generate(self) -> None:
        """
        Generate disk images
        """

        self._delete_extra_binaries()
        self._generate_payloads_dmg()
        self._download_resources()