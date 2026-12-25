"""
updates.py: Check for OpenCore Legacy Patcher binary updates

Call check_binary_updates() to determine if any updates are available
Returns dict with Link and Version of the latest binary update if available
"""

import logging
import re
import sys
from datetime import datetime
import requests

from typing import Optional, Union
from packaging import version

from . import global_settings, network_handler

from .. import constants


REPO_LATEST_RELEASE_URL: str = "https://api.github.com/repos/cook0001/OpenCore-Legacy-Patcher/releases/latest"

_PATCHCRAFT_TAG_RE = re.compile(
    r"^v?(?P<base>\d+(?:\.\d+)*)"
    r"(?:[-.]rc\.?(?P<rc>\d+))?"
    r"-patchcraft\.(?P<pc>\d+)"
    r"(?:-ocpbp\.(?P<ocpbp>\d+))?$",
    re.IGNORECASE,
)
_LEADING_VERSION_RE = re.compile(r"^v?(?P<base>\d+(?:\.\d+)*)")
_COMMIT_URL_SHA_RE = re.compile(r"/commit/([0-9a-f]{7,40})(?:$|[/?#])", re.IGNORECASE)
_HEX_SHA_RE = re.compile(r"^[0-9a-f]{7,40}$", re.IGNORECASE)
_HTML_TOKEN_RE = re.compile(r"(<[^>]+>)")
_SKIP_LINKIFY_TAG_RE = re.compile(r"^<\s*(/)?\s*(a|code|pre|script|style)(?=[\s/>])", re.IGNORECASE)
_OPEN_ANCHOR_RE = re.compile(r"^<a(?=\s|>)", re.IGNORECASE)
_BARE_URL_RE = re.compile(r"(https?://[^\s<>\"']+)")
_HTML_ENTITY_END_RE = re.compile(r"&(?:[a-zA-Z]+|#\d+|#x[0-9a-fA-F]+);$")


def _is_pr_branch(branch_ref: Optional[str]) -> bool:
    return isinstance(branch_ref, str) and branch_ref.strip().startswith("refs/pull/")


def _parse_iso_datetime(value: Optional[str]) -> Optional[datetime]:
    """
    Parse a timezone-aware ISO-8601 (or Info.plist Commit Date) timestamp.
    Bare dates (YYYY-MM-DD) and naive timestamps return None to avoid
    false-positive suppression in date-only metadata or legacy tests.
    """
    if not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw or ("T" not in raw and ":" not in raw):
        return None
    if raw.endswith("Z") or raw.endswith("z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        # Handle git/Info.plist format like "2026-12-23 11:27:06 +0000"
        for fmt in ("%Y-%m-%d %H:%M:%S %z", "%Y-%m-%d %H:%M:%S%z"):
            try:
                dt = datetime.strptime(raw, fmt)
                break
            except ValueError:
                dt = None
        if dt is None:
            return None
    if dt.tzinfo is None:
        return None
    return dt


def is_test_release_tag(tag_name: Optional[str]) -> bool:
    return isinstance(tag_name, str) and "-test" in tag_name.strip().lower()


def parse_release_version(
    value: Union[str, version.Version],
    *,
    allow_test_tag: bool = False,
) -> Optional[tuple[version.Version, int, int]]:
    """
    Parse a PEP 440 version or PatchCraft fork tag (e.g. 3.0.0-patchcraft.7 or
    legacy 3.0.0-rc.5-patchcraft.6-ocpbp.1) into a comparable
    (base_version, patchcraft_revision, ocpbp_revision) key.
    """
    if isinstance(value, version.Version):
        return (value, 0, 0)
    if not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw:
        return None
    if is_test_release_tag(raw):
        if not allow_test_tag:
            return None
        match = _LEADING_VERSION_RE.match(raw)
        if not match:
            return None
        try:
            return (version.parse(match.group("base")), sys.maxsize, 0)
        except version.InvalidVersion:
            return None

    match = _PATCHCRAFT_TAG_RE.match(raw)
    if match:
        try:
            base = version.parse(match.group("base"))
        except version.InvalidVersion:
            return None
        return (base, int(match.group("pc")), int(match.group("ocpbp") or 0))

    try:
        return (version.parse(raw), 0, 0)
    except version.InvalidVersion:
        return None


def _display_version(raw_tag: str) -> Union[version.Version, str]:
    try:
        return version.parse(raw_tag)
    except version.InvalidVersion:
        return raw_tag


def _is_fork_or_prerelease_tag(raw_tag: str) -> bool:
    lower = raw_tag.strip().lower()
    return "-patchcraft." in lower or "-rc." in lower or "-test" in lower


def is_tagged_release(commit_info: Optional[tuple]) -> bool:
    if not commit_info:
        return False
    branch_ref = (commit_info[0] or "").strip() if isinstance(commit_info[0], str) else ""
    if branch_ref.startswith("refs/tags/"):
        return bool(branch_ref.removeprefix("refs/tags/").strip())
    if branch_ref and _is_fork_or_prerelease_tag(branch_ref):
        return parse_release_version(branch_ref, allow_test_tag=True) is not None
    return False


def format_current_version(global_constants: constants.Constants) -> str:
    commit_info = getattr(global_constants, "commit_info", None)
    branch_ref = (commit_info[0] or "").strip() if commit_info and isinstance(commit_info[0], str) else ""
    if branch_ref.startswith("refs/tags/"):
        tag = branch_ref.removeprefix("refs/tags/").strip()
        if tag:
            return tag
    elif branch_ref and _is_fork_or_prerelease_tag(branch_ref):
        if parse_release_version(branch_ref, allow_test_tag=True) is not None:
            return branch_ref
    return f"{global_constants.patcher_version} (Nightly)"


def _linkify_text_urls(text: str) -> str:
    def _replace(match: re.Match) -> str:
        raw = match.group(1)
        url = raw
        while url:
            if url[-1] in ".,:!?" or (url[-1] == ";" and not _HTML_ENTITY_END_RE.search(url)):
                url = url[:-1]
                continue
            if url[-1] == ")" and url.count(")") > url.count("("):
                url = url[:-1]
                continue
            if url[-1] == "]" and url.count("]") > url.count("["):
                url = url[:-1]
                continue
            break
        if not url or url in ("http://", "https://"):
            return raw
        trailing = raw[len(url):]
        return f'<a target="_blank" rel="noopener noreferrer" href="{url}">{url}</a>{trailing}'

    return _BARE_URL_RE.sub(_replace, text)


def render_changelog_html(changelog: str, css: str = "") -> str:
    """
    Render GitHub release markdown to HTML for update WebViews, auto-linking
    bare URLs in plain text without touching existing anchors or code blocks.
    """
    import markdown2

    rendered = markdown2.markdown(
        changelog,
        extras=["tables", "fenced-code-blocks", "strike"],
    )
    tokens = _HTML_TOKEN_RE.split(rendered)
    skip_depth = 0
    out: list[str] = []
    for token in tokens:
        if not token:
            continue
        if token.startswith("<"):
            tag_match = _SKIP_LINKIFY_TAG_RE.match(token)
            if tag_match:
                is_closing = bool(tag_match.group(1))
                is_self_closing = token.rstrip().endswith("/>")
                if is_closing:
                    skip_depth = max(0, skip_depth - 1)
                elif not is_self_closing:
                    skip_depth += 1
            if _OPEN_ANCHOR_RE.match(token) and not re.search(r"\btarget\s*=", token, re.IGNORECASE):
                token = _OPEN_ANCHOR_RE.sub('<a target="_blank" rel="noopener noreferrer"', token, count=1)
            out.append(token)
        else:
            out.append(_linkify_text_urls(token) if skip_depth == 0 else token)

    html_body = "".join(out)
    return (
        "<html><head>"
        "<meta charset='utf-8'>"
        "<meta name='color-scheme' content='light dark'>"
        f"<style>{css}</style>"
        f"</head><body class='markdown-body'>{html_body}</body></html>"
    )


class CheckBinaryUpdates:
    def __init__(self, global_constants: constants.Constants) -> None:
        self.constants: constants.Constants = global_constants
        try:
            self.binary_version = version.parse(self.constants.patcher_version)
        except version.InvalidVersion:
            assert self.constants.special_build is True, "Invalid version number for binary"
            # Special builds will not have a proper version number
            self.binary_version = version.parse("0.0.0")

        self.local_version: Union[str, version.Version] = self._resolve_local_version()
        self.latest_details = None
        self.last_error: Optional[str] = None

    def _resolve_local_version(self) -> Union[str, version.Version]:
        branch_ref = (self.constants.commit_info[0] or "").strip() if self.constants.commit_info else ""
        if branch_ref.startswith("refs/tags/"):
            tag = branch_ref.removeprefix("refs/tags/").strip()
            if tag and parse_release_version(tag, allow_test_tag=True) is not None:
                return tag
        elif branch_ref and _is_fork_or_prerelease_tag(branch_ref):
            if parse_release_version(branch_ref, allow_test_tag=True) is not None:
                return branch_ref
        return self.binary_version

    def _release_is_older_or_same_as_local_commit(self, release_data: dict, candidate_tag: str) -> bool:
        """
        Prevent untagged dev/main builds from offering a downgrade to an older
        or identical release on the same base version.
        """
        if not isinstance(release_data, dict) or not self.constants.commit_info:
            return False
        if isinstance(self.local_version, str):
            return False
        branch_ref = (self.constants.commit_info[0] or "").strip()
        if not branch_ref or branch_ref.startswith("refs/tags/"):
            return False

        first_key = parse_release_version(candidate_tag, allow_test_tag=False)
        if first_key is None or first_key[0] != self.binary_version:
            return False

        # SHA match between Commit URL and release target_commitish
        commit_url = (self.constants.commit_info[2] or "").strip() if len(self.constants.commit_info) > 2 else ""
        target_sha = str(release_data.get("target_commitish") or "").strip()
        sha_match = _COMMIT_URL_SHA_RE.search(commit_url)
        if sha_match and _HEX_SHA_RE.match(target_sha):
            local_sha = sha_match.group(1).lower()
            remote_sha = target_sha.lower()
            if local_sha.startswith(remote_sha) or remote_sha.startswith(local_sha):
                return True

        # Timezone-aware timestamp comparison (Commit Date vs published_at/created_at)
        commit_date = self.constants.commit_info[1] if len(self.constants.commit_info) > 1 else None
        local_dt = _parse_iso_datetime(commit_date)
        release_ts = release_data.get("published_at") or release_data.get("created_at")
        release_dt = _parse_iso_datetime(release_ts)
        if local_dt is not None and release_dt is not None and local_dt >= release_dt:
            return True

        return False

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

        return self._check_if_build_newer(version, self.local_version)

    def _check_if_build_newer(self, first_version: Union[str, version.Version], second_version: Union[str, version.Version]) -> bool:
        """
        Check if the first version is newer than the second version

        Parameters:
            first_version (str | Version): First version to compare against (generally remote)
            second_version (str | Version): Second version to compare against (generally local)

        Returns:
            bool: True if first version is newer, False if not
        """

        first_key = parse_release_version(first_version, allow_test_tag=False)
        if first_key is None:
            if is_test_release_tag(first_version if isinstance(first_version, str) else None):
                return False
            # Special build > release build: assume special build is newer
            return True

        second_key = parse_release_version(second_version, allow_test_tag=True)
        if second_key is None:
            # Release build > special build: assume special build is newer
            return False

        commit_branch = (self.constants.commit_info[0] or "").strip() if self.constants.commit_info else ""
        if _is_pr_branch(commit_branch) and second_version == self.local_version:
            # PR test builds behave like -test tags: don't downgrade on the same base version,
            # but still notify when a higher base release ships.
            second_key = (self.binary_version, sys.maxsize, 0)

        if first_key == second_key:
            if not commit_branch.startswith("refs/tags") and not _is_fork_or_prerelease_tag(str(second_version)):
                # Check for nightly builds
                return True

        return first_key > second_key

    def _preferred_pkg_names(self) -> tuple[str, ...]:
        return (
            ("OpenCore-Patcher-OCPBP.pkg", "OpenCore-Patcher.pkg")
            if getattr(self.constants, "ocpbp_bundled_build", False)
            else ("OpenCore-Patcher.pkg",)
        )

    def _build_release_details(self, release_data: dict, preferred_names: tuple[str, ...]) -> Optional[dict]:
        raw_tag = release_data["tag_name"].strip()
        assets_by_name = {}
        for asset in release_data.get("assets") or []:
            if isinstance(asset, dict) and asset.get("name"):
                logging.info(f"Found asset: {asset['name']}")
                assets_by_name[asset["name"]] = asset

        changelog = (release_data.get("body") or "").split("## Asset Information")[0].strip()

        for target_name in preferred_names:
            asset = assets_by_name.get(target_name)
            if asset is not None and asset.get("browser_download_url"):
                return {
                    "Name": asset["name"],
                    "Version": _display_version(raw_tag),
                    "Link": asset["browser_download_url"],
                    "Github Link": f"{self.constants.repo_link}/releases/tag/{raw_tag}",
                    "Changelog": changelog,
                }
        return None

    def _updater_headers(self) -> dict[str, str]:
        return {
            "Accept": "application/vnd.github+json",
            "User-Agent": f"OpenCore-Legacy-Patcher/{self.local_version}",
        }

    def _get_with_fallback(self, primary_url: Optional[str], fallback_url: str):
        headers = self._updater_headers()
        net = network_handler.NetworkUtilities()
        if primary_url and primary_url != fallback_url:
            resp = net.get(primary_url, headers=headers)
            sc = getattr(resp, "status_code", None)
            if resp is not None and sc is not None and (not isinstance(sc, int) or sc in (200, 404)):
                return resp
        return net.get(fallback_url, headers=headers)

    def _check_releases_list(self, preferred_names: tuple[str, ...]) -> Optional[dict]:
        list_api_url = getattr(
            self.constants,
            "repo_releases_list_api",
            f"https://api.github.com/repos/{self.constants.repo_slug}/releases?per_page=10",
        )
        proxy_list_url = getattr(self.constants, "updates_proxy_list_api", None)
        response = self._get_with_fallback(proxy_list_url, list_api_url)
        if response is None:
            self.last_error = "No response from update server"
            return None

        status_code = getattr(response, "status_code", None)
        if isinstance(status_code, int) and status_code != 200:
            self.last_error = f"HTTP {status_code}"
            return None

        try:
            releases = response.json()
        except (ValueError, requests.exceptions.RequestException) as error:
            self.last_error = str(error)
            return None

        if not isinstance(releases, list):
            self.last_error = "Invalid release metadata"
            return None

        best_key: Optional[tuple[version.Version, int, int]] = None
        best_release: Optional[dict] = None
        for release in releases:
            if not isinstance(release, dict) or release.get("draft") is True:
                continue
            raw_tag = release.get("tag_name")
            if not isinstance(raw_tag, str) or not raw_tag.strip() or is_test_release_tag(raw_tag):
                continue
            parsed_key = parse_release_version(raw_tag)
            if parsed_key is None:
                continue
            if _pick_release_asset_url(release, preferred_names) is None:
                continue
            if best_key is None or parsed_key > best_key:
                best_key = parsed_key
                best_release = release

        if best_release is None:
            return None

        best_tag = best_release["tag_name"].strip()
        if not self._check_if_build_newer(best_tag, self.local_version):
            return None
        if self._release_is_older_or_same_as_local_commit(best_release, best_tag):
            return None

        self.latest_details = self._build_release_details(best_release, preferred_names)
        return self.latest_details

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

        preferred_names = self._preferred_pkg_names()
        release_api_url = getattr(self.constants, "repo_releases_api", REPO_LATEST_RELEASE_URL)
        proxy_latest_url = getattr(self.constants, "updates_proxy_latest_api", None)
        response = self._get_with_fallback(proxy_latest_url, release_api_url)
        if response is None:
            self.last_error = "No response from update server"
            return None

        status_code = getattr(response, "status_code", None)
        if isinstance(status_code, int) and status_code == 404:
            return self._check_releases_list(preferred_names)
        if isinstance(status_code, int) and status_code != 200:
            self.last_error = f"HTTP {status_code}"
            return None

        try:
            data_set = response.json()
        except (ValueError, requests.exceptions.RequestException) as error:
            self.last_error = str(error)
            return None

        if not isinstance(data_set, dict) or not isinstance(data_set.get("tag_name"), str) or not data_set["tag_name"].strip():
            self.last_error = "Invalid release metadata"
            return None

        raw_tag = data_set["tag_name"].strip()
        if is_test_release_tag(raw_tag):
            return self._check_releases_list(preferred_names)

        if parse_release_version(raw_tag) is None:
            self.last_error = "Invalid version tag"
            return None

        if self._check_if_build_newer(raw_tag, self.local_version):
            if self._release_is_older_or_same_as_local_commit(data_set, raw_tag):
                return None
            self.latest_details = self._build_release_details(data_set, preferred_names)
            return self.latest_details

        if isinstance(self.local_version, str) and _is_fork_or_prerelease_tag(self.local_version):
            if data_set.get("prerelease") is True:
                remote_key = parse_release_version(raw_tag, allow_test_tag=False)
                local_key = parse_release_version(self.local_version, allow_test_tag=True)
                if remote_key is not None and local_key is not None and local_key >= remote_key:
                    return None
            return self._check_releases_list(preferred_names)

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
      3. GitHub Releases API: latest stable release, then newest non-draft,
         non-test release (including prereleases) carrying the requested asset.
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
            if isinstance(latest_data, dict) and not is_test_release_tag(latest_data.get("tag_name")):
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
                    if is_test_release_tag(release.get("tag_name")):
                        continue
                    url = _pick_release_asset_url(release, (target_name,))
                    if url:
                        logging.info(f"Resolved AutoPkg-Assets URL from release {release.get('tag_name')}: {url}")
                        return url

    return None
