"""
updates.py: Check for OpenCore Legacy Patcher binary updates

Call check_binary_updates() to determine if any updates are available
Returns dict with Link and Version of the latest binary update if available
"""

import logging
import requests

from typing import Optional, Union
from packaging import version

from . import global_settings, network_handler

from .. import constants


REPO_LATEST_RELEASE_URL: str = "https://api.github.com/repos/cook0001/OpenCore-Legacy-Patcher/releases/latest"


class CheckBinaryUpdates:
    def __init__(self, global_constants: constants.Constants) -> None:
        self.constants: constants.Constants = global_constants
        try:
            self.binary_version = version.parse(self.constants.patcher_version)
        except version.InvalidVersion:
            assert self.constants.special_build is True, "Invalid version number for binary"
            # Special builds will not have a proper version number
            self.binary_version = version.parse("0.0.0")

        self.latest_details = None
        self.last_error: Optional[str] = None

    @classmethod
    def should_auto_check(
        cls,
        global_constants: constants.Constants,
        settings: Optional[global_settings.GlobalEnviromentSettings] = None,
    ) -> bool:
        if global_constants.special_build is True:
            return False
        env_settings = settings or global_settings.GlobalEnviromentSettings()
        return env_settings.read_property("IgnoreAppUpdates") is not True

    @classmethod
    def is_version_skipped(
        cls,
        target_version: Union[str, version.Version],
        settings: Optional[global_settings.GlobalEnviromentSettings] = None,
    ) -> bool:
        env_settings = settings or global_settings.GlobalEnviromentSettings()
        skipped = env_settings.read_property("SkippedAppVersion")
        return isinstance(skipped, str) and skipped == str(target_version)

    @classmethod
    def skip_version(
        cls,
        target_version: Union[str, version.Version],
        settings: Optional[global_settings.GlobalEnviromentSettings] = None,
    ) -> None:
        env_settings = settings or global_settings.GlobalEnviromentSettings()
        env_settings.write_property("SkippedAppVersion", str(target_version))

    @classmethod
    def clear_skipped_version(
        cls,
        settings: Optional[global_settings.GlobalEnviromentSettings] = None,
    ) -> None:
        env_settings = settings or global_settings.GlobalEnviromentSettings()
        env_settings.delete_property("SkippedAppVersion")

    def check_if_newer(self, version: Union[str, version.Version]) -> bool:
        """
        Check if the provided version is newer than the local version

        Parameters:
            version (str): Version to compare against

        Returns:
            bool: True if the provided version is newer, False if not
        """
        if self.constants.special_build is True:
            return False

        return self._check_if_build_newer(version, self.binary_version)

    def _check_if_build_newer(self, first_version: Union[str, version.Version], second_version: Union[str, version.Version]) -> bool:
        """
        Check if the first version is newer than the second version

        Parameters:
            first_version_str (str): First version to compare against (generally local)
            second_version_str (str): Second version to compare against (generally remote)

        Returns:
            bool: True if first version is newer, False if not
        """

        if not isinstance(first_version, version.Version):
            try:
                first_version = version.parse(first_version)
            except version.InvalidVersion:
                # Special build > release build: assume special build is newer
                return True

        if not isinstance(second_version, version.Version):
            try:
                second_version = version.parse(second_version)
            except version.InvalidVersion:
                # Release build > special build: assume special build is newer
                return False

        if first_version == second_version:
            if not (self.constants.commit_info[0] or "").startswith("refs/tags"):
                # Check for nightly builds
                return True

        return first_version > second_version

    def check_binary_updates(self, force: bool = False) -> Optional[dict]:
        """
        Check if any updates are available for the OpenCore Legacy Patcher binary

        Returns:
            dict: Dictionary with Link and Version of the latest binary update if available
        """

        self.last_error = None

        if self.constants.special_build is True:
            # Special builds do not get updates through the updater
            return None

        if self.latest_details and not force:
            # We already checked
            return self.latest_details

        release_api_url = getattr(self.constants, "repo_releases_api", REPO_LATEST_RELEASE_URL)
        response = network_handler.NetworkUtilities().get(release_api_url)
        if response is None:
            self.last_error = "No response from update server"
            return None

        status_code = getattr(response, "status_code", None)
        if isinstance(status_code, int) and status_code != 200:
            self.last_error = f"HTTP {status_code}"
            return None

        try:
            data_set = response.json()
        except (ValueError, requests.exceptions.RequestException) as error:
            self.last_error = str(error)
            return None

        if not isinstance(data_set, dict) or "tag_name" not in data_set:
            self.last_error = "Invalid release metadata"
            return None

        # The release marked as latest will always be stable, and thus, have a proper version number
        # But if not, let's not crash the program
        try:
            latest_remote_version = version.parse(data_set["tag_name"])
        except version.InvalidVersion:
            self.last_error = "Invalid version tag"
            return None

        if not self._check_if_build_newer(latest_remote_version, self.binary_version):
            return None

        preferred_names = (
            ("OpenCore-Patcher-OCPBP.pkg", "OpenCore-Patcher.pkg")
            if getattr(self.constants, "ocpbp_bundled_build", False)
            else ("OpenCore-Patcher.pkg",)
        )
        assets_by_name = {}
        for asset in data_set.get("assets", []):
            logging.info(f"Found asset: {asset['name']}")
            assets_by_name[asset["name"]] = asset

        changelog = (data_set.get("body") or "").split("## Asset Information")[0].strip()

        for target_name in preferred_names:
            asset = assets_by_name.get(target_name)
            if asset is not None:
                self.latest_details = {
                    "Name": asset["name"],
                    "Version": latest_remote_version,
                    "Link": asset["browser_download_url"],
                    "Github Link": f"{self.constants.repo_link}/releases/tag/{latest_remote_version}",
                    "Changelog": changelog,
                }
                return self.latest_details

        return None


def _pick_release_asset_url(release: dict, preferred_names: tuple[str, ...]) -> Optional[str]:
    if not isinstance(release, dict) or release.get("draft") is True:
        return None
    assets_by_name = {}
    for asset in release.get("assets") or []:
        if isinstance(asset, dict) and asset.get("name") and asset.get("browser_download_url"):
            assets_by_name[asset["name"]] = asset["browser_download_url"]
    for name in preferred_names:
        if name in assets_by_name:
            return assets_by_name[name]
    return None


def resolve_autopkg_assets_url(
    global_constants: constants.Constants,
    prefer_ocpbp: bool = False,
) -> Optional[str]:
    """
    Resolve a reachable AutoPkg-Assets.pkg download URL in priority order:
      1. Exact tag / release URL configured on constants
      2. Nightly workflow artifact URL (nightly.link)
      3. GitHub Releases API: latest stable release, then newest non-draft release
         (including prereleases) carrying the requested asset.
    """
    if prefer_ocpbp:
        direct_candidates = [
            global_constants.installer_pkg_url_ocpbp,
            global_constants.installer_pkg_url,
            global_constants.installer_pkg_url_ocpbp_nightly,
            global_constants.installer_pkg_url_nightly,
        ]
        preferred_names = ("AutoPkg-Assets-OCPBP.pkg", "AutoPkg-Assets.pkg")
    else:
        direct_candidates = [
            global_constants.installer_pkg_url,
            global_constants.installer_pkg_url_nightly,
        ]
        preferred_names = ("AutoPkg-Assets.pkg",)

    for candidate in direct_candidates:
        if candidate and network_handler.NetworkUtilities(candidate).validate_link():
            logging.info(f"Resolved AutoPkg-Assets URL directly: {candidate}")
            return candidate

    net = network_handler.NetworkUtilities()

    latest_api = getattr(global_constants, "repo_releases_api", REPO_LATEST_RELEASE_URL)
    latest_resp = net.get(latest_api)
    if latest_resp is not None and getattr(latest_resp, "status_code", None) == 200:
        try:
            latest_data = latest_resp.json()
            url = _pick_release_asset_url(latest_data, preferred_names)
            if url:
                logging.info(f"Resolved AutoPkg-Assets URL from latest release ({latest_data.get('tag_name')}): {url}")
                return url
        except (ValueError, requests.exceptions.RequestException):
            pass

    list_api = getattr(
        global_constants,
        "repo_releases_list_api",
        f"https://api.github.com/repos/{global_constants.repo_slug}/releases?per_page=10",
    )
    list_resp = net.get(list_api)
    if list_resp is not None and getattr(list_resp, "status_code", None) == 200:
        try:
            releases = list_resp.json()
        except (ValueError, requests.exceptions.RequestException):
            releases = []
        if isinstance(releases, list):
            for target_name in preferred_names:
                for release in releases:
                    if not isinstance(release, dict) or release.get("draft") is True:
                        continue
                    url = _pick_release_asset_url(release, (target_name,))
                    if url:
                        logging.info(f"Resolved AutoPkg-Assets URL from release {release.get('tag_name')}: {url}")
                        return url

    return None
