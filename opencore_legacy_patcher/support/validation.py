"""
validation.py: Validation class for the patcher
"""

import atexit
import logging
import subprocess
import time

from pathlib import Path

from . import dmg_compat, network_handler

from .. import constants

from ..sys_patch import sys_patch_helpers
from ..efi_builder import build
from ..support import subprocess_wrapper

from ..datasets import (
    example_data,
    model_array,
    os_data
)
from ..sys_patch.patchsets import (
    HardwarePatchsetDetection,
    PatchType,
    DynamicPatchset
)


class PatcherValidation:
    """
    Validation class for the patcher

    Primarily for Continuous Integration
    """

    def __init__(self, global_constants: constants.Constants, verify_unused_files: bool = False) -> None:
        self.constants: constants.Constants = global_constants
        self.verify_unused_files = verify_unused_files
        self.active_patchset_files = []

        self.constants.validate = True

        self.valid_dumps = [
            example_data.MacBookPro.MacBookPro92_Stock,
            example_data.MacBookPro.MacBookPro111_Stock,
            example_data.MacBookPro.MacBookPro133_Stock,

            example_data.Macmini.Macmini52_Stock,
            example_data.Macmini.Macmini61_Stock,
            example_data.Macmini.Macmini71_Stock,

            example_data.iMac.iMac81_Stock,
            example_data.iMac.iMac112_Stock,
            example_data.iMac.iMac122_Upgraded,
            example_data.iMac.iMac122_Upgraded_Nvidia,
            example_data.iMac.iMac151_Stock,

            example_data.MacPro.MacPro31_Stock,
            example_data.MacPro.MacPro31_Upgrade,
            example_data.MacPro.MacPro31_Modern_AMD,
            example_data.MacPro.MacPro31_Modern_Kepler,
            example_data.MacPro.MacPro41_Upgrade,
            example_data.MacPro.MacPro41_Modern_AMD,
            example_data.MacPro.MacPro41_51__Flashed_Modern_AMD,
            example_data.MacPro.MacPro41_51_Flashed_NVIDIA_WEB_DRIVERS,
            example_data.MacPro.MacPro61_Stock,
            example_data.MacPro.MacPro61_NVMe_Upgrade,
        ]

        self.valid_dumps_native = [
            example_data.iMac.iMac201_Stock,
            example_data.MacBookPro.MacBookPro141_SSD_Upgrade,
        ]

        self._validate_configs()
        self._validate_sys_patch()


    def _build_prebuilt(self) -> None:
        """
        Generate a build for each predefined model
        Then validate against ocvalidate
        """

        for model in model_array.SupportedSMBIOS:
            logging.info(f"Validating predefined model: {model}")
            self.constants.custom_model = model
            build.BuildOpenCore(self.constants.custom_model, self.constants)
            result = subprocess.run([self.constants.ocvalidate_path, f"{self.constants.opencore_release_folder}/EFI/OC/config.plist"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            if result.returncode != 0:
                logging.info("Error on build!")
                subprocess_wrapper.log(result)
                raise Exception(f"Validation failed for predefined model: {model}")
            else:
                logging.info(f"Validation succeeded for predefined model: {model}")


    def _build_dumps(self) -> None:
        """
        Generate a build for each predefined model
        Then validate against ocvalidate
        """

        for model in self.valid_dumps:
            self.constants.computer = model
            self.constants.custom_model = ""
            logging.info(f"Validating dumped model: {self.constants.computer.real_model}")
            build.BuildOpenCore(self.constants.computer.real_model, self.constants)
            result = subprocess.run([self.constants.ocvalidate_path, f"{self.constants.opencore_release_folder}/EFI/OC/config.plist"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            if result.returncode != 0:
                logging.info("Error on build!")
                subprocess_wrapper.log(result)
                raise Exception(f"Validation failed for predefined model: {self.constants.computer.real_model}")
            else:
                logging.info(f"Validation succeeded for predefined model: {self.constants.computer.real_model}")


    def _validate_root_patch_files(self, major_kernel: int, minor_kernel: int) -> None:
        """
        Validate that all files in the patchset are present in the payload

        Parameters:
            major_kernel (int): Major kernel version
            minor_kernel (int): Minor kernel version
        """

        patch_type_merge_exempt     = ["MechanismPlugins", "ModulePlugins", "A", "3802", "libMTLCompilerRestore.dylib", "libMTL3802DriverCompat.dylib"]
        patch_type_overwrite_exempt = []

        patchset = HardwarePatchsetDetection(self.constants, xnu_major=major_kernel, xnu_minor=minor_kernel, validation=True).patches

        for patch_core in patchset:
            # Check if any unknown PathType is present
            for install_type in patchset[patch_core]:
                if install_type not in PatchType:
                    raise Exception(f"Unknown PatchType: {install_type}")

            for install_type in [PatchType.OVERWRITE_SYSTEM_VOLUME, PatchType.OVERWRITE_DATA_VOLUME, PatchType.MERGE_SYSTEM_VOLUME, PatchType.MERGE_DATA_VOLUME]:
                if install_type in patchset[patch_core]:
                    for install_directory in patchset[patch_core][install_type]:
                        for install_file in patchset[patch_core][install_type][install_directory]:
                            try:
                                if patchset[patch_core][install_type][install_directory][install_file] in DynamicPatchset:
                                    continue
                            except TypeError:
                                pass

                            # Technically there is nothing wrong with using a .framework with OVERWRITE, but it's a good indicator of a mistake
                            if install_type in [PatchType.OVERWRITE_SYSTEM_VOLUME, PatchType.OVERWRITE_DATA_VOLUME]:
                                if install_file.endswith(".framework") and install_file not in patch_type_overwrite_exempt:
                                    raise Exception(f"{install_file} used with {install_type}, are you certain this is correct?")

                            source_file = str(self.constants.payload_local_binaries_root_path) + "/" + patchset[patch_core][install_type][install_directory][install_file] + install_directory + "/" + install_file
                            if not Path(source_file).exists():
                                logging.info(f"File not found: {source_file}")
                                raise Exception(f"Failed to find {source_file}")
                            if self.verify_unused_files is True:
                                if source_file not in self.active_patchset_files:
                                    self.active_patchset_files.append(source_file)

        logging.info(f"Validating against Darwin {major_kernel}.{minor_kernel}")
        if not sys_patch_helpers.SysPatchHelpers(self.constants).generate_patchset_plist(patchset, f"OpenCore-Legacy-Patcher-{major_kernel}.{minor_kernel}.plist", None, None):
            raise Exception("Failed to generate patchset plist")

        # Remove the plist file after validation
        Path(self.constants.payload_path / f"OpenCore-Legacy-Patcher-{major_kernel}.{minor_kernel}.plist").unlink()


    def _unmount_dmg(self) -> None:
        """
        Unmounts Universal-Binaries.dmg (with retry on transient EBUSY) and cleans up shadow overlay.
        """
        mount_point = Path(self.constants.payload_path / Path("Universal-Binaries"))
        overlay_path = Path(self.constants.payload_path / Path("Universal-Binaries_overlay"))

        if mount_point.is_mount():
            output = None
            for attempt in range(5):
                output = subprocess.run(
                    [
                        "/usr/bin/hdiutil", "detach", mount_point,
                        "-force"
                    ],
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT
                )
                if output.returncode == 0 or not mount_point.is_mount():
                    break
                if attempt < 4:
                    time.sleep(1)

            if output is not None and output.returncode != 0 and mount_point.is_mount():
                logging.info("Failed to unmount Universal-Binaries.dmg")
                subprocess_wrapper.log(output)

                raise Exception("Failed to unmount Universal-Binaries.dmg")

        if mount_point.is_dir() and not mount_point.is_mount():
            try:
                mount_point.rmdir()
            except OSError:
                pass

        if overlay_path.exists():
            subprocess.run(
                [
                    "/bin/rm", "-f", overlay_path
                ],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT
            )


    def _validate_sys_patch(self) -> None:
        """
        Validates sys_patch modules
        """

        if not Path(self.constants.payload_local_binaries_root_path_dmg).exists():
            dl_obj = network_handler.DownloadObject(
                f"{self.constants.url_patcher_support_pkg}{self.constants.patcher_support_pkg_version}/Universal-Binaries.dmg",
                self.constants.payload_local_binaries_root_path_dmg,
            )
            dl_obj.download(spawn_thread=False)
            if dl_obj.download_complete is False:
                logging.info("Failed to download Universal-Binaries.dmg")
                raise Exception("Failed to download Universal-Binaries.dmg")

        dmg_compat.ensure_legacy_dmg_keyblob(Path(self.constants.payload_local_binaries_root_path_dmg))
        logging.info("Validating Root Patch File integrity")

        self._unmount_dmg()

        output = subprocess.run(
            [
                "/usr/bin/hdiutil", "attach", "-noverify", f"{self.constants.payload_local_binaries_root_path_dmg}",
                "-mountpoint", Path(self.constants.payload_path / Path("Universal-Binaries")),
                "-nobrowse",
                "-shadow", Path(self.constants.payload_path / Path("Universal-Binaries_overlay")),
                "-passphrase", "password"
            ],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT
        )

        if output.returncode != 0:
            logging.info("Failed to mount Universal-Binaries.dmg")
            subprocess_wrapper.log(output)

            raise Exception("Failed to mount Universal-Binaries.dmg")

        logging.info("Mounted Universal-Binaries.dmg")

        atexit.register(self._unmount_dmg)
        try:
            for supported_os in [os_data.os_data.big_sur, os_data.os_data.monterey, os_data.os_data.ventura, os_data.os_data.sonoma, os_data.os_data.sequoia, os_data.os_data.tahoe]:
                for i in range(0, 10):
                    self._validate_root_patch_files(supported_os, i)

            logging.info("Validating SNB Board ID patcher")
            self.constants.computer.reported_board_id = "Mac-7BA5B2DFE22DDD8C"
            sys_patch_helpers.SysPatchHelpers(self.constants).snb_board_id_patch(self.constants.payload_local_binaries_root_path)

            logging.info("Validating Broadwell IGC patcher")
            sys_patch_helpers.SysPatchHelpers(self.constants).bdw_igc_patch(self.constants.payload_local_binaries_root_path)

            logging.info("Validating Intel IGIL air.max_work_group_size patcher")
            sys_patch_helpers.SysPatchHelpers(self.constants).intel_igil_max_work_group_size_patch(
                self.constants.payload_local_binaries_root_path,
                bundle_version="12.7.6",
            )
            sys_patch_helpers.SysPatchHelpers(self.constants).intel_igil_max_work_group_size_patch(
                self.constants.payload_local_binaries_root_path,
                bundle_version="11.7.10",
            )

            logging.info("Validating ANGLE Metal compatibility driver linker")
            if not self.constants.angle_metal_compat_dylib_path.is_file():
                raise Exception(f"Missing {self.constants.angle_metal_compat_dylib_path}")
            is_signed_psp = Path(self.constants.payload_local_binaries_root_path / ".signed").exists()
            if self.constants.uses_patchcraft_support_pkg:
                staged_angle_dylib = (
                    Path(self.constants.payload_local_binaries_root_path)
                    / sys_patch_helpers.SysPatchHelpers.ANGLE_METAL_COMPAT_PSP_RELPATH
                )
                if not staged_angle_dylib.is_file():
                    raise Exception(f"Missing staged ANGLE Metal compatibility library at {staged_angle_dylib}")
                if is_signed_psp and sys_patch_helpers.SysPatchHelpers._macho_is_adhoc_signed(staged_angle_dylib):
                    raise Exception(f"Staged ANGLE Metal compatibility library is ad-hoc signed: {staged_angle_dylib}")
                self.active_patchset_files.append(staged_angle_dylib)
            angle_helpers = sys_patch_helpers.SysPatchHelpers(self.constants)
            for bundle_name, versions in (
                ("AppleIntelHD4000GraphicsMTLDriver.bundle", ("11.7.10-3802-21", "11.7.10-3802", "11.7.10-3802-24")),
                ("AppleIntelHD5000GraphicsMTLDriver.bundle", ("12.7.6-3802", "12.7.6-3802-24")),
                ("AppleIntelBDWGraphicsMTLDriver.bundle",    ("12.7.6-31001", "12.7.6-31001-24", "12.7.6-31001-25")),
                ("GeForceMTLDriver.bundle",                  ("12.0 Beta 6", "12.0 Beta 6-21", "12.0 Beta 6-3802", "12.0 Beta 6-3802-24", "12.0 Beta 6-3802-25")),
            ):
                for version in versions:
                    driver_map = {bundle_name: version}
                    linked = angle_helpers.angle_metal_compat_link_drivers(
                        self.constants.payload_local_binaries_root_path,
                        driver_map,
                    )
                    if self.constants.uses_patchcraft_support_pkg:
                        if linked:
                            raise Exception(f"PatchCraft PatcherSupportPkg driver was not pre-linked: {bundle_name} ({version})")
                        if is_signed_psp and angle_helpers.angle_metal_compat_has_adhoc_drivers(
                            self.constants.payload_local_binaries_root_path,
                            driver_map,
                        ):
                            raise Exception(f"PatchCraft PatcherSupportPkg driver is ad-hoc signed: {bundle_name} ({version})")

            logging.info("Validating AMD GCN Tahoe GCN31001Compat patcher")
            sys_patch_helpers.SysPatchHelpers(self.constants).amd_gcn_tahoe_compat_patch(self.constants.payload_local_binaries_root_path)

            logging.info("Validating AMD Tahoe selector patcher")
            sys_patch_helpers.SysPatchHelpers(self.constants).amd_tahoe_selector_patch(self.constants.payload_local_binaries_root_path)

            logging.info("Validating AMD Vega IOSurface kext patcher")
            sys_patch_helpers.SysPatchHelpers(self.constants).amd_vega_iosurface_patch(self.constants.payload_local_binaries_root_path)

            if self.verify_unused_files is True:
                self._find_unused_files()
        finally:
            self._unmount_dmg()
            atexit.unregister(self._unmount_dmg)


    def _find_unused_files(self) -> None:
        """
        Find PatcherSupportPkg files that are unused by the patcher

        Note this function is extremely slow, so only manually run when needed
        """
        if self.active_patchset_files == []:
            return

        unused_files = []

        for file in Path(self.constants.payload_local_binaries_root_path).rglob("*"):
            if file.is_dir():
                continue

            relative_path = Path(file).relative_to(self.constants.payload_local_binaries_root_path)

            if relative_path.name == ".DS_Store":
                continue

            if str(relative_path) in [".fseventsd/fseventsd-uuid", ".signed"]:
                continue

            is_used = False
            for used_file in self.active_patchset_files:
                used_relative_path = Path(used_file).relative_to(self.constants.payload_local_binaries_root_path)
                if str(relative_path) in str(used_relative_path):
                    is_used = True
                    break
                if str(used_relative_path) in str(relative_path):
                    is_used = True
                    break

            if is_used:
                continue

            unused_files.append(relative_path)

        if len(unused_files) > 0:
            logging.info("Unused files found:")
            for file in unused_files:
                logging.info(f"  {file}")


    def _validate_configs(self) -> None:
        """
        Validates build modules
        """

        # First run is with default settings
        self._build_prebuilt()
        self._build_dumps()

        # Second run, flip all settings
        self.constants.verbose_debug = True
        self.constants.opencore_debug = True
        self.constants.kext_debug = True
        self.constants.kext_variant = "DEBUG"
        self.constants.kext_debug = True
        self.constants.showpicker = False
        self.constants.sip_status = False
        self.constants.secure_status = True
        self.constants.firewire_boot = True
        self.constants.nvme_boot = True
        self.constants.enable_wake_on_wlan = True
        self.constants.disable_tb = True
        self.constants.force_surplus = True
        self.constants.software_demux = True
        self.constants.serial_settings = "Minimal"

        self._build_prebuilt()
        self._build_dumps()

        subprocess.run(["/bin/rm", "-rf", self.constants.build_path], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)