"""
sys_patch.py: Framework for mounting and patching macOS root volume
"""

"""
System based off of Apple's Kernel Debug Kit (KDK)
- https://developer.apple.com/download/all/

The system relies on mounting the APFS volume as a live read/write volume
We perform our required edits, then create a new snapshot for the system boot

The manual process is as follows:
 1. Find the Root Volume
    'diskutil info / | grep "Device Node:"'
 2. Convert Snapshot Device Node to Root Volume Device Node
    /dev/disk3s1s1 -> /dev/disk3s1 (strip last 's1')
 3. Mount the APFS volume as a read/write volume
    'sudo mount -o nobrowse -t apfs  /dev/disk5s5 /System/Volumes/Update/mnt1'
 4. Perform edits to the system (ie. create new KernelCollection)
    'sudo kmutil install --volume-root /System/Volumes/Update/mnt1/ --update-all'
 5. Create a new snapshot for the system boot
    'sudo bless --folder /System/Volumes/Update/mnt1/System/Library/CoreServices --bootefi --create-snapshot'

Additionally Apple's APFS snapshot system supports system rollbacks:
  'sudo bless --mount /System/Volumes/Update/mnt1 --bootefi --last-sealed-snapshot'
Note: root volume rollbacks are unstable in Big Sur due to quickly discarding the original snapshot
- Generally within 2~ boots, the original snapshot is discarded
- Monterey always preserves the original snapshot allowing for reliable rollbacks

Alternative to mounting via 'mount', Apple's update system uses 'mount_apfs' directly
  '/sbin/mount_apfs -R /dev/disk5s5 /System/Volumes/Update/mnt1'

With macOS Ventura, you will also need to install the KDK onto root if you plan to use kmutil
This is because Apple removed on-disk binaries (ref: https://github.com/dortania/OpenCore-Legacy-Patcher/issues/998)
  'sudo ditto /Library/Developer/KDKs/<KDK Version>/System /System/Volumes/Update/mnt1/System'
"""

import logging
import plistlib
import shutil
import subprocess
import tempfile

from pathlib   import Path
from functools import cache
from typing    import Callable, Optional, Union

from .mount import (
    RootVolumeMount,
    APFSSnapshot
)
from .utilities import (
    install_new_file,
    remove_file,
    PatcherSupportPkgMount,
    KernelDebugKitMerge,
    PendingUpdateHandler,
    PendingUpdateInfo,
)

from .. import constants

from ..volume   import generate_copy_arguments

from ..datasets import (
    os_data
)
from ..detections import (
    os_probe
)
from ..support import (
    utilities,
    subprocess_wrapper,
    metallib_handler,
    reroute_payloads,
)
from .patchsets import (
    HardwarePatchsetDetection,
    HardwarePatchsetSettings,
    PatchType,
    DynamicPatchset
)
from . import (
    sys_patch_helpers,
    kernelcache
)
from .auto_patcher import InstallAutomaticPatchingServices


class PatchSysVolume:
    def __init__(
        self,
        model: str,
        global_constants: constants.Constants,
        hardware_details: list = None,
        target_vol: Optional[Union[str, Path]] = None,
        offline_assets_dir: Optional[Union[str, Path]] = None,
        passphrase: Optional[str] = None,
        interactive_unlock: bool = False,
        pending_update_prompt: Optional[Callable[[PendingUpdateInfo], bool]] = None,
    ) -> None:
        self.model = model
        self.constants: constants.Constants = global_constants
        self.computer = self.constants.computer

        constants_target = getattr(global_constants, "target_vol", None)
        self.target_vol: Optional[str] = (
            str(target_vol) if target_vol is not None else (str(constants_target) if constants_target else None)
        )
        constants_offline = getattr(global_constants, "offline_assets_dir", None)
        resolved_offline = offline_assets_dir if offline_assets_dir is not None else constants_offline
        self.offline_assets_dir: Optional[Path] = Path(resolved_offline) if resolved_offline else None
        self.passphrase: Optional[str] = passphrase
        self.interactive_unlock: bool = interactive_unlock
        self.pending_update_prompt = pending_update_prompt
        self.pending_update_detected: Optional[PendingUpdateInfo] = None
        self.pending_update_requires_reboot: bool = False

        self.root_supports_snapshot = utilities.check_if_root_is_apfs_snapshot()
        self.constants.root_patcher_succeeded = False # Reset Variable each time we start
        self.constants.needs_to_open_preferences = False
        self.patch_set_dictionary = {}
        self.needs_kmutil_exemptions = False # For '/Library/Extensions' rebuilds
        self.kdk_path = None
        self.metallib_path = None
        self._userspace_adhoc_patched = False
        self.relocated_kexts: list[str] = []
        self.failure_reason: str = ""
        self.restart_unsafe: bool = False
        self.rollback_performed: bool = False
        self._installed_data_kexts: list[str] = []
        self._installed_coexistence: bool = False
        self._auxkc_rebuilt: bool = False

        self._target_os = self.constants.detected_os
        self._target_os_minor = self.constants.detected_os_minor
        self._target_os_build = self.constants.detected_os_build
        self._target_os_version = self.constants.detected_os_version
        self._probed_target_os = False

        self.mount_obj = RootVolumeMount(
            self._target_os,
            target_root=self.target_vol,
            passphrase=self.passphrase,
            interactive_unlock=self.interactive_unlock,
        )
        self.is_offline_target: bool = self.mount_obj.is_offline_target

        if self.is_offline_target:
            initial_sys = self.mount_obj.volume_group.system_mount if self.mount_obj.volume_group else self.target_vol
            self._probed_target_os = self._sync_target_os_metadata(
                target_root=initial_sys,
                preboot_root=self.mount_obj.preboot_mount,
            )
            self.mount_obj.xnu_major = self._target_os
            if self._target_os >= os_data.os_data.big_sur:
                self.root_supports_snapshot = True

        self._init_pathing()

        if hardware_details is None:
            hardware_details = self._detect_hardware_details().device_properties
        self.hardware_details = hardware_details
        self._refresh_target_flags()


    def _sync_target_os_metadata(
        self,
        target_root: Optional[Union[str, Path]],
        preboot_root: Optional[Union[str, Path]] = None,
    ) -> bool:
        if not target_root or str(target_root) in ("", "/"):
            return False
        sys_ver_plist = Path(target_root) / "System/Library/CoreServices/SystemVersion.plist"
        if not sys_ver_plist.is_file():
            return False

        probe = os_probe.OSProbe(target_root=target_root, preboot_root=preboot_root)
        self._target_os = probe.detect_kernel_major()
        self._target_os_minor = probe.detect_kernel_minor()
        self._target_os_build = probe.detect_os_build()
        self._target_os_version = probe.detect_os_version()

        self.constants.detected_os = self._target_os
        self.constants.detected_os_minor = self._target_os_minor
        self.constants.detected_os_build = self._target_os_build
        self.constants.detected_os_version = self._target_os_version
        return True


    def _refresh_target_flags(self) -> None:
        self.skip_root_kmutil_requirement = (
            not self.hardware_details[HardwarePatchsetSettings.KERNEL_DEBUG_KIT_REQUIRED]
            if self._target_os >= os_data.os_data.ventura
            else False
        )
        self.requires_kdk_caching = (
            self.hardware_details[HardwarePatchsetSettings.KERNEL_DEBUG_KIT_REQUIRED]
            and self._target_os >= os_data.os_data.ventura
        )
        self.requires_metallib_caching = (
            self.hardware_details[HardwarePatchsetSettings.METALLIB_SUPPORT_PKG_REQUIRED]
            and self._target_os >= os_data.os_data.sequoia
        )


    def _detect_hardware_details(self) -> HardwarePatchsetDetection:
        return HardwarePatchsetDetection(
            self.constants,
            xnu_major=self._target_os,
            xnu_minor=self._target_os_minor,
            os_build=self._target_os_build,
            os_version=self._target_os_version,
            target_root=(self.mount_location or self.target_vol) if self.is_offline_target else None,
            target_data=self.mount_location_data if (self.is_offline_target and self.mount_location_data) else None,
            preboot_root=self.mount_obj.preboot_mount if self.is_offline_target else None,
            offline_assets_dir=self.offline_assets_dir,
        )


    def _init_pathing(self) -> None:
        """
        Initializes the pathing for root volume patching
        """
        if self.is_offline_target:
            self.mount_location_data = str(self.mount_obj.data_mount or "")
            self.mount_location = str((self.mount_obj.volume_group.system_mount if self.mount_obj.volume_group else None) or "")
        else:
            self.mount_location_data = ""
            if self.root_supports_snapshot is True:
                self.mount_location = "/System/Volumes/Update/mnt1"
            else:
                self.mount_location = ""

        self.mount_extensions = f"{self.mount_location}/System/Library/Extensions"
        self.mount_application_support = f"{self.mount_location_data}/Library/Application Support"


    def _mount_root_vol(self) -> bool:
        """
        Mount root volume
        """
        mounted_path = self.mount_obj.mount()
        if mounted_path:
            if self.is_offline_target:
                self.mount_location = str(mounted_path)
                self.mount_location_data = str(self.mount_obj.data_mount or "")
                self.mount_extensions = f"{self.mount_location}/System/Library/Extensions"
                self.mount_application_support = f"{self.mount_location_data}/Library/Application Support"
            return True

        return False


    def _unmount_root_vol(self) -> None:
        """
        Unmount root volume
        """
        logging.info("- Unmounting root volume")
        self.mount_obj.unmount(ignore_errors=True)


    def _run_sanity_checks(self) -> bool:
        """
        Run sanity check before continuing patching
        """
        logging.info("- Running sanity checks before patching")
        self.pending_update_detected = None

        mounted_system_version = Path(self.mount_location) / "System/Library/CoreServices/SystemVersion.plist"

        if not mounted_system_version.exists():
            logging.error("- Failed to find SystemVersion.plist on mounted root volume")
            return False

        try:
            with open(mounted_system_version, "rb") as f:
                mounted_data = plistlib.load(f)
            if mounted_data["ProductBuildVersion"] != self._target_os_build:
                self.pending_update_detected = PendingUpdateInfo(
                    expected_version=self._target_os_version,
                    expected_build=self._target_os_build,
                    found_version=mounted_data.get("ProductVersion"),
                    found_build=mounted_data.get("ProductBuildVersion"),
                    reason="version_mismatch",
                    is_offline_target=self.is_offline_target,
                )
                logging.error(
                    f"- SystemVersion.plist build version mismatch: found {mounted_data['ProductVersion']} ({mounted_data['ProductBuildVersion']}), expected {self._target_os_version} ({self._target_os_build})"
                    )
                logging.error("An update is in progress on your machine and patching cannot continue until it is cancelled or finished")
                return False
        except Exception:
            logging.error("- Failed to parse SystemVersion.plist")
            return False

        return True


    def _build_pending_update_handler(self) -> PendingUpdateHandler:
        snapshot_mount = (
            self.mount_obj.volume_group.system_mount
            if (self.is_offline_target and self.mount_obj.volume_group)
            else "/"
        )
        return PendingUpdateHandler(
            self.mount_obj.root_volume_identifier,
            self._target_os,
            is_offline_target=self.is_offline_target,
            data_mount=self.mount_location_data,
            snapshot_mount_path=snapshot_mount,
            purge_tool_path=self.constants.purge_pending_update_path,
        )


    def _handle_pending_update(self, pending_info: PendingUpdateInfo) -> bool:
        if self.pending_update_prompt is None or not self.root_supports_snapshot:
            return False

        if not bool(self.pending_update_prompt(pending_info)):
            logging.info("- User declined to clear pending update")
            return False

        self._unmount_root_vol()

        handler = self._build_pending_update_handler()
        if handler.purge_with_tool():
            if self._mount_root_vol() is True and self._run_sanity_checks() is True:
                logging.info("- Pending update purged successfully, continuing with root patching")
                return True
            logging.warning("- Pending update still detected after purgePendingUpdate; falling back to manual cleanup")
            self._unmount_root_vol()

        clear_result = handler.clear()

        if self._mount_root_vol() is True and self._run_sanity_checks() is True:
            logging.info("- Pending update cleared successfully, continuing with root patching")
            return True

        self._unmount_root_vol()

        if clear_result.revert_scheduled or handler.has_revert_to_snapshot_flag():
            self.pending_update_requires_reboot = True
            logging.warning("- Pending update files were cleared and the root volume is scheduled to revert on next reboot")
            logging.warning("- Please reboot your Mac and run Post-Install Root Patch again")
        else:
            logging.error("- Failed to clear pending update; cannot continue with patching")

        return False


    def _merge_kdk_with_root(self, save_hid_cs: bool = False) -> None:
        """
        Merge Kernel Debug Kit (KDK) with the root volume
        If no KDK is present, will call kdk_handler to download and install it

        Parameters:
            save_hid_cs (bool): If True, will save the HID CS file before merging KDK
                                Required for USB 1.1 downgrades on Ventura and newer
        """
        self.kdk_path = KernelDebugKitMerge(
            self.constants,
            self.mount_location,
            self.skip_root_kmutil_requirement,
            target_data_mount=self.mount_location_data,
            target_os_build=self._target_os_build,
            target_os_version=self._target_os_version,
            target_os_major=self._target_os,
            offline_assets_dir=self.offline_assets_dir,
        ).merge(save_hid_cs)


    def _record_relocated_kexts(self, relocated: object) -> None:
        """Record any kexts relocated out of /Library/Extensions and emit a clear summary warning."""
        if not isinstance(relocated, (list, tuple)):
            return
        if not hasattr(self, "relocated_kexts") or not isinstance(self.relocated_kexts, list):
            self.relocated_kexts = []
        added: list[str] = []
        for kext in relocated:
            if isinstance(kext, str) and kext not in self.relocated_kexts:
                self.relocated_kexts.append(kext)
                added.append(kext)
        if added:
            relocation_dir = f"{self.mount_location_data}/Library/Relocated Extensions"
            logging.warning(
                f"- Relocated {len(added)} incompatible kext(s) from /Library/Extensions to {relocation_dir}: {', '.join(added)}"
            )


    def _rollback_failed_patch(self) -> None:
        """
        Undo live Data-volume mutations (installed kexts, coexistence daemon, rebuilt AuxKC)
        after a failed root-patch attempt so the Data volume stays aligned with the unchanged
        root APFS snapshot.
        """
        if not self._installed_data_kexts and not self._installed_coexistence and not self._auxkc_rebuilt:
            return

        logging.warning("- Rolling back Data-volume changes from failed patch attempt")
        rollback_ok = True
        data_base = Path(self.mount_location_data) if (self.mount_location_data and self.mount_location_data != "/") else Path("/")
        extensions_dir = data_base / "Library/Extensions"

        for kext_name in list(self._installed_data_kexts):
            target = extensions_dir / kext_name
            if not (target.exists() or target.is_symlink()):
                continue
            res = subprocess_wrapper.run_as_root(
                ["/bin/rm", "-Rf", str(target)],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )
            if res.returncode != 0:
                logging.error(f"- Rollback failed to remove {target} (exit {res.returncode})")
                subprocess_wrapper.log(res)
                rollback_ok = False
        self._installed_data_kexts.clear()

        if self._installed_coexistence:
            try:
                self._clean_legacy_wireless_coexistence()
            except Exception as e:
                logging.error(f"- Rollback failed to remove legacy wireless coexistence daemon: {e}")
                rollback_ok = False
            self._installed_coexistence = False

        if self._auxkc_rebuilt and self._target_os >= os_data.os_data.ventura:
            if self.is_offline_target and not self.skip_root_kmutil_requirement:
                logging.error("- Cannot rebuild offline Auxiliary Kernel Collection after root KC modification")
                rollback_ok = False
            else:
                logging.warning("- Rebuilding Auxiliary Kernel Collection to undo partial AuxKC changes")
                # On live hosts, bind rollback AuxKC to the sealed '/' BootKC/SysKC rather than
                # the discarded shadow mount at self.mount_location.
                aux_sys_root = "" if not self.is_offline_target else self.mount_location
                aux_ok = kernelcache.AuxiliaryKernelCollection(
                    aux_sys_root,
                    mount_location_data=self.mount_location_data,
                ).rebuild()
                if aux_ok is False:
                    logging.error("- Rollback failed to rebuild Auxiliary Kernel Collection")
                    rollback_ok = False
            self._auxkc_rebuilt = False

        if rollback_ok:
            self.rollback_performed = True
        else:
            self.restart_unsafe = True


    def _unpatch_root_vol(self):
        """
        Reverts APFS snapshot and cleans up any changes made to the root and data volume
        """
        self.failure_reason = ""
        self.restart_unsafe = False
        self.rollback_performed = False
        self.relocated_kexts = []

        # Determine whether installed patches were KDK-less before reverting/deleting manifests.
        # If a KDK was used, self.mount_location holds patched BootKC/SysKC rather than stock.
        rebuild_auxkc = self.skip_root_kmutil_requirement
        root_base = Path(self.mount_location) if self.mount_location else Path("/")
        manifest_path = root_base / "System/Library/CoreServices/OpenCore-Legacy-Patcher.plist"
        if manifest_path.exists():
            try:
                with manifest_path.open("rb") as f:
                    installed_manifest = plistlib.load(f)
                if isinstance(installed_manifest, dict) and "Kernel Debug Kit Used" in installed_manifest:
                    kdk_used = installed_manifest.get("Kernel Debug Kit Used")
                    rebuild_auxkc = kdk_used in (None, "", "Not applicable")
            except Exception:
                pass

        if APFSSnapshot(self._target_os, self.mount_location).revert_snapshot() is False:
            self.failure_reason = "Failed to revert to the last sealed APFS snapshot (bless failed)."
            if self.is_offline_target:
                self._unmount_root_vol()
            return

        try:
            self._clean_skylight_plugins()
            self._clean_legacy_wireless_coexistence()
            self._delete_nonmetal_enforcement()
            self._delete_nonmetal_defaults()
            sys_patch_helpers.SysPatchHelpers(self.constants).unlock_window_server_caching(
                target_data_mount=self.mount_location_data if self.is_offline_target else None,
            )

            kc_support = kernelcache.KernelCacheSupport(
                mount_location_data=self.mount_location_data,
                detected_os=self._target_os,
                skip_root_kmutil_requirement=self.skip_root_kmutil_requirement,
                mount_location=self.mount_location,
            )
            kc_support.clean_auxiliary_kc()
            self._record_relocated_kexts(getattr(kc_support, "relocated_kexts", []))

            if self._target_os >= os_data.os_data.ventura and rebuild_auxkc:
                if kernelcache.AuxiliaryKernelCollection(
                    self.mount_location,
                    mount_location_data=self.mount_location_data,
                ).rebuild() is False:
                    self.failure_reason = "The APFS snapshot was reverted, but rebuilding the Auxiliary Kernel Collection failed."
                    self.restart_unsafe = True
                    return
        except Exception as e:
            self.failure_reason = f"The APFS snapshot was reverted, but post-revert cleanup failed: {e}"
            self.restart_unsafe = True
            logging.error(f"- {self.failure_reason}")
            return
        finally:
            if self.is_offline_target:
                self._unmount_root_vol()

        self.constants.root_patcher_succeeded = True
        logging.info("- Unpatching complete")
        logging.info("\nPlease reboot the machine for patches to take effect")


    def _rebuild_root_volume(self) -> bool:
        """
        Rebuilds the Root Volume:
        - Rebuilds the Kernel Collection
        - Updates the Preboot Kernel Cache
        - Rebuilds the dyld Shared Cache
        - Creates a new APFS Snapshot

        Returns:
            bool: True if successful, False if not
        """
        if self._rebuild_kernel_cache() is False:
            return False

        self._update_preboot_kernel_cache()
        self._rebuild_dyld_shared_cache()

        if self._create_new_apfs_snapshot() is False:
            return False

        self._unmount_root_vol()

        logging.info("- Patching complete")
        logging.info("\nPlease reboot the machine for patches to take effect")

        if self.needs_kmutil_exemptions is True:
            logging.info("Note: Apple will require you to open System Preferences -> Security to allow the new kernel extensions to be loaded")

        self.constants.root_patcher_succeeded = True

        return True


    def _rebuild_kernel_cache(self) -> bool:
        """
        Rebuilds the Kernel Cache
        """

        result = kernelcache.RebuildKernelCache(
            os_version=self._target_os,
            mount_location=self.mount_location,
            auxiliary_cache=self.needs_kmutil_exemptions,
            auxiliary_cache_only=self.skip_root_kmutil_requirement,
            mount_location_data=self.mount_location_data,
        ).rebuild()

        if result is False:
            return False

        if self.needs_kmutil_exemptions or self.skip_root_kmutil_requirement:
            self._auxkc_rebuilt = True

        if self.skip_root_kmutil_requirement is False:
            sys_patch_helpers.SysPatchHelpers(self.constants).install_rsr_repair_binary(
                mount_location=self.mount_location if self.is_offline_target else None,
                detected_os=self._target_os,
            )

        return True


    def _create_new_apfs_snapshot(self) -> bool:
        """
        Creates a new APFS snapshot of the root volume

        Returns:
            bool: True if snapshot was created, False if not
        """
        return APFSSnapshot(self._target_os, self.mount_location).create_snapshot()


    def _rebuild_dyld_shared_cache(self) -> None:
        """
        Rebuild the dyld shared cache
        Only required on Mojave and older
        """

        if self._target_os > os_data.os_data.catalina:
            return
        logging.info("- Rebuilding dyld shared cache")
        subprocess_wrapper.run_as_root_and_verify(["/usr/bin/update_dyld_shared_cache", "-root", f"{self.mount_location}/"])


    def _update_preboot_kernel_cache(self) -> None:
        """
        Update the preboot kernel cache
        Only required on Catalina
        """

        if self._target_os == os_data.os_data.catalina:
            logging.info("- Rebuilding preboot kernel cache")
            subprocess_wrapper.run_as_root_and_verify(["/usr/sbin/kcditto"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)


    def _clean_skylight_plugins(self) -> None:
        """
        Clean non-Metal's SkylightPlugins folder
        """

        if (Path(self.mount_application_support) / Path("SkyLightPlugins/")).exists():
            logging.info("- Found SkylightPlugins folder, removing old plugins")
            subprocess_wrapper.run_as_root_and_verify(["/bin/rm", "-Rf", f"{self.mount_application_support}/SkyLightPlugins"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)


    def _clean_legacy_wireless_coexistence(self) -> None:
        """
        Remove Modern Wireless coexistence daemon artifacts from Data volume
        """
        remove_file(f"{self.mount_location_data}/Library/LaunchDaemons", "org.oclp.legacycoexd.plist")
        remove_file(f"{self.mount_location_data}/Library/PrivilegedHelperTools", "legacycoexd")


    def _delete_nonmetal_enforcement(self) -> None:
        """
        Remove defaults related to forced OpenGL rendering
        Primarily for development purposes
        """
        domain = (
            str(Path(self.mount_location_data) / "Library/Preferences/com.apple.CoreDisplay")
            if (self.is_offline_target and self.mount_location_data)
            else "/Library/Preferences/com.apple.CoreDisplay"
        )
        if self.is_offline_target and not Path(f"{domain}.plist").exists():
            return

        for arg in ["useMetal", "useIOP"]:
            result = subprocess.run(["/usr/bin/defaults", "read", domain, arg], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout.decode("utf-8").strip()
            if result in ["0", "false", "1", "true"]:
                logging.info(f"- Removing non-Metal Enforcement Preference: {arg}")
                subprocess_wrapper.run_as_root(["/usr/bin/defaults", "delete", domain, arg])


    def _delete_nonmetal_defaults(self) -> None:
        skylight_defaults = [
            "Moraea_DarkMenuBar",
            "Moraea_BlurBeta",
            "Moraea.EnableSpinHack",
            "Amy.MenuBar2Beta",
            "Moraea_RimBetaDisabled",
            "Moraea_ColorWidgetDisabled",
            "Moraea_BacklightHack",
        ]
        system_domain = (
            str(Path(self.mount_location_data) / "Library/Preferences/.GlobalPreferences.plist")
            if (self.is_offline_target and self.mount_location_data)
            else "/Library/Preferences/.GlobalPreferences.plist"
        )
        domains = {
            system_domain: skylight_defaults + [
                "ShowDate",
                "InternalDebugUseGPUProcessForCanvasRenderingEnabled",
                "WebKitExperimentalUseGPUProcessForCanvasRenderingEnabled",
                "WebKitPreferences.acceleratedDrawingEnabled",
                "NSEnableAppKitMenus",
                "NSZoomButtonShowMenu",
            ],
        }
        if not self.is_offline_target:
            domains["-globalDomain"] = skylight_defaults

        for domain, keys in domains.items():
            if self.is_offline_target and not Path(domain).exists():
                continue
            for key in keys:
                result = subprocess.run(["/usr/bin/defaults", "read", domain, key], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                if result.returncode != 0:
                    continue
                logging.info(f"- Removing non-Metal Preference: {key}")
                command = ["/usr/bin/defaults", "delete", domain, key]
                if domain == system_domain:
                    subprocess_wrapper.run_as_root(command)
                else:
                    subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)


    def _write_patchset(self, patchset: dict) -> None:
        """
        Write patchset information to Root Volume

        Parameters:
            patchset (dict): Patchset information (generated by HardwarePatchsetDetection)
        """

        destination_path = f"{self.mount_location}/System/Library/CoreServices"
        file_name = "OpenCore-Legacy-Patcher.plist"
        destination_path_file = f"{destination_path}/{file_name}"
        helper = sys_patch_helpers.SysPatchHelpers(self.constants)
        temp_output_dir = tempfile.mkdtemp(prefix="ocpbp_plist_") if self.is_offline_target else None
        try:
            if helper.generate_patchset_plist(
                patchset,
                file_name,
                self.kdk_path,
                self.metallib_path,
                output_dir=temp_output_dir,
                detected_os=self._target_os,
                detected_os_minor=self._target_os_minor,
                detected_os_build=self._target_os_build,
                custom_signature_intact=not self._userspace_adhoc_patched,
            ):
                logging.info("- Writing patchset information to Root Volume")
                if Path(destination_path_file).exists():
                    subprocess_wrapper.run_as_root_and_verify(["/bin/rm", destination_path_file], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
                src_plist = helper.last_generated_plist_path or (Path(self.constants.payload_path) / file_name)
                subprocess_wrapper.run_as_root_and_verify(generate_copy_arguments(str(src_plist), destination_path), stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            else:
                raise RuntimeError("Failed to generate OpenCore-Legacy-Patcher.plist manifest")
        finally:
            if temp_output_dir:
                shutil.rmtree(temp_output_dir, ignore_errors=True)
            elif helper.last_generated_plist_path and helper.last_generated_plist_path.parent.name.startswith("ocpbp_plist_"):
                shutil.rmtree(helper.last_generated_plist_path.parent, ignore_errors=True)


    def _patch_root_vol(self):
        """
        Patch root volume
        """
        self._installed_data_kexts = []
        self._installed_coexistence = False
        self._auxkc_rebuilt = False

        logging.info(f"- Running patches for {self.model}")
        try:
            if self.patch_set_dictionary != {}:
                self._execute_patchset(self.patch_set_dictionary)
            else:
                self._execute_patchset(self._detect_hardware_details().patches)

            if (self.constants.wxpython_variant is True or self.is_offline_target) and self._target_os >= os_data.os_data.big_sur:
                needs_daemon = False
                if self.requires_kdk_caching is True or self.requires_metallib_caching is True:
                    needs_daemon = True
                InstallAutomaticPatchingServices(
                    self.constants,
                    target_data_mount=self.mount_location_data if self.is_offline_target else None,
                    preboot_mount=self.mount_obj.preboot_mount if self.is_offline_target else None,
                    offline_assets_dir=self.offline_assets_dir,
                ).install_auto_patcher_launch_agent(kdk_caching_needed=needs_daemon)

            if self._rebuild_root_volume() is False:
                if not self.failure_reason:
                    self.failure_reason = "Failed to rebuild kernel collections or seal the new APFS snapshot."
                self._rollback_failed_patch()
                self._unmount_root_vol()
        except Exception as e:
            if not self.failure_reason:
                detail = str(e).strip()
                self.failure_reason = detail if detail else f"Unexpected error during patching ({type(e).__name__})."
            logging.error("Failed to root patch the volume")
            logging.exception("Stack Trace:")
            self._rollback_failed_patch()
            self._unmount_root_vol()
            raise


    def _execute_patchset(self, required_patches: dict):
        """
        Executes provided patchset

        Parameters:
            required_patches (dict): Patchset to execute (generated by HardwarePatchsetDetection)
        """

        kc_support_obj = kernelcache.KernelCacheSupport(
            mount_location_data=self.mount_location_data,
            detected_os=self._target_os,
            skip_root_kmutil_requirement=self.skip_root_kmutil_requirement,
            mount_location=self.mount_location,
        )

        source_files_path = str(self.constants.payload_local_binaries_root_path)
        required_patches = self._preflight_checks(required_patches, source_files_path)
        angle_mac1_drivers = self._extract_angle_mac1_driver_versions(required_patches)
        helpers = sys_patch_helpers.SysPatchHelpers(self.constants)

        for patch in required_patches:
            logging.info("- Installing Patchset: " + patch)
            for method_remove in [PatchType.REMOVE_SYSTEM_VOLUME, PatchType.REMOVE_DATA_VOLUME]:
                if method_remove in required_patches[patch]:
                    for remove_patch_directory in required_patches[patch][method_remove]:
                        logging.info("- Remove Files at: " + remove_patch_directory)
                        for remove_patch_file in required_patches[patch][method_remove][remove_patch_directory]:
                            if method_remove == PatchType.REMOVE_SYSTEM_VOLUME:
                                destination_folder_path = str(self.mount_location) + remove_patch_directory
                            else:
                                destination_folder_path = str(self.mount_location_data) + remove_patch_directory
                            remove_file(destination_folder_path, remove_patch_file)


            for method_install in [PatchType.OVERWRITE_SYSTEM_VOLUME, PatchType.OVERWRITE_DATA_VOLUME, PatchType.MERGE_SYSTEM_VOLUME, PatchType.MERGE_DATA_VOLUME]:
                if method_install not in required_patches[patch]:
                    continue

                for install_patch_directory in list(required_patches[patch][method_install]):
                    logging.info(f"- Handling Installs in: {install_patch_directory}")
                    for install_file in list(required_patches[patch][method_install][install_patch_directory]):
                        source_folder_path = required_patches[patch][method_install][install_patch_directory][install_file] + install_patch_directory
                        # Check whether to source from root
                        if not required_patches[patch][method_install][install_patch_directory][install_file].startswith("/"):
                            source_folder_path = source_files_path + "/" + source_folder_path

                        if method_install in [PatchType.OVERWRITE_SYSTEM_VOLUME, PatchType.MERGE_SYSTEM_VOLUME]:
                            destination_folder_path = str(self.mount_location) + install_patch_directory
                        else:
                            if install_patch_directory == "/Library/Extensions":
                                self.needs_kmutil_exemptions = True
                                if kc_support_obj.check_kexts_needs_authentication(install_file) is True:
                                    self.constants.needs_to_open_preferences = True

                            destination_folder_path = str(self.mount_location_data) + install_patch_directory

                        updated_destination_folder_path = kc_support_obj.add_auxkc_support(install_file, source_folder_path, install_patch_directory, destination_folder_path)
                        if updated_destination_folder_path != destination_folder_path:
                            if kc_support_obj.check_kexts_needs_authentication(install_file) is True:
                                self.constants.needs_to_open_preferences = True

                        if destination_folder_path != updated_destination_folder_path:
                            # Update required_patches to reflect the new destination folder path
                            if updated_destination_folder_path not in required_patches[patch][method_install]:
                                required_patches[patch][method_install].update({updated_destination_folder_path: {}})
                            required_patches[patch][method_install][updated_destination_folder_path].update({install_file: required_patches[patch][method_install][install_patch_directory][install_file]})
                            required_patches[patch][method_install][install_patch_directory].pop(install_file)

                            destination_folder_path = updated_destination_folder_path

                        if self.is_offline_target and destination_folder_path.endswith("/Library/Extensions") and not Path(destination_folder_path).exists():
                            subprocess_wrapper.run_as_root(["/bin/mkdir", "-p", destination_folder_path], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
                        elif (
                            method_install in (PatchType.OVERWRITE_DATA_VOLUME, PatchType.MERGE_DATA_VOLUME)
                            and destination_folder_path.endswith(("/Library/PrivilegedHelperTools", "/Library/LaunchDaemons"))
                            and not Path(destination_folder_path).exists()
                        ):
                            subprocess_wrapper.run_as_root(["/bin/mkdir", "-p", destination_folder_path], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
                            if destination_folder_path.endswith("/Library/PrivilegedHelperTools"):
                                subprocess_wrapper.run_as_root(["/bin/chmod", "1755", destination_folder_path], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

                        install_new_file(source_folder_path, destination_folder_path, install_file, method_install)
                        if destination_folder_path.endswith("/Library/Extensions") and install_file.endswith(".kext"):
                            if install_file not in self._installed_data_kexts:
                                self._installed_data_kexts.append(install_file)
                        elif install_file in ("org.oclp.legacycoexd.plist", "legacycoexd"):
                            self._installed_coexistence = True

            if PatchType.EXECUTE in required_patches[patch]:
                for process in required_patches[patch][PatchType.EXECUTE]:
                    # Some processes need sudo, however we cannot directly call sudo in some scenarios
                    # Instead, call elevated funtion if string's boolean is True
                    as_root = bool(required_patches[patch][PatchType.EXECUTE][process] is True)
                    helpers.run_execute_command(
                        process,
                        as_root=as_root,
                        target_data_mount=self.mount_location_data if self.is_offline_target else None,
                    )

        target_data_mount = self.mount_location_data if self.is_offline_target else None
        if any(x in required_patches for x in ("AMD Legacy GCN", "AMD Legacy GCN Extended", "AMD Polaris", "AMD Vega", "AMD Navi")):
            helpers.unlock_window_server_caching(target_data_mount=target_data_mount)

        drivers = {
            name
            for patch in required_patches.values()
            for name in patch.get(PatchType.OVERWRITE_SYSTEM_VOLUME, {}).get("/System/Library/Extensions", {})
        }
        helpers.clear_amd_shader_caches(drivers, target_data_mount=target_data_mount)

        if "Intel Broadwell" in required_patches or "Metal 3802 Common" in required_patches:
            helpers.clear_graphics_caches(target_data_mount=target_data_mount)

        if angle_mac1_drivers:
            if helpers.install_angle_metal_compat_dylib(self.mount_location, source_files_path=source_files_path):
                self._userspace_adhoc_patched = True

        self._write_patchset(required_patches)


    @staticmethod
    def _extract_angle_mac1_driver_versions(required_patches: dict) -> dict[str, str]:
        versions: dict[str, str] = {}
        for patch_key, bundle_name, _, _ in sys_patch_helpers.SysPatchHelpers.ANGLE_MAC1_DRIVER_TARGETS:
            if patch_key not in required_patches:
                continue
            bundle_version = (
                required_patches[patch_key]
                .get(PatchType.OVERWRITE_SYSTEM_VOLUME, {})
                .get("/System/Library/Extensions", {})
                .get(bundle_name)
            )
            if bundle_version:
                versions[bundle_name] = bundle_version
        return versions


    def _resolve_metallib_support_pkg(self) -> str:
        """
        Resolves MetalLibSupportPkg
        """
        metallib_install_dir = (
            Path(self.mount_location_data) / "Library/Application Support/Dortania/MetallibSupportPkg"
            if (self.is_offline_target and self.mount_location_data)
            else None
        )
        target_vol = self.mount_location_data if (self.is_offline_target and self.mount_location_data) else None

        metallib_obj = metallib_handler.MetalLibraryObject(
            self.constants,
            self._target_os_build,
            self._target_os_version,
            metallib_install_path=metallib_install_dir,
            offline_assets_dir=self.offline_assets_dir,
            target_volume=target_vol,
        )
        if metallib_obj.success is False:
            logging.error(f"Failed to find MetalLibSupportPkg: {metallib_obj.error_msg}")
            raise Exception(f"Failed to find MetalLibSupportPkg: {metallib_obj.error_msg}")

        if metallib_obj.metallib_already_installed:
            logging.info(f"Using MetalLibSupportPkg: {metallib_obj.metallib_installed_path}")
            self.metallib_path = metallib_obj.metallib_installed_path
            return str(metallib_obj.metallib_installed_path)

        if metallib_obj.metallib_available_offline:
            if metallib_obj.install_metallib(target_volume=target_vol, metallib_install_path=metallib_install_dir) is False:
                logging.error("Failed to install offline MetalLibSupportPkg")
                raise Exception("Failed to install offline MetalLibSupportPkg")

            refreshed = metallib_handler.MetalLibraryObject(
                self.constants,
                self._target_os_build,
                self._target_os_version,
                passive=True,
                metallib_install_path=metallib_install_dir,
                offline_assets_dir=self.offline_assets_dir,
                target_volume=target_vol,
            )
            if refreshed.metallib_already_installed and refreshed.metallib_installed_path:
                logging.info(f"Using MetalLibSupportPkg: {refreshed.metallib_installed_path}")
                self.metallib_path = refreshed.metallib_installed_path
                return str(refreshed.metallib_installed_path)
            logging.error("Offline MetalLibSupportPkg failed validation after extraction")
            raise Exception("Offline MetalLibSupportPkg failed validation after extraction")

        metallib_download_obj = metallib_obj.retrieve_download()
        if not metallib_download_obj:
            logging.info(f"Using MetalLibSupportPkg: {metallib_obj.metallib_installed_path}")
            self.metallib_path = metallib_obj.metallib_installed_path
            return str(metallib_obj.metallib_installed_path)

        metallib_download_obj.download(spawn_thread=False)
        if metallib_download_obj.download_complete is False:
            error_msg = metallib_download_obj.error_msg
            logging.error(f"Could not download MetalLibSupportPkg: {error_msg}")
            raise Exception(f"Could not download MetalLibSupportPkg: {error_msg}")

        if metallib_obj.install_metallib(target_volume=target_vol, metallib_install_path=metallib_install_dir) is False:
            logging.error("Failed to install MetalLibSupportPkg")
            raise Exception("Failed to install MetalLibSupportPkg")

        # After install, check if it's present
        return self._resolve_metallib_support_pkg()


    @cache
    def _resolve_dynamic_patchset(self, variant: DynamicPatchset) -> str:
        """
        Resolves dynamic patchset to a path
        """
        if variant == DynamicPatchset.MetallibSupportPkg:
            return self._resolve_metallib_support_pkg()

        raise Exception(f"Unknown Dynamic Patchset: {variant}")


    def _preflight_checks(self, required_patches: dict, source_files_path: Path) -> dict:
        """
        Runs preflight checks before patching

        Parameters:
            required_patches (dict): Patchset dictionary (from HardwarePatchsetDetection)
            source_files_path (Path): Path to the source files (PatcherSupportPkg)

        Returns:
            dict: Updated patchset dictionary
        """

        logging.info("- Running Preflight Checks before patching")

        for patch in required_patches:
            # Check if all files are present
            for method_type in [PatchType.OVERWRITE_SYSTEM_VOLUME, PatchType.OVERWRITE_DATA_VOLUME, PatchType.MERGE_SYSTEM_VOLUME, PatchType.MERGE_DATA_VOLUME]:
                if method_type not in required_patches[patch]:
                    continue
                for install_patch_directory in required_patches[patch][method_type]:
                    for install_file in required_patches[patch][method_type][install_patch_directory]:
                        try:
                            if required_patches[patch][method_type][install_patch_directory][install_file] in DynamicPatchset:
                                required_patches[patch][method_type][install_patch_directory][install_file] = self._resolve_dynamic_patchset(required_patches[patch][method_type][install_patch_directory][install_file])
                        except TypeError:
                            pass

                        source_file = required_patches[patch][method_type][install_patch_directory][install_file] + install_patch_directory + "/" + install_file

                        # Check whether to source from root
                        if not required_patches[patch][method_type][install_patch_directory][install_file].startswith("/"):
                            source_file = source_files_path + "/" + source_file
                        if not Path(source_file).exists():
                            raise Exception(f"Failed to find {source_file}")

        # Make sure old SkyLight plugins aren't being used
        self._clean_skylight_plugins()

        # Make sure non-Metal Enforcement preferences are not present
        self._delete_nonmetal_enforcement()
        self._delete_nonmetal_defaults()

        # Make sure we clean old kexts in /L*/E* that are not in the patchset
        kc_support = kernelcache.KernelCacheSupport(
            mount_location_data=self.mount_location_data,
            detected_os=self._target_os,
            skip_root_kmutil_requirement=self.skip_root_kmutil_requirement,
            mount_location=self.mount_location,
        )
        kc_support.clean_auxiliary_kc()
        self._record_relocated_kexts(getattr(kc_support, "relocated_kexts", []))

        self._userspace_adhoc_patched = False

        # Make sure SNB kexts are compatible with the host
        if "Intel Sandy Bridge" in required_patches:
            sys_patch_helpers.SysPatchHelpers(self.constants).snb_board_id_patch(source_files_path)

        # Fix Broadwell IGC HalfPromotion, Gen8 i16 texture coordinates, and stack-call spill lowering
        if "Intel Broadwell" in required_patches:
            bdw_shared_ver = (
                required_patches["Intel Broadwell"]
                .get(PatchType.OVERWRITE_SYSTEM_VOLUME, {})
                .get("/System/Library/Extensions", {})
                .get("AppleIntelGraphicsShared.bundle", "12.7.6")
            )
            if sys_patch_helpers.SysPatchHelpers(self.constants).bdw_igc_patch(source_files_path, bundle_version=bdw_shared_ver):
                self._userspace_adhoc_patched = True

        # Ignore unsupported air.max_work_group_size metadata in Intel Haswell / Ivy Bridge libIGIL-Metal.dylib
        for intel_metal3802_key in ("Intel Haswell", "Intel Ivy Bridge"):
            if intel_metal3802_key in required_patches:
                shared_ver = (
                    required_patches[intel_metal3802_key]
                    .get(PatchType.OVERWRITE_SYSTEM_VOLUME, {})
                    .get("/System/Library/Extensions", {})
                    .get("AppleIntelGraphicsShared.bundle")
                )
                if shared_ver:
                    if sys_patch_helpers.SysPatchHelpers(self.constants).intel_igil_max_work_group_size_patch(
                        source_files_path,
                        bundle_version=shared_ver,
                    ):
                        self._userspace_adhoc_patched = True

        # Weakly link MTLGPUFamilyMac1 Metal drivers against libAngleMetalCompat.dylib
        angle_mac1_drivers = self._extract_angle_mac1_driver_versions(required_patches)
        if angle_mac1_drivers:
            angle_helpers = sys_patch_helpers.SysPatchHelpers(self.constants)
            linked_angle = angle_helpers.angle_metal_compat_link_drivers(
                source_files_path,
                angle_mac1_drivers,
            )
            if linked_angle or angle_helpers.angle_metal_compat_has_adhoc_drivers(source_files_path, angle_mac1_drivers):
                self._userspace_adhoc_patched = True

        # Update 12.7.6-GCN-Extended-25 GCN31001Compat.dylib for Tahoe texture/render-pass descriptor layouts
        if self._target_os >= os_data.os_data.tahoe and "AMD Legacy GCN Extended" in required_patches:
            gcn_bronze_ver = (
                required_patches["AMD Legacy GCN Extended"]
                .get(PatchType.OVERWRITE_SYSTEM_VOLUME, {})
                .get("/System/Library/Extensions", {})
                .get("AMDMTLBronzeDriver.bundle")
            )
            if gcn_bronze_ver == "12.7.6-GCN-Extended-25":
                if sys_patch_helpers.SysPatchHelpers(self.constants).amd_gcn_tahoe_compat_patch(
                    source_files_path,
                    bundle_version=gcn_bronze_ver,
                ):
                    self._userspace_adhoc_patched = True

        # Fix 12.5-25 AMD Vega/Navi IOConnectCallMethod selectors for 12.5-23.4 kexts
        if self._target_os >= os_data.os_data.tahoe and ("AMD Vega" in required_patches or "AMD Navi" in required_patches):
            if sys_patch_helpers.SysPatchHelpers(self.constants).amd_tahoe_selector_patch(
                source_files_path,
                patch_vega="AMD Vega" in required_patches,
                patch_navi="AMD Navi" in required_patches,
            ):
                self._userspace_adhoc_patched = True

        # Fix missed Monterey IOSurface::getPixelFormat() offset (0xa4 -> 0x80) in 12.5-23.4 AMDRadeonX5000.kext
        if (
            "AMD Vega" in required_patches
            and required_patches["AMD Vega"]
            .get(PatchType.OVERWRITE_SYSTEM_VOLUME, {})
            .get("/System/Library/Extensions", {})
            .get("AMDRadeonX5000.kext") == "12.5-23.4"
        ):
            sys_patch_helpers.SysPatchHelpers(self.constants).amd_vega_iosurface_patch(source_files_path)

        # Ensure KDK is properly installed
        self._merge_kdk_with_root(save_hid_cs=True if "Legacy USB 1.1" in required_patches else False)

        logging.info("- Finished Preflight, starting patching")

        return required_patches


    # Entry Function
    def start_patch(self):
        """
        Entry function for the patching process
        """

        self.pending_update_detected = None
        self.pending_update_requires_reboot = False
        self.failure_reason = ""
        self.restart_unsafe = False
        self.rollback_performed = False
        self.relocated_kexts = []

        logging.info("- Starting Patch Process")
        logging.info(f"- Determining Required Patch set for Darwin {self._target_os}")
        patchset_obj = self._detect_hardware_details()
        self.hardware_details = patchset_obj.device_properties
        self._refresh_target_flags()
        self.patch_set_dictionary = patchset_obj.patches

        if self.patch_set_dictionary == {} and (not self.is_offline_target or self._probed_target_os):
            logging.info("- No Root Patches required for your machine!")
            return

        if not self.is_offline_target or self._probed_target_os:
            logging.info("- Verifying whether Root Patching possible")
            if patchset_obj.can_patch is False:
                self.failure_reason = "Root patching validation failed. Check SIP, AMFI, and CoreTrustAnchor settings."
                logging.error("- Cannot continue with patching!!!")
                patchset_obj.detailed_errors()
                return

        logging.info("- Patcher is capable of patching")
        if not self.offline_assets_dir and not reroute_payloads.payloads_ready(self.constants):
            self.failure_reason = "Failed to mount OpenCore Legacy Patcher's internal payloads."
            logging.error("- Internal payloads failed to mount, cannot continue with patching!!!")
            return
        pkg_mount = PatcherSupportPkgMount(self.constants, offline_assets_dir=self.offline_assets_dir)
        if pkg_mount.mount() is False:
            self.failure_reason = "Failed to mount PatcherSupportPkg (Universal-Binaries.dmg)."
            logging.error("- Critical resources missing, cannot continue with patching!!!")
            return

        try:
            already_sanity_checked = False
            if self._mount_root_vol() is False:
                mount_blocker = (
                    self._build_pending_update_handler().detect_mount_blocker_info(
                        self._target_os_version,
                        self._target_os_build,
                    )
                    if (self.root_supports_snapshot and not self.is_offline_target)
                    else None
                )
                if mount_blocker is not None:
                    self.pending_update_detected = mount_blocker
                    logging.error("- A pending macOS update appears to be blocking the root volume mount")
                    if self._handle_pending_update(mount_blocker):
                        already_sanity_checked = True
                    else:
                        return
                else:
                    self.failure_reason = "Failed to mount the macOS root volume. Check SIP and AMFI settings."
                    logging.error("- Failed to mount root volume, cannot continue with patching!!!")
                    return

            if not already_sanity_checked and self.is_offline_target and not self._probed_target_os:
                self._probed_target_os = self._sync_target_os_metadata(
                    target_root=self.mount_location,
                    preboot_root=self.mount_obj.preboot_mount,
                )
                patchset_obj = self._detect_hardware_details()
                self.hardware_details = patchset_obj.device_properties
                self._refresh_target_flags()
                self.patch_set_dictionary = patchset_obj.patches

                if self.patch_set_dictionary == {}:
                    logging.info("- No Root Patches required for your machine!")
                    self._unmount_root_vol()
                    return
                if patchset_obj.can_patch is False:
                    self.failure_reason = "Root patching validation failed. Check SIP, AMFI, and CoreTrustAnchor settings."
                    logging.error("- Cannot continue with patching!!!")
                    patchset_obj.detailed_errors()
                    self._unmount_root_vol()
                    return

            if not already_sanity_checked and self._run_sanity_checks() is False:
                if self.pending_update_detected is not None and self._handle_pending_update(self.pending_update_detected):
                    pass
                else:
                    self._unmount_root_vol()
                    if not self.pending_update_requires_reboot:
                        self.failure_reason = "Root volume sanity checks failed (OS build mismatch or pending update)."
                        logging.error("- Failed sanity checks, cannot continue with patching!!!")
                        logging.error("- Please ensure that you do not have any updates pending")
                    return

            self._patch_root_vol()
        finally:
            if self.is_offline_target:
                if not self.constants.root_patcher_succeeded:
                    self._unmount_root_vol()
                pkg_mount.unmount()


    def start_unpatch(self) -> None:
        """
        Entry function for unpatching the root volume
        """

        logging.info("- Starting Unpatch Process")
        self.failure_reason = ""
        self.restart_unsafe = False
        self.rollback_performed = False
        self.relocated_kexts = []
        patchset_obj = self._detect_hardware_details()
        self.hardware_details = patchset_obj.device_properties
        self._refresh_target_flags()
        if (not self.is_offline_target or self._probed_target_os) and patchset_obj.can_unpatch is False:
            self.failure_reason = "Cannot revert root patches while System Integrity Protection (SIP) is enabled."
            logging.error("- Cannot continue with unpatching!!!")
            patchset_obj.detailed_errors()
            return

        if self._mount_root_vol() is False:
            self.failure_reason = "Failed to mount the macOS root volume. Check SIP and AMFI settings."
            logging.error("- Failed to mount root volume, cannot continue with unpatching!!!")
            return

        try:
            if self.is_offline_target and not self._probed_target_os:
                self._probed_target_os = self._sync_target_os_metadata(
                    target_root=self.mount_location,
                    preboot_root=self.mount_obj.preboot_mount,
                )
                patchset_obj = self._detect_hardware_details()
                self.hardware_details = patchset_obj.device_properties
                self._refresh_target_flags()
                if patchset_obj.can_unpatch is False:
                    logging.error("- Cannot continue with unpatching!!!")
                    patchset_obj.detailed_errors()
                    self._unmount_root_vol()
                    return

            self._unpatch_root_vol()
        finally:
            if self.is_offline_target and not self.constants.root_patcher_succeeded:
                self._unmount_root_vol()
