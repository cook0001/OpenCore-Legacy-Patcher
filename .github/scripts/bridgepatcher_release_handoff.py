#!/usr/bin/env python3
"""Track stable PatchCraft asset releases not yet bundled in bridgepatcher/BridgePatcher.

Read-only against bridgepatcher/BridgePatcher: fetches bridgepatcher/constants.py
from upstream main, compares pinned versions against latest stable releases in
PatcherSupportPkg, LegacyMacKexts, Lilu, RestrictEvents, T2TahoeFixup, and
T2-Drivers, and maintains one deduplicated handoff issue in
cook0001/OpenCore-Legacy-Patcher with SHA-256 checksums, release links, and
copy-ready handoff snippets.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import shlex
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any

HANDOFF_MARKER = "<!-- bridgepatcher-release-handoff -->"
HANDOFF_TITLE = "Upstream BridgePatcher Release Handoff Tracker"
UPSTREAM_BP_REPO = "bridgepatcher/BridgePatcher"


@dataclass(frozen=True)
class TrackedComponent:
    name: str
    source_repo: str
    bp_attr: str
    tag_prefix: str = ""
    checksum_asset: str = "SHA256SUMS.txt"
    retracted_tags: tuple[str, ...] = ()
    bp_attr_aliases: tuple[str, ...] = ()


COMPONENTS: tuple[TrackedComponent, ...] = (
    TrackedComponent(
        name="PatcherSupportPkg",
        source_repo="cook0001/PatcherSupportPkg",
        bp_attr="patcher_support_pkg_version",
        checksum_asset="sha256sum.txt",
    ),
    TrackedComponent(
        name="AngleMetalFixup",
        source_repo="cook0001/LegacyMacKexts",
        bp_attr="anglemetalfixup_version",
        tag_prefix="AngleMetalFixup-v",
    ),
    TrackedComponent(
        name="KeplerFixup",
        source_repo="cook0001/LegacyMacKexts",
        bp_attr="kepler_fixup_version",
        tag_prefix="KeplerFixup-v",
    ),
    TrackedComponent(
        name="CoreTrustAnchor",
        source_repo="cook0001/LegacyMacKexts",
        bp_attr="coretrust_anchor_version",
        tag_prefix="CoreTrustAnchor-v",
    ),
    TrackedComponent(
        name="AirPlayFixup",
        source_repo="cook0001/LegacyMacKexts",
        bp_attr="airplay_fixup_version",
        bp_attr_aliases=("airplayfixup_version",),
        tag_prefix="AirPlayFixup-v",
    ),
    TrackedComponent(
        name="SetupAssistantFixup",
        source_repo="cook0001/LegacyMacKexts",
        bp_attr="setup_assistant_fixup_version",
        bp_attr_aliases=("setupassistantfixup_version",),
        tag_prefix="SetupAssistantFixup-v",
    ),
    TrackedComponent(
        name="Lilu",
        source_repo="cook0001/Lilu",
        bp_attr="lilu_version",
    ),
    TrackedComponent(
        name="RestrictEvents",
        source_repo="cook0001/RestrictEvents",
        bp_attr="restrictevents_version",
    ),
    TrackedComponent(
        name="T2TahoeFixup",
        source_repo="cook0001/T2TahoeFixup",
        bp_attr="t2tahoefixup_version",
        # v1.2.1 was reverted in bridgepatcher/BridgePatcher#1274 (OTA legacy-ticket fallback fixed in v1.2.2).
        retracted_tags=("v1.2.1",),
    ),
    TrackedComponent(
        name="T2-Drivers",
        source_repo="cook0001/T2-Drivers",
        bp_attr="t2_drivers_version",
        bp_attr_aliases=("t2drivers_version",),
    ),
)


def parse_semver_tuple(version_str: str) -> tuple[int, ...]:
    cleaned = version_str.strip().lstrip("vV")
    base = cleaned.split("-", 1)[0]
    parts = [int(p) for p in re.findall(r"\d+", base)]
    return tuple(parts) if parts else (0,)


def parse_version_key(version_str: str) -> tuple[tuple[int, ...], int]:
    cleaned = version_str.strip().lstrip("vV")
    base, _, suffix = cleaned.partition("-")
    parts = [int(p) for p in re.findall(r"\d+", base)]
    base_tuple = tuple(parts) if parts else (0,)
    m = re.fullmatch(r"patchcraft\.(\d+)", suffix.strip(), re.IGNORECASE)
    patchcraft_rev = int(m.group(1)) if m else 0
    return base_tuple, patchcraft_rev


def is_newer_version(candidate: str, current: str | None) -> bool:
    if not candidate:
        return False
    if not current:
        return True
    c_tup, c_rev = parse_version_key(candidate)
    cur_tup, cur_rev = parse_version_key(current)
    max_len = max(len(c_tup), len(cur_tup))
    c_pad = c_tup + (0,) * (max_len - len(c_tup))
    cur_pad = cur_tup + (0,) * (max_len - len(cur_tup))
    return (c_pad, c_rev) > (cur_pad, cur_rev)


def extract_version_from_tag(tag: str, tag_prefix: str = "") -> str:
    raw = tag.strip()
    if tag_prefix and raw.startswith(tag_prefix):
        return raw[len(tag_prefix) :].lstrip("vV")
    return raw.lstrip("vV")


def is_stable_release_tag(tag: str, tag_prefix: str = "") -> bool:
    raw = tag.strip()
    if not raw:
        return False
    if tag_prefix and not raw.startswith(tag_prefix):
        return False
    ver = extract_version_from_tag(raw, tag_prefix)
    low = raw.lower()
    if any(tok in low for tok in ("-test", "-rc", "-beta", "-alpha", "-arm64", "staging-", "diagnostics-")):
        return False
    return bool(re.fullmatch(r"\d+\.\d+(?:\.\d+)*(?:-patchcraft\.[1-9]\d*)?", ver, re.IGNORECASE))


def parse_bp_constants(constants_text: str) -> dict[str, str]:
    found: dict[str, str] = {}
    for comp in COMPONENTS:
        for attr in (comp.bp_attr, *comp.bp_attr_aliases):
            m = re.search(
                rf"(?m)^\s*self\.{re.escape(attr)}\s*(?::\s*str)?\s*=\s*['\"]([^'\"]+)['\"]",
                constants_text,
            )
            if m:
                found[comp.name] = m.group(1).strip()
                break
    return found


def select_latest_stable_release(
    releases: list[dict[str, Any]], comp: TrackedComponent
) -> dict[str, Any] | None:
    retracted = set(comp.retracted_tags)
    best: dict[str, Any] | None = None
    for rel in releases:
        if not isinstance(rel, dict) or rel.get("draft") or rel.get("prerelease"):
            continue
        tag = str(rel.get("tag_name") or "").strip()
        if tag in retracted or not is_stable_release_tag(tag, comp.tag_prefix):
            continue
        version = extract_version_from_tag(tag, comp.tag_prefix)
        if best is not None and not is_newer_version(version, best["version"]):
            continue
        best = {
            "component": comp.name,
            "source_repo": comp.source_repo,
            "tag": tag,
            "version": version,
            "name": str(rel.get("name") or tag).strip(),
            "url": str(rel.get("html_url") or f"https://github.com/{comp.source_repo}/releases/tag/{tag}"),
            "published_at": str(rel.get("published_at") or rel.get("created_at") or "").strip(),
            "body": str(rel.get("body") or "").strip(),
            "assets": rel.get("assets") or [],
            "checksum_asset": comp.checksum_asset,
        }
    return best


def gh_request(
    method: str, url: str, token: str, payload: dict[str, Any] | None = None
) -> tuple[int, Any]:
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "patchcraft-bridgepatcher-handoff",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode("utf-8")

    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, json.loads(raw) if raw.strip() else None
    except urllib.error.HTTPError as err:
        if err.code == 404:
            return 404, None
        detail = err.read().decode("utf-8", errors="replace")[:300]
        raise RuntimeError(f"{method} {url} failed with HTTP {err.code}: {detail}") from err


def download_text(url: str, token: str = "") -> str:
    headers = {"User-Agent": "patchcraft-bridgepatcher-handoff"}
    if token and url.startswith("https://api.github.com/"):
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=20) as resp:
        return resp.read().decode("utf-8", errors="replace").strip()


def fetch_checksum_block(release_info: dict[str, Any]) -> str:
    target_name = release_info.get("checksum_asset", "SHA256SUMS.txt").lower()
    for asset in release_info.get("assets") or []:
        name = str(asset.get("name") or "")
        dl_url = str(asset.get("browser_download_url") or "")
        if name.lower() == target_name and dl_url:
            try:
                return download_text(dl_url)
            except (urllib.error.URLError, OSError):
                break

    lines = []
    for asset in release_info.get("assets") or []:
        digest = str(asset.get("digest") or "")
        name = str(asset.get("name") or "")
        if digest.startswith("sha256:") and name:
            lines.append(f"{digest.removeprefix('sha256:')}  {name}")
    return "\n".join(lines)


def sanitize_excerpt(body: str, max_lines: int = 8) -> str:
    out: list[str] = []
    for line in body.splitlines():
        s = line.strip()
        if not s or s.startswith("<!--"):
            continue
        # Prevent unintended @mentions when rendering release notes inside an issue.
        s = s.replace("@", "@\u200b")
        out.append(s)
        if len(out) >= max_lines:
            break
    return "\n".join(out)


def render_handoff_markdown(
    pending: list[dict[str, Any]],
    bp_ref: str,
    run_url: str = "",
) -> str:
    lines = [
        HANDOFF_MARKER,
        f"Automated read-only comparison of PatchCraft stable asset releases against `{UPSTREAM_BP_REPO}` `main` (`{bp_ref}`).",
        "Items clear automatically once `bridgepatcher/BridgePatcher` `main` bundles the new version.",
        "",
    ]
    if run_url:
        lines.extend([f"Workflow run: {run_url}", ""])

    lines.extend([
        f"### Pending upstream handoffs ({len(pending)})",
        "",
        "| Component | BridgePatcher `main` | Latest Stable | Release |",
        "| --- | --- | --- | --- |",
    ])
    for item in pending:
        bp_ver = f"`{item['bp_version']}`" if item["bp_version"] else "_not pinned_"
        lines.append(
            f"| **{item['component']}** (`{item['source_repo']}`) | {bp_ver} | `{item['version']}` (`{item['tag']}`) | [Release]({item['url']}) |"
        )
    lines.append("")

    for item in pending:
        bp_ver = item["bp_version"] or "unpinned"
        lines.extend([
            f"#### {item['component']} `{bp_ver}` -> `{item['version']}`",
            "",
            f"- Release: {item['url']} (published `{item['published_at'][:10] or 'unknown'}`)",
        ])
        if item.get("checksums"):
            lines.extend([
                "- Checksums:",
                "```text",
                item["checksums"],
                "```",
            ])
        if item.get("excerpt"):
            lines.extend([
                "- Release notes excerpt:",
                "```markdown",
                item["excerpt"],
                "```",
            ])
        comment_body = (
            f"New stable release available: **{item['component']} `{item['version']}`** "
            f"({item['url']}). BridgePatcher `main` is currently on `{bp_ver}`."
        )
        title_arg = shlex.quote(f"Update {item['component']} to {item['version']}")
        body_arg = shlex.quote(comment_body)
        lines.extend([
            "- Ready-to-run handoff command (review before executing):",
            "```sh",
            f"# Option A: Open an issue on {UPSTREAM_BP_REPO}",
            f"gh issue create -R {UPSTREAM_BP_REPO} \\",
            f"  --title {title_arg} \\",
            f"  --body {body_arg}",
            "```",
            "",
        ])

    return "\n".join(lines).strip() + "\n"


def sync_handoff_issue(
    target_repo: str,
    token: str,
    pending: list[dict[str, Any]],
    bp_ref: str,
    run_url: str = "",
    request_fn=gh_request,
) -> str:
    _, issues = request_fn(
        "GET",
        f"https://api.github.com/repos/{target_repo}/issues?state=open&creator=github-actions%5Bbot%5D&per_page=100",
        token,
    )
    existing = next(
        (
            iss
            for iss in (issues or [])
            if "pull_request" not in iss and HANDOFF_MARKER in str(iss.get("body") or "")
        ),
        None,
    )

    if not pending:
        if existing:
            note = f"All tracked PatchCraft stable asset releases are now matched on `{UPSTREAM_BP_REPO}` `main` (`{bp_ref}`). Closing automatically."
            if run_url:
                note += f"\n\nVerified in: {run_url}"
            request_fn(
                "POST",
                f"https://api.github.com/repos/{target_repo}/issues/{existing['number']}/comments",
                token,
                {"body": note},
            )
            request_fn(
                "PATCH",
                f"https://api.github.com/repos/{target_repo}/issues/{existing['number']}",
                token,
                {"state": "closed"},
            )
            return f"closed #{existing['number']}"
        return "none"

    body = render_handoff_markdown(pending, bp_ref=bp_ref, run_url=run_url)
    if not existing:
        _, created = request_fn(
            "POST",
            f"https://api.github.com/repos/{target_repo}/issues",
            token,
            {"title": HANDOFF_TITLE, "body": body},
        )
        return f"opened #{created['number']}"

    if str(existing.get("body") or "").strip() != body.strip():
        request_fn(
            "PATCH",
            f"https://api.github.com/repos/{target_repo}/issues/{existing['number']}",
            token,
            {"title": HANDOFF_TITLE, "body": body},
        )
        return f"updated #{existing['number']}"
    return f"unchanged #{existing['number']}"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="Print JSON summary without updating GitHub issues")
    parser.add_argument("--target-repo", default=os.environ.get("TARGET_REPO", "cook0001/OpenCore-Legacy-Patcher"))
    args = parser.parse_args()

    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or ""
    if not token:
        print("::error::GH_TOKEN or GITHUB_TOKEN is required", file=sys.stderr)
        return 2

    st_branch, branch_data = gh_request("GET", f"https://api.github.com/repos/{UPSTREAM_BP_REPO}/branches/main", token)
    if st_branch != 200 or not isinstance(branch_data, dict):
        print(f"::error::Unable to query {UPSTREAM_BP_REPO} main branch", file=sys.stderr)
        return 2
    bp_ref = str(((branch_data.get("commit") or {}).get("sha")) or "main")[:12]

    st_const, const_data = gh_request(
        "GET",
        f"https://api.github.com/repos/{UPSTREAM_BP_REPO}/contents/bridgepatcher/constants.py?ref={bp_ref}",
        token,
    )
    if st_const != 200 or not isinstance(const_data, dict) or not isinstance(const_data.get("content"), str):
        print(f"::error::Unable to read bridgepatcher/constants.py from {UPSTREAM_BP_REPO}", file=sys.stderr)
        return 2
    constants_text = base64.b64decode(const_data["content"]).decode("utf-8", errors="replace")
    bp_versions = parse_bp_constants(constants_text)

    releases_by_repo: dict[str, list[dict[str, Any]]] = {}
    for repo in sorted({c.source_repo for c in COMPONENTS}):
        st_rel, rel_data = gh_request("GET", f"https://api.github.com/repos/{repo}/releases?per_page=100", token)
        releases_by_repo[repo] = rel_data if st_rel == 200 and isinstance(rel_data, list) else []

    pending: list[dict[str, Any]] = []
    for comp in COMPONENTS:
        latest = select_latest_stable_release(releases_by_repo[comp.source_repo], comp)
        if not latest:
            continue
        bp_ver = bp_versions.get(comp.name)
        if is_newer_version(latest["version"], bp_ver):
            latest["bp_version"] = bp_ver
            latest["checksums"] = fetch_checksum_block(latest)
            latest["excerpt"] = sanitize_excerpt(latest["body"])
            pending.append(latest)

    run_url = os.environ.get("GITHUB_RUN_URL", "").strip()
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY", "").strip()
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as fh:
            if pending:
                fh.write(render_handoff_markdown(pending, bp_ref=bp_ref, run_url=run_url) + "\n")
            else:
                fh.write(f"## BridgePatcher Release Handoff\n\nAll tracked stable asset releases match `{UPSTREAM_BP_REPO}` `main` (`{bp_ref}`).\n")

    issue_action = "dry-run"
    if not args.dry_run:
        issue_action = sync_handoff_issue(
            target_repo=args.target_repo,
            token=token,
            pending=pending,
            bp_ref=bp_ref,
            run_url=run_url,
        )

    print(
        json.dumps(
            {
                "bp_ref": bp_ref,
                "bp_versions": bp_versions,
                "pending": [
                    {
                        "component": p["component"],
                        "bp_version": p["bp_version"],
                        "latest_version": p["version"],
                        "tag": p["tag"],
                        "url": p["url"],
                    }
                    for p in pending
                ],
                "issue_action": issue_action,
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
