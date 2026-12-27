"""
support.py: Kernel Cache support functions
"""

import logging
import plistlib
import re
import shutil
import struct
import subprocess
import tempfile

from pathlib  import Path
from datetime import datetime

from ...patchsets import PatchType

from ....datasets import os_data
from ....support  import subprocess_wrapper


_LEGACY_KEXT_CUTOFF = datetime(2021, 10, 1)

# Legacy kexts known to panic or conflict on macOS Ventura+ when left un-manifested in /Library/Extensions.
_KNOWN_INCOMPATIBLE_KEXTS = frozenset({
    # Legacy Nvidia Web Drivers (OCLP removes manifest-tracked installs before this check)
    "GeForceWeb.kext",
    "GeForceTeslaWeb.kext",
    "NVDAGF100HalWeb.kext",
    "NVDAGK100HalWeb.kext",
    "NVDAGM100HalWeb.kext",
    "NVDAGP100HalWeb.kext",
    "NVDANV50HalTeslaWeb.kext",
    "NVDAResmanWeb.kext",
    "NVDAResmanTeslaWeb.kext",
    "NVDAStartupWeb.kext",
    # Known kernel-panic third-party kext on Big Sur+
    "NetUSB.kext",
    # Legacy dosdude1 patcher kexts
    "LegacyUSBInjector.kext",
    "LegacyUSBEthernet.kext",
    "LegacyUSBAudio.kext",
    "NightShiftEnabler.kext",
    "SIPManager.kext",
})

_CPU_TYPE_X86_64 = 0x01000007
_MH_MAGIC_64 = 0xFEEDFACF
_MH_CIGAM_64 = 0xCFFAEDFE
_FAT_MAGIC = 0xCAFEBABE
_FAT_MAGIC_64 = 0xCAFEBABF


def _macho_has_x86_64(binary_path: Path) -> bool:
    """Return True if binary_path is a Mach-O or FAT binary containing an x86_64 slice."""
    try:
        with binary_path.open("rb") as f:
            header = f.read(8)
            if len(header) < 8:
                return False

            magic_le = struct.unpack("<I", header[:4])[0]
            if magic_le == _MH_MAGIC_64:
                return struct.unpack("<I", header[4:8])[0] == _CPU_TYPE_X86_64
            if magic_le == _MH_CIGAM_64:
                return struct.unpack(">I", header[4:8])[0] == _CPU_TYPE_X86_64

            magic_be = struct.unpack(">I", header[:4])[0]
            if magic_be in (_FAT_MAGIC, _FAT_MAGIC_64):
                nfat_arch = struct.unpack(">I", header[4:8])[0]
                if nfat_arch == 0 or nfat_arch > 32:
                    return False
                entry_size = 20 if magic_be == _FAT_MAGIC else 32
                arch_table = f.read(nfat_arch * entry_size)
                if len(arch_table) < nfat_arch * entry_size:
                    return False
                for idx in range(nfat_arch):
                    cputype = struct.unpack(">I", arch_table[idx * entry_size : idx * entry_size + 4])[0]
                    if cputype == _CPU_TYPE_X86_64:
                        return True
    except OSError:
        return False

    return False


class KernelCacheSupport:

    def __init__(self, mount_location_data: str, detected_os: int, skip_root_kmutil_requirement: bool, mount_location: str = "/") -> None:
        self.mount_location_data = str(mount_location_data or "")
        self.detected_os = detected_os
        self.skip_root_kmutil_requirement = skip_root_kmutil_requirement
        self.mount_location = str(mount_location or "/")
        self.relocated_kexts: list[str] = []


    def _data_root(self) -> Path:
        if self.mount_location_data and self.mount_location_data != "/":
            return Path(self.mount_location_data)
        return Path("/")


    def _auxkc_approved_kext_names(self) -> set[str]:
        """Return bundle names currently recorded in AuxKC kcgen instructions for /Library/Extensions."""
        approved: set[str] = set()
        try:
            aux_cache_path = self._data_root() / "private/var/db/KernelExtensionManagement/AuxKC/CurrentAuxKC/com.apple.kcgen.instructions.plist"
            if not aux_cache_path.exists():
                return approved
            with aux_cache_path.open("rb") as f:
                aux_cache_data = plistlib.load(f)
            kexts_to_build = aux_cache_data.get("kextsToBuild") if isinstance(aux_cache_data, dict) else None
            if isinstance(kexts_to_build, dict):
                prefix = "/Library/Extensions/"
                for kext in kexts_to_build.values():
                    if not isinstance(kext, dict):
                        continue
                    bundle_path = kext.get("bundlePathMainOS")
                    if isinstance(bundle_path, str) and bundle_path.startswith(prefix):
                        name = bundle_path[len(prefix):]
                        if name and "/" not in name:
                            approved.add(name)
        except (PermissionError, OSError, plistlib.InvalidFileException, KeyError, TypeError):
            pass
        return approved


    def _loaded_kext_bundle_ids(self) -> set[str]:
        """Return CFBundleIdentifiers currently loaded in the running kernel (live root only)."""
        if self.mount_location_data not in ("", "/"):
            return set()
        try:
            result = subprocess.run(
                ["/usr/bin/kmutil", "showloaded", "--list-only"],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                timeout=10,
            )
            if result.returncode != 0:
                return set()
            return set(re.findall(r"\s([A-Za-z0-9._-]+)\s+\([^)]+\)", result.stdout or ""))
        except (OSError, subprocess.SubprocessError):
            return set()


    @staticmethod
    def _read_kext_info(kext_path: Path) -> dict | None:
        plist_path = kext_path / "Contents/Info.plist"
        if not plist_path.is_file():
            return None
        try:
            with plist_path.open("rb") as f:
                data = plistlib.load(f)
            return data if isinstance(data, dict) else None
        except (OSError, plistlib.InvalidFileException, ValueError):
            return None


    @staticmethod
    def _has_valid_developer_signature(kext_path: Path) -> bool:
        """Return True if kext_path passes codesign verification with a Developer ID or Apple authority."""
        try:
            verify = subprocess.run(
                ["/usr/bin/codesign", "--verify", str(kext_path)],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=10,
            )
            if verify.returncode != 0:
                return False

            info = subprocess.run(
                ["/usr/bin/codesign", "-dvv", str(kext_path)],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                timeout=10,
            )
            if info.returncode != 0:
                return False
            output = info.stdout or ""
            if "Authority=Apple Root CA" not in output:
                return False
            if "Authority=Software Signing" in output or "Authority=macOS Software Signing" in output:
                return True
            has_dev_id = "Authority=Developer ID Application:" in output
            team_match = re.search(r"^TeamIdentifier=(.+)$", output, re.MULTILINE)
            has_team = bool(team_match and team_match.group(1).strip() not in ("", "not set"))
            return has_dev_id and has_team
        except (OSError, subprocess.SubprocessError):
            return False


    def _is_loadable_via_kmutil(self, kext_path: Path) -> bool:
        """
        Check whether kmutil resolves dependencies cleanly for a pre-Ventura third-party kext.
        Fail-safe: returns True if kmutil cannot run or times out so working kexts are not evicted.
        """
        if self.mount_location_data not in ("", "/"):
            return False
        try:
            result = subprocess.run(
                ["/usr/bin/kmutil", "print-diagnostics", "-p", str(kext_path), "-z", "-M"],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                timeout=15,
            )
            output = result.stdout or ""
            if "Unable to resolve dependencies" in output or "Unsupported architecture" in output:
                return False
            return "Dependencies: OK" in output
        except (OSError, subprocess.SubprocessError):
            return True


    def _relocation_reason(
        self,
        kext_path: Path,
        auxkc_names: set[str],
        loaded_ids: set[str] | None,
    ) -> tuple[str | None, set[str] | None]:
        """Return (reason, loaded_ids) if kext_path should be relocated, or (None, loaded_ids) to keep it."""
        if kext_path.name in _KNOWN_INCOMPATIBLE_KEXTS:
            return "known incompatible legacy kext", loaded_ids

        if kext_path.is_symlink() and not kext_path.exists():
            return "broken symlink", loaded_ids

        info = self._read_kext_info(kext_path)
        bundle_id = info.get("CFBundleIdentifier") if isinstance(info, dict) else None
        if isinstance(bundle_id, str) and bundle_id.startswith("com.apple."):
            return "orphaned Apple kext in /Library/Extensions", loaded_ids

        if datetime.fromtimestamp(kext_path.stat().st_mtime) >= _LEGACY_KEXT_CUTOFF:
            return None, loaded_ids

        # Pre-Oct-2021 kext: validate bundle structure, architecture, and compatibility
        # instead of blindly evicting working third-party drivers by timestamp.
        if info is None or not isinstance(bundle_id, str) or not bundle_id:
            return "missing or invalid Info.plist", loaded_ids

        executable = info.get("CFBundleExecutable")
        if isinstance(executable, str) and executable:
            exec_path = kext_path / "Contents/MacOS" / executable
            if not exec_path.is_file() or not _macho_has_x86_64(exec_path):
                return "missing x86_64 executable", loaded_ids

        if kext_path.name in auxkc_names:
            return None, loaded_ids

        if loaded_ids is None:
            loaded_ids = self._loaded_kext_bundle_ids()
        if bundle_id in loaded_ids:
            return None, loaded_ids

        if self._has_valid_developer_signature(kext_path):
            return None, loaded_ids

        if self.mount_location_data in ("", "/") and self._is_loadable_via_kmutil(kext_path):
            return None, loaded_ids

        return "unverified incompatible legacy kext", loaded_ids


    def check_kexts_needs_authentication(self, kext_name: str) -> bool:
        """
        Verify whether the user needs to authenticate in System Preferences
        Sets 'needs_to_open_preferences' to True if the kext is not in the AuxKC

        Logic:
            Under 'private/var/db/KernelManagement/AuxKC/CurrentAuxKC/com.apple.kcgen.instructions.plist'
                ["kextsToBuild"][i]:
                ["bundlePathMainOS"] = /Library/Extensions/Test.kext
                ["cdHash"] =           Bundle's CDHash (random on ad-hoc signed, static on dev signed)
                ["teamID"] =           Team ID (blank on ad-hoc signed)
            To grab the CDHash of a kext, run 'codesign -dvvv <kext_path>'
        """
        if not kext_name.endswith(".kext"):
            return False

        if kext_name in self._auxkc_approved_kext_names():
            return False

        logging.info(f"  - {kext_name} requires authentication in System Preferences")

        return True


    def add_auxkc_support(self, install_file: str, source_folder_path: str, install_patch_directory: str, destination_folder_path: str) -> str:
        """
        Patch provided Kext to support Auxiliary Kernel Collection

        Logic:
            In macOS Ventura, KDKs are required to build new Boot and System KCs
            However for some patch sets, we're able to use the Auxiliary KCs with '/Library/Extensions'

            kernelmanagerd determines which kext is installed by their 'OSBundleRequired' entry
            If a kext is labeled as 'OSBundleRequired: Root' or 'OSBundleRequired: Safe Boot',
            kernelmanagerd will require the kext to be installed in the Boot/SysKC

            Additionally, kexts starting with 'com.apple.' are not natively allowed to be installed
            in the AuxKC. So we need to explicitly set our 'OSBundleRequired' to 'Auxiliary'

        Parameters:
            install_file            (str): Kext file name
            source_folder_path      (str): Source folder path
            install_patch_directory (str): Patch directory
            destination_folder_path (str): Destination folder path

        Returns:
            str: Updated destination folder path
        """

        if self.skip_root_kmutil_requirement is False:
            return destination_folder_path
        if not install_file.endswith(".kext"):
            return destination_folder_path
        if install_patch_directory != "/System/Library/Extensions":
            return destination_folder_path
        if self.detected_os < os_data.os_data.ventura:
            return destination_folder_path

        updated_install_location = f"{self.mount_location_data}/Library/Extensions" if self.mount_location_data and self.mount_location_data != "/" else "/Library/Extensions"

        logging.info(f"  - Adding AuxKC support to {install_file}")
        plist_path = Path(source_folder_path) / Path(install_file) / Path("Contents/Info.plist")
        with plist_path.open("rb") as f:
            plist_data = plistlib.load(f)

        # Check if we need to update the 'OSBundleRequired' entry
        if not plist_data["CFBundleIdentifier"].startswith("com.apple."):
            return updated_install_location
        if "OSBundleRequired" in plist_data:
            if plist_data["OSBundleRequired"] == "Auxiliary":
                return updated_install_location

        plist_data["OSBundleRequired"] = "Auxiliary"
        plist_bytes = plistlib.dumps(plist_data)
        try:
            with plist_path.open("wb") as f:
                f.write(plist_bytes)
        except PermissionError:
            temp_dir = tempfile.mkdtemp(prefix="oclp-auxkc-plist-")
            try:
                staged_path = Path(temp_dir) / "Info.plist"
                staged_path.write_bytes(plist_bytes)
                subprocess_wrapper.run_as_root_and_verify(
                    ["/bin/cp", str(staged_path), str(plist_path)],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                )
            finally:
                shutil.rmtree(temp_dir, ignore_errors=True)

        return updated_install_location


    def clean_auxiliary_kc(self) -> list[str]:
        """
        Clean the Auxiliary Kernel Collection

        Logic:
            When reverting root volume patches, the AuxKC will still retain the UUID
            it was built against. Thus when Boot/SysKC are reverted, Aux will break
            To resolve this, delete all installed kexts in /L*/E* and rebuild the AuxKC
            We can verify our binaries based off the OpenCore-Legacy-Patcher.plist file

        Returns:
            list[str]: Bundle names removed from /Library/Extensions
        """
        removed: list[str] = []
        self.relocated_kexts = []

        if self.detected_os < os_data.os_data.big_sur:
            return removed

        logging.info("- Cleaning Auxiliary Kernel Collection")
        root_base = Path(self.mount_location) if self.mount_location else Path("/")
        data_base = self._data_root()
        extensions_dir = data_base / "Library/Extensions"
        oclp_path = root_base / "System/Library/CoreServices/OpenCore-Legacy-Patcher.plist"

        failed_removals: list[str] = []
        if oclp_path.exists():
            with oclp_path.open("rb") as f:
                oclp_plist_data = plistlib.load(f)
            for key in oclp_plist_data:
                if not isinstance(oclp_plist_data[key], dict):
                    continue
                for install_type in [PatchType.OVERWRITE_SYSTEM_VOLUME, PatchType.OVERWRITE_DATA_VOLUME, PatchType.MERGE_SYSTEM_VOLUME, PatchType.MERGE_DATA_VOLUME]:
                    if install_type not in oclp_plist_data[key]:
                        continue
                    for location in oclp_plist_data[key][install_type]:
                        if not location.endswith("Extensions"):
                            continue
                        for file in oclp_plist_data[key][install_type][location]:
                            if not file.endswith(".kext"):
                                continue
                            target_kext = extensions_dir / file
                            if not (target_kext.exists() or target_kext.is_symlink()):
                                continue
                            logging.info(f"  - Removing {file}")
                            result = subprocess_wrapper.run_as_root(
                                ["/bin/rm", "-Rf", str(target_kext)],
                                stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT,
                            )
                            if result.returncode != 0:
                                logging.error(f"  - Failed to remove {target_kext} (exit {result.returncode})")
                                subprocess_wrapper.log(result)
                                failed_removals.append(file)
                                continue
                            removed.append(file)

        if failed_removals:
            raise RuntimeError(
                f"Failed to remove {', '.join(failed_removals)} from {extensions_dir}"
            )

        # Relocate known-incompatible or genuinely broken legacy kexts in /Library/Extensions
        # while preserving valid third-party kexts regardless of modification date.
        if self.detected_os < os_data.os_data.ventura:
            return removed

        if not extensions_dir.is_dir():
            return removed

        relocation_path = data_base / "Library/Relocated Extensions"
        auxkc_names = self._auxkc_approved_kext_names()
        loaded_ids: set[str] | None = None
        for file in sorted(extensions_dir.glob("*.kext"), key=lambda p: p.name):
            try:
                reason, loaded_ids = self._relocation_reason(file, auxkc_names, loaded_ids)
                if reason is None:
                    continue
                logging.info(f"  - Relocating {file.name} ({reason}) to {relocation_path}")
                if not relocation_path.exists():
                    subprocess_wrapper.run_as_root(["/bin/mkdir", "-p", str(relocation_path)])
                relocated_file = relocation_path / file.name
                if relocated_file.exists() or relocated_file.is_symlink():
                    subprocess_wrapper.run_as_root(["/bin/rm", "-Rf", str(relocated_file)])
                result = subprocess_wrapper.run_as_root(
                    ["/bin/mv", str(file), str(relocation_path)],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                )
                if result.returncode == 0:
                    self.relocated_kexts.append(file.name)
                else:
                    logging.error(f"  - Failed to relocate {file.name} (exit {result.returncode})")
                    subprocess_wrapper.log(result)
            except Exception as e:
                logging.info(f"  - Failed to inspect {file.name}: {e}")

        return removed
