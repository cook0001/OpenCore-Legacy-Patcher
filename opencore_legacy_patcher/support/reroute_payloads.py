"""
reroute_payloads.py: Reroute binaries to tmp directory, and mount a disk image of the payloads
Implements a shadowfile to avoid direct writes to the dmg
"""

import atexit
import os
import plistlib
import tempfile
import subprocess
import time

import logging

from pathlib import Path
from typing import Optional

from . import subprocess_wrapper

from .. import constants


_ATTACH_RETRY_DELAYS_SEC = (0.5, 1.0, 2.0)


def payloads_in_app_bundle(global_constants: constants.Constants) -> bool:
    """
    Whether a compiled app build still has payload_path pointing inside its own
    signed app bundle (i.e. payloads.dmg has not been mounted to a temp overlay).
    """
    if global_constants.wxpython_variant is not True or global_constants.launcher_script:
        return False
    bundle_payloads = Path(global_constants.original_path) / "payloads"
    current_payloads = Path(global_constants.payload_path)
    try:
        return current_payloads.resolve() == bundle_payloads.resolve()
    except OSError:
        return current_payloads == bundle_payloads


def payloads_ready(global_constants: constants.Constants) -> bool:
    """
    Whether internal payloads are available (source tree directly, an explicit
    external payloads dir, or a mounted payloads.dmg outside the signed app bundle).
    """
    if global_constants.wxpython_variant is not True or global_constants.launcher_script:
        return True
    if payloads_in_app_bundle(global_constants):
        return False
    return Path(global_constants.payload_kexts_path).exists()


class RoutePayloadDiskImage:

    def __init__(self, global_constants: constants.Constants) -> None:
        self.constants: constants.Constants = global_constants
        self.temp_dir: Optional[tempfile.TemporaryDirectory] = None
        self._mounted: bool = False
        self._unmounted: bool = False
        self.constants._payload_router = self

        self._setup_tmp_disk_image()


    def _candidate_payload_roots(self) -> list[Path]:
        roots: list[Path] = []
        if getattr(self.constants, "offline_assets_dir", None):
            roots.append(Path(self.constants.offline_assets_dir))
        if getattr(self.constants, "launcher_binary", None):
            try:
                roots.append(Path(self.constants.launcher_binary).resolve().parent)
            except OSError:
                roots.append(Path(self.constants.launcher_binary).parent)
        if getattr(self.constants, "original_path", None):
            roots.append(Path(self.constants.original_path))

        deduped: list[Path] = []
        seen: set[str] = set()
        for root in roots:
            key = str(root)
            if key not in seen:
                seen.add(key)
                deduped.append(root)
        return deduped


    def _resolve_external_payload_dir(self) -> Optional[Path]:
        for root in self._candidate_payload_roots():
            candidate = root / "payloads"
            if candidate.is_dir():
                return candidate
        return None


    def _resolve_payload_dmg(self) -> Optional[Path]:
        for root in self._candidate_payload_roots():
            candidate = root / "payloads.dmg"
            if candidate.is_file():
                return candidate
        if self.constants.payload_path_dmg.is_file():
            return self.constants.payload_path_dmg
        return None


    def _setup_tmp_disk_image(self) -> None:
        """
        Initialize temp directory and resolve external payloads or mount payloads.dmg.
        Create overlay for patcher to write to when running as a compiled binary.
        """

        if not self.constants.launcher_script:
            bundled_payloads = self._resolve_external_payload_dir()
            if bundled_payloads is not None:
                self.constants.payload_path = bundled_payloads
                self.temp_dir = tempfile.TemporaryDirectory()
                self.constants._payload_temp_dir = self.temp_dir
                self.constants.current_path = Path(self.temp_dir.name)
                downloads_dir = self.constants.current_path / Path("downloads")
                downloads_dir.mkdir(parents=True, exist_ok=True)
                self.constants._download_path_override = downloads_dir
                logging.info(f"Using payloads directory: {bundled_payloads} (build workspace: {self.constants.current_path})")
                return

            payload_dmg = self._resolve_payload_dmg()
            if payload_dmg is None:
                logging.info("payloads.dmg not found; skipping payload disk image mount")
                return

            logging.info("Running in compiled binary, switching to tmp directory")
            self.temp_dir = tempfile.TemporaryDirectory()
            self.constants._payload_temp_dir = self.temp_dir
            self.constants.current_path = Path(self.temp_dir.name)
            downloads_dir = self.constants.current_path / Path("downloads")
            downloads_dir.mkdir(parents=True, exist_ok=True)
            self.constants._download_path_override = downloads_dir
            logging.info(f"New payloads location: {self.temp_dir.name}")
            logging.info("Creating payloads directory")
            mount_point = Path(self.temp_dir.name) / "payloads"
            shadow_path = Path(self.temp_dir.name) / "payloads_overlay"
            mount_point.mkdir(parents=True, exist_ok=True)
            self._unmount_active_dmgs(unmount_all_active=False)

            output = None
            # Early-boot root contexts (e.g. LaunchDaemons) can race diskarbitrationd;
            # interactive non-root runs attempt attach once and keep writable staging.
            attempts = len(_ATTACH_RETRY_DELAYS_SEC) + 1 if os.geteuid() == 0 else 1
            for attempt in range(attempts):
                output = subprocess.run(
                    [
                        "/usr/bin/hdiutil", "attach", "-noverify", str(payload_dmg),
                        "-mountpoint", str(mount_point),
                        "-nobrowse",
                        "-shadow", str(shadow_path),
                        "-stdinpass",
                    ],
                    input=b"password\0",
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                )
                if output.returncode == 0:
                    break
                if attempt + 1 < attempts:
                    delay = _ATTACH_RETRY_DELAYS_SEC[attempt]
                    logging.warning(
                        f"Failed to mount payloads.dmg (attempt {attempt + 1}/{attempts}, exit {output.returncode}); retrying in {delay}s"
                    )
                    self._unmount_active_dmgs(unmount_all_active=False)
                    time.sleep(delay)

            if output is not None and output.returncode == 0:
                logging.info("Mounted payloads.dmg")
                self._mounted = True
                self.constants.payload_mount_error = ""
                self.constants.payload_path = mount_point
                atexit.register(self.unmount)
            else:
                self.constants.payload_mount_error = (
                    output.stdout.decode("utf-8", errors="replace").strip()
                    if output is not None and isinstance(output.stdout, bytes)
                    else str(getattr(output, "stdout", "") or "").strip()
                )
                logging.error("Failed to mount payloads.dmg")
                if output is not None:
                    subprocess_wrapper.log(output)
                self._unmount_active_dmgs(unmount_all_active=False)


    def unmount(self) -> None:
        """
        Idempotently unmount this process's personal payloads.dmg mount.
        """
        if not self._mounted or self._unmounted:
            return
        self._unmounted = True
        self._unmount_active_dmgs(unmount_all_active=False)


    def _unmount_active_dmgs(self, unmount_all_active: bool = True) -> None:
        """
        Unmounts disk images associated with OCLP

        Finds all DMGs that are mounted, and forcefully unmount them
        If our disk image was previously mounted, we need to unmount it to use again
        This can happen if we crash during a previous session, however 'atexit' should hopefully avoid this

        Parameters:
            unmount_all_active (bool): If True, unmount all active DMGs, otherwise only unmount our own DMG
        """

        try:
            res = subprocess.run(
                ["/usr/bin/hdiutil", "info", "-plist"],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=15,
            )
            if res.returncode != 0 or not res.stdout:
                return
            dmg_info = plistlib.loads(res.stdout)
        except (OSError, subprocess.SubprocessError, plistlib.InvalidFileException) as e:
            logging.warning(f"Failed to query attached disk images: {e}")
            return

        temp_dir_variants: set[str] = set()
        if self.temp_dir is not None:
            temp_dir_variants.add(self.temp_dir.name)
            try:
                temp_dir_variants.add(str(Path(self.temp_dir.name).resolve()))
            except OSError:
                pass

        for variant in ["DortaniaInternalResources.dmg", "Universal-Binaries.dmg", "payloads.dmg"]:
            for image in dmg_info.get("images", []):
                image_path = image.get("image-path", "")
                entities = image.get("system-entities") or []
                if not entities or "dev-entry" not in entities[0]:
                    continue
                if image_path.endswith(variant):
                    if unmount_all_active is False:
                        if not temp_dir_variants:
                            continue
                        shadow = image.get("shadow-path", "")
                        if shadow and any(td in shadow for td in temp_dir_variants):
                            logging.info(f"Unmounting personal {variant}")
                            subprocess.run(
                                ["/usr/bin/hdiutil", "detach", entities[0]["dev-entry"], "-force"],
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            )
                    else:
                        logging.info(f"Unmounting {variant} at: {entities[0]['dev-entry']}")
                        subprocess.run(
                            ["/usr/bin/hdiutil", "detach", entities[0]["dev-entry"], "-force"],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                        )
