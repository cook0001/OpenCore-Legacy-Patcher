"""
pending_update.py: Detect and clear staged/pending macOS updates blocking root patching
"""

import logging
import platform
import plistlib
import subprocess
import tempfile

from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from ...datasets import os_data
from ...support import subprocess_wrapper, utilities


@dataclass
class PendingUpdateInfo:
    """
    Details about a pending or staged macOS update blocking root patching.
    """

    expected_version: str
    expected_build: str
    found_version: Optional[str] = None
    found_build: Optional[str] = None
    reason: str = "version_mismatch"
    is_offline_target: bool = False

    def summary(self) -> str:
        if self.found_version and self.found_build:
            return (
                f"macOS {self.found_version} ({self.found_build}) "
                f"pending over {self.expected_version} ({self.expected_build})"
            )
        return "Pending macOS update blocking root volume"


@dataclass
class PendingUpdateClearResult:
    """
    Outcome of attempting to clear a pending macOS update.
    """

    cleared: bool
    revert_scheduled: bool = False
    error: Optional[str] = None


class PendingUpdateHandler:
    """
    Clears staged MobileSoftwareUpdate payloads, pending update snapshots,
    and schedules root snapshot reversion so root patching can continue.
    """

    APFS_UTIL_PATH = "/System/Library/Filesystems/apfs.fs/Contents/Resources/apfs.util"
    UPDATE_PROCESSES = (
        "softwareupdated",
        "SoftwareUpdateNotificationManager",
        "SUHelperProxy",
        "com.apple.MobileSoftwareUpdate.UpdateBrainService",
    )
    MSU_SNAPSHOT_NAMES = (
        "com.apple.os.update-MSUPrepareUpdate",
        "com.apple.os.update-MSURamDiskInitial",
    )
    LIVE_UPDATE_FILES = (
        Path("/System/Volumes/Update/Update.plist"),
        Path("/System/Volumes/Update/Preflight.plist"),
        Path("/System/Library/AssetsV2/PreSoftwareUpdateAssetStaging.plist"),
    )
    LIVE_UPDATE_DIRS = (
        Path("/System/Volumes/Update/SFR"),
        Path("/System/Volumes/Update/MobileAsset/AssetsV2/com_apple_MobileAsset_MacSoftwareUpdate"),
        Path("/System/Volumes/Update/MobileAsset/AssetsV2/com_apple_MobileAsset_MacSplatSoftwareUpdate"),
        Path("/System/Volumes/Update/MobileAsset/AssetsV2/com_apple_MobileAsset_SFRSoftwareUpdate"),
    )
    LIVE_UPDATE_DIR_CONTENTS = (
        Path("/System/Volumes/Update/MobileAsset/AssetsV2/staging"),
        Path("/System/Volumes/Update/MobileAsset/AssetsV2/downloadDir"),
    )
    LIVE_UPDATE_MNT1_DIR = Path("/System/Volumes/Update/mnt1")
    DATA_UPDATE_FILES = (
        "System/Library/AssetsV2/PreSoftwareUpdateAssetStaging.plist",
    )
    DATA_UPDATE_DIRS = (
        "System/Library/AssetsV2/com_apple_MobileAsset_MacSoftwareUpdate",
        "System/Library/AssetsV2/com_apple_MobileAsset_MacSplatSoftwareUpdate",
        "System/Library/AssetsV2/com_apple_MobileAsset_SFRSoftwareUpdate",
        "private/var/db/MobileSoftwareUpdate/UpdateAssets",
    )
    DATA_UPDATE_DIR_CONTENTS = (
        "Library/Updates",
    )

    def __init__(
        self,
        root_volume_identifier: str,
        xnu_major: int,
        is_offline_target: bool = False,
        data_mount: str = "",
        snapshot_mount_path: Optional[str] = None,
        purge_tool_path: Optional[Path] = None,
    ) -> None:
        self.root_volume_identifier = root_volume_identifier
        self.xnu_major = xnu_major
        self.is_offline_target = is_offline_target
        self.data_mount = str(data_mount or "")
        self.snapshot_mount_path = snapshot_mount_path
        self.purge_tool_path: Optional[Path] = Path(purge_tool_path) if purge_tool_path is not None else None

    @staticmethod
    def _query_diskutil_plist(args: list[str]) -> Optional[dict]:
        try:
            result = subprocess.run(
                ["/usr/sbin/diskutil"] + args,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            if result.returncode != 0 or not result.stdout.strip():
                return None
            return plistlib.loads(result.stdout)
        except (OSError, subprocess.SubprocessError, plistlib.InvalidFileException, TypeError):
            return None

    @staticmethod
    def _rosetta_status() -> bool:
        try:
            result = subprocess_wrapper.run(
                ["/usr/sbin/sysctl", "-n", "sysctl.proc_translated"],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )
            if result.returncode != 0:
                return False
            return result.stdout.decode("utf-8", errors="replace").strip() == "1"
        except (OSError, subprocess.SubprocessError):
            return False

    def detect_mount_blocker_info(
        self,
        expected_version: str,
        expected_build: str,
    ) -> Optional[PendingUpdateInfo]:
        if self.is_offline_target or self.xnu_major < os_data.os_data.big_sur:
            return None

        staged_ver, staged_build = utilities.fetch_staged_update(variant="Update")
        if not staged_ver or not staged_build:
            preflight_ver, preflight_build = utilities.fetch_staged_update(variant="Preflight")
            staged_ver = staged_ver or preflight_ver
            staged_build = staged_build or preflight_build

        root_info = self._query_diskutil_plist(["info", "-plist", f"/dev/{self.root_volume_identifier}"]) or {}
        mount_point = str(root_info.get("MountPoint") or "")
        update_mount_present = mount_point.startswith("/System/Volumes/Update/")

        if staged_ver or staged_build or update_mount_present:
            return PendingUpdateInfo(
                expected_version=expected_version,
                expected_build=expected_build,
                found_version=staged_ver,
                found_build=staged_build,
                reason="mount_blocked",
                is_offline_target=False,
            )
        return None

    def _stop_update_processes(self) -> None:
        if self.is_offline_target:
            return
        logging.info("- Stopping macOS Software Update background services")
        for proc in self.UPDATE_PROCESSES:
            subprocess_wrapper.run_as_root(
                ["/usr/bin/killall", "-9", proc],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )

    def _unmount_path_with_fallback(self, mount_point: str) -> None:
        res = subprocess_wrapper.run_as_root(
            ["/sbin/umount", mount_point],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        if res.returncode != 0:
            res_force = subprocess_wrapper.run_as_root(
                ["/sbin/umount", "-f", mount_point],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )
            if res_force.returncode != 0:
                logging.warning(f"  - Unable to unmount {mount_point}")
                subprocess_wrapper.log(res_force)

    def _unmount_stale_root_mounts(self) -> None:
        root_info = self._query_diskutil_plist(["info", "-plist", f"/dev/{self.root_volume_identifier}"]) or {}
        mount_point = str(root_info.get("MountPoint") or "")
        if mount_point and mount_point != "/":
            if not self.is_offline_target:
                if mount_point.startswith("/System/Volumes/Update/"):
                    logging.info(f"- Unmounting update-staged root mount at {mount_point}")
                    self._unmount_path_with_fallback(mount_point)
            else:
                logging.info(f"- Unmounting target root mount at {mount_point}")
                self._unmount_path_with_fallback(mount_point)

        if not self.is_offline_target:
            update_dir = Path("/System/Volumes/Update")
            if update_dir.is_dir():
                for candidate in sorted(update_dir.glob("msutargetcontroller-mount-*")):
                    logging.info(f"- Cleaning up stale MSU mount at {candidate}")
                    subprocess_wrapper.run_as_root(
                        ["/sbin/umount", "-f", str(candidate)],
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                    )
                    try:
                        if candidate.exists() and candidate.is_dir() and not any(candidate.iterdir()):
                            subprocess_wrapper.run_as_root(
                                ["/bin/rmdir", str(candidate)],
                                stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT,
                            )
                    except OSError:
                        pass

    @staticmethod
    def _snapshots_match(a: dict, b: dict) -> bool:
        a_uuid = a.get("SnapshotUUID")
        b_uuid = b.get("SnapshotUUID")
        if a_uuid and b_uuid:
            return str(a_uuid).upper() == str(b_uuid).upper()
        a_name = a.get("SnapshotName")
        b_name = b.get("SnapshotName")
        return bool(a_name and b_name and a_name == b_name)

    def _get_snapshot_state(self) -> tuple[Optional[dict], list[dict]]:
        if not self.is_offline_target:
            root_info = self._query_diskutil_plist(["info", "-plist", "/"]) or {}
            snap_list_plist = self._query_diskutil_plist(["apfs", "listSnapshots", "/", "-plist"]) or {}
        else:
            snap_list_plist = self._query_diskutil_plist(
                ["apfs", "listSnapshots", f"/dev/{self.root_volume_identifier}", "-plist"]
            )
            if snap_list_plist is None and self.snapshot_mount_path:
                snap_list_plist = self._query_diskutil_plist(
                    ["apfs", "listSnapshots", self.snapshot_mount_path, "-plist"]
                )
            snap_list_plist = snap_list_plist or {}
            root_info = (
                self._query_diskutil_plist(["info", "-plist", self.snapshot_mount_path])
                if self.snapshot_mount_path
                else {}
            ) or {}

        snapshots = list(snap_list_plist.get("Snapshots") or [])
        boot_uuid = root_info.get("APFSSnapshotUUID")
        boot_name = root_info.get("APFSSnapshotName")

        target_snap = None
        if boot_uuid:
            target_snap = next(
                (s for s in snapshots if str(s.get("SnapshotUUID") or "").upper() == str(boot_uuid).upper()),
                None,
            )
        if target_snap is None and boot_name:
            target_snap = next(
                (s for s in snapshots if s.get("SnapshotName") == boot_name),
                None,
            )
        if target_snap is None:
            target_snap = next((s for s in snapshots if s.get("RootTo") is True), None)

        return target_snap, snapshots

    def has_revert_to_snapshot_flag(self) -> bool:
        _, snapshots = self._get_snapshot_state()
        return any(s.get("RevertTo") is True for s in snapshots)

    def _rebless_target_snapshot(self, target_snap: dict) -> bool:
        mount_arg = "/" if not self.is_offline_target else self.snapshot_mount_path
        if not mount_arg:
            logging.error("- Cannot re-bless target snapshot: mount path is unavailable")
            return False

        snap_uuid = target_snap.get("SnapshotUUID")
        snap_name = target_snap.get("SnapshotName")
        if not snap_uuid and not snap_name:
            logging.error("- Cannot re-bless target snapshot: snapshot identifier missing")
            return False

        args = ["/usr/sbin/bless", "--mount", str(mount_arg)]
        if platform.machine() != "arm64" and not self._rosetta_status():
            args.append("--bootefi")
        if snap_uuid:
            args += ["--snapshot", str(snap_uuid)]
        else:
            args += ["--snapshotname", str(snap_name)]

        logging.info(f"- Re-blessing active OS snapshot: {snap_name or snap_uuid}")
        result = subprocess_wrapper.run_as_root(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        if result.returncode != 0:
            logging.error("- Failed to re-bless active OS snapshot")
            subprocess_wrapper.log(result)
            return False
        return True

    def _ensure_boot_snapshot_and_delete_update_snapshots(
        self,
        target_snap: Optional[dict],
        snapshots: list[dict],
    ) -> None:
        if target_snap is None:
            logging.warning("- Could not identify active OS snapshot; skipping snapshot deletion")
            return

        other_root_to = any(
            s.get("RootTo") is True and not self._snapshots_match(s, target_snap)
            for s in snapshots
        )
        if other_root_to:
            self._rebless_target_snapshot(target_snap)

        target_xid = target_snap.get("SnapshotXID")
        target_ref = "/" if not self.is_offline_target else f"/dev/{self.root_volume_identifier}"

        for snap in snapshots:
            if self._snapshots_match(snap, target_snap):
                continue

            snap_name = str(snap.get("SnapshotName") or "")
            snap_xid = snap.get("SnapshotXID")
            is_msu_named = snap_name in self.MSU_SNAPSHOT_NAMES
            is_newer_update_snap = (
                isinstance(target_xid, int)
                and isinstance(snap_xid, int)
                and snap_xid > target_xid
                and snap_name.startswith("com.apple.os.update-")
            )
            if not (is_msu_named or is_newer_update_snap):
                continue

            snap_uuid = snap.get("SnapshotUUID")
            if not snap_uuid:
                continue

            logging.info(f"- Deleting pending update snapshot: {snap_name} ({snap_uuid})")
            res = subprocess_wrapper.run_as_root(
                ["/usr/sbin/diskutil", "apfs", "deleteSnapshot", target_ref, "-uuid", str(snap_uuid)],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )
            if res.returncode != 0:
                logging.warning(f"  - Failed to delete snapshot {snap_name}")
                subprocess_wrapper.log(res)

    def _revert_via_temp_snapshot_mount(self, snapshot_name: str) -> bool:
        if not snapshot_name:
            return False

        base_dir = Path(tempfile.mkdtemp(prefix="oclp_base_"))
        snap_dir = Path(tempfile.mkdtemp(prefix="oclp_snap_"))
        base_mounted = False
        snap_mounted = False

        try:
            base_res = subprocess_wrapper.run_as_root(
                ["/sbin/mount_apfs", "-o", "nobrowse", f"/dev/{self.root_volume_identifier}", str(base_dir)],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )
            if base_res.returncode != 0:
                logging.error("- Failed to mount base APFS volume for snapshot revert fallback")
                subprocess_wrapper.log(base_res)
                return False
            base_mounted = True

            snap_res = subprocess_wrapper.run_as_root(
                ["/sbin/mount_apfs", "-o", "nobrowse", "-s", snapshot_name, str(base_dir), str(snap_dir)],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )
            if snap_res.returncode != 0:
                logging.error(f"- Failed to mount snapshot {snapshot_name} for revert fallback")
                subprocess_wrapper.log(snap_res)
                return False
            snap_mounted = True

            revert_res = subprocess_wrapper.run_as_root(
                [self.APFS_UTIL_PATH, "-R", str(snap_dir)],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )
            if revert_res.returncode != 0:
                logging.error("- Failed to schedule snapshot revert via mounted snapshot")
                subprocess_wrapper.log(revert_res)
                return False

            subprocess_wrapper.log(revert_res)
            return True
        finally:
            if snap_mounted:
                self._unmount_path_with_fallback(str(snap_dir))
            if base_mounted:
                self._unmount_path_with_fallback(str(base_dir))
            for temp_dir in (snap_dir, base_dir):
                try:
                    if temp_dir.exists() and not any(temp_dir.iterdir()):
                        temp_dir.rmdir()
                except OSError:
                    pass

    def _schedule_snapshot_revert(self, target_snap: Optional[dict]) -> bool:
        if not Path(self.APFS_UTIL_PATH).exists():
            logging.error(f"- Missing {self.APFS_UTIL_PATH}; cannot revert APFS snapshot")
            return False

        snap_name = str(target_snap.get("SnapshotName") or "") if target_snap else ""

        if not self.is_offline_target:
            logging.info("- Reverting root volume to active OS snapshot")
            result = subprocess_wrapper.run_as_root(
                [self.APFS_UTIL_PATH, "-R", "/"],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )
            if result.returncode == 0:
                subprocess_wrapper.log(result)
                return True
            subprocess_wrapper.log(result)
            if snap_name:
                return self._revert_via_temp_snapshot_mount(snap_name)
            return False

        if self.snapshot_mount_path and Path(self.snapshot_mount_path).exists():
            info = self._query_diskutil_plist(["info", "-plist", self.snapshot_mount_path]) or {}
            if info.get("APFSSnapshot") is True:
                logging.info(f"- Reverting offline target volume via mounted snapshot at {self.snapshot_mount_path}")
                result = subprocess_wrapper.run_as_root(
                    [self.APFS_UTIL_PATH, "-R", self.snapshot_mount_path],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                )
                if result.returncode == 0:
                    subprocess_wrapper.log(result)
                    return True
                subprocess_wrapper.log(result)

        if snap_name:
            return self._revert_via_temp_snapshot_mount(snap_name)
        return False

    @staticmethod
    def _remove_path_as_root(target: Path) -> None:
        res = subprocess_wrapper.run_as_root(
            ["/bin/rm", "-rf", str(target)],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        if res.returncode != 0:
            logging.warning(f"  - Unable to remove {target}")
            subprocess_wrapper.log(res)

    def _clear_dir_contents(self, directory: Path) -> None:
        if not directory.is_dir():
            return
        try:
            children = list(directory.iterdir())
        except OSError as exc:
            logging.warning(f"  - Unable to inspect {directory}: {exc}")
            return
        for child in children:
            self._remove_path_as_root(child)

    def _remove_staged_update_files(self) -> None:
        logging.info("- Removing staged macOS update files and asset caches")
        if not self.is_offline_target:
            for path in self.LIVE_UPDATE_FILES + self.LIVE_UPDATE_DIRS:
                if path.exists() or path.is_symlink():
                    self._remove_path_as_root(path)
            for directory in self.LIVE_UPDATE_DIR_CONTENTS:
                self._clear_dir_contents(directory)
            mnt1 = self.LIVE_UPDATE_MNT1_DIR
            if not mnt1.exists():
                subprocess_wrapper.run_as_root(
                    ["/bin/mkdir", "-p", str(mnt1)],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                )

        data_base = (
            Path("/")
            if not self.is_offline_target
            else (Path(self.data_mount) if self.data_mount else None)
        )
        if data_base is not None:
            for rel in self.DATA_UPDATE_FILES + self.DATA_UPDATE_DIRS:
                target = data_base / rel
                if target.exists() or target.is_symlink():
                    self._remove_path_as_root(target)
            for rel in self.DATA_UPDATE_DIR_CONTENTS:
                self._clear_dir_contents(data_base / rel)

    def purge_with_tool(self) -> bool:
        """
        Attempt to purge a pending macOS update via purgePendingUpdate (MSUPurgeSuspendedUpdate).
        Must run before update daemons are stopped so MobileSoftwareUpdate XPC remains available.
        """
        if self.is_offline_target or self.xnu_major < os_data.os_data.big_sur:
            return False
        if self.purge_tool_path is None or not self.purge_tool_path.is_file():
            logging.warning("- purgePendingUpdate binary unavailable; skipping tool-based purge")
            return False

        logging.info("- Attempting to purge pending macOS update via purgePendingUpdate")
        try:
            result = subprocess_wrapper.run_as_root(
                [str(self.purge_tool_path)],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            logging.warning(f"- Failed to execute purgePendingUpdate: {exc}")
            return False

        if result.returncode == 0:
            if result.stdout:
                output = result.stdout.decode("utf-8", errors="replace") if isinstance(result.stdout, bytes) else str(result.stdout)
                for line in output.splitlines():
                    stripped = line.strip()
                    if stripped:
                        logging.info(f"  - {stripped}")
            return True

        logging.warning(f"- purgePendingUpdate exited with status {result.returncode}")
        subprocess_wrapper.log(result)
        return False

    def clear(self) -> PendingUpdateClearResult:
        logging.info("- Clearing pending macOS update")
        self._stop_update_processes()
        self._unmount_stale_root_mounts()
        target_snap, snapshots = self._get_snapshot_state()
        self._ensure_boot_snapshot_and_delete_update_snapshots(target_snap, snapshots)
        reverted = self._schedule_snapshot_revert(target_snap)
        self._remove_staged_update_files()
        return PendingUpdateClearResult(
            cleared=reverted,
            revert_scheduled=reverted,
            error=None if reverted else "Failed to revert root volume snapshot",
        )
