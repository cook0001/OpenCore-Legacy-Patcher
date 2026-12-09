#!/usr/bin/env python3
"""Monitor third-party scanner listings of this repository and its sites.

Dynamically discovers open tracker issues in bridgepatcher/BridgePatcher by
searching for the repository owner's GitHub username and domain (plus open bot
tracker issues), correlates the triggering Actions run from bot comment
timestamps (with dynamic workflow discovery fallback), classifies known scanner
false positives separately from items needing audit, and maintains a single
dedicated transparency tracking issue in this repository.
"""

from __future__ import annotations

import argparse
import base64
import datetime
import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

UPSTREAM_TRACKER_REPO = os.environ.get("UPSTREAM_TRACKER_REPO", "bridgepatcher/BridgePatcher")
TARGET_REPO = os.environ.get("TARGET_REPO") or os.environ.get("GITHUB_REPOSITORY") or "cook0001/OpenCore-Legacy-Patcher"


def resolve_owner_prefix(env: dict[str, str] | None = None, target_repo: str = TARGET_REPO) -> str:
    source = env if env is not None else os.environ
    owner = source.get("MONITOR_OWNER") or source.get("GITHUB_REPOSITORY_OWNER") or target_repo.split("/", 1)[0]
    return owner.strip().lower()


OWNER_PREFIX = resolve_owner_prefix()
DOMAIN_SUFFIX = os.environ.get("MONITOR_DOMAIN", "patchcraft.dev").strip().lower()

TRACKER_LABEL = "bridgepatcher-watch"
TRACKER_TITLE = f"Third-Party Scanner Transparency Log: {UPSTREAM_TRACKER_REPO}"
TRACKER_MARKER = "<!-- bridgepatcher-watch-tracker -->"
DIGEST_RE = re.compile(r"<!-- bridgepatcher-watch-digest:([0-9a-f]{64}) -->")
STATE_RE = re.compile(r"<!--\s*[a-zA-Z0-9_-]*state:([A-Za-z0-9+/=]+)\s*-->")
TRACKER_COMMENT_RE = re.compile(r"<!--\s*[a-zA-Z0-9_-]*(?:tracker|lookalikes)\s*-->")
COMPANION_PRIMARY_LINK_RE = re.compile(r"listed in #(\d+)\b", re.IGNORECASE)
TRACKER_NAME_RE = re.compile(r"typosquat|lookalike|impersonat|watch", re.IGNORECASE)
WORKFLOW_EXCLUDE_RE = re.compile(r"pr-gate|cleanup", re.IGNORECASE)
WORKFLOW_PREFER_RE = re.compile(r"watch|typosquat|lookalike|impersonat|scan", re.IGNORECASE)
SIZE_LIMIT_RE = re.compile(r"This file is larger than \d+ MB, so it couldn't be checked for malware\.?$")

PAIR_SPECS = {
    "bridgepatcher": {
        "primary_marker": "<!-- bridgepatcher-tracker -->",
        "companion_marker": "<!-- bridgepatcher-lookalikes -->",
        "primary_label": "lookalike-tracker",
    },
    "upstream": {
        "primary_marker": "<!-- upstream-typosquat-tracker -->",
        "companion_marker": "<!-- upstream-lookalike-tracker -->",
        "primary_label": "upstream-typosquat",
    },
}

UPSTREAM_REPO_CHECK_FIELDS = (
    "malware",
    "fake_version",
    "version_jump",
    "unreleased_version",
    "fake_release",
    "misleading_readme",
    "fake_404",
)
REPO_CHECK_FIELDS = UPSTREAM_REPO_CHECK_FIELDS + (
    "license_ignored",
    "unofficial_version",
)
REPO_DIGEST_FIELDS = ("upstream_issue", "status", "source") + REPO_CHECK_FIELDS + ("what", "reasons")


def gh_request(method: str, path: str, token: str = "", payload: dict | None = None):
    url = path if path.startswith("https://") else f"https://api.github.com{path}"
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": f"{OWNER_PREFIX}-bridgepatcher-watch",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=30) as resp:
        raw = resp.read().decode("utf-8")
        return json.loads(raw) if raw else None


def _parse_iso_ts(value: str) -> datetime.datetime | None:
    if not value:
        return None
    try:
        return datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _fmt_iso_ts(dt: datetime.datetime) -> str:
    return dt.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _repo_matches(key: str, owner_prefix: str = OWNER_PREFIX) -> bool:
    return key.strip().lower().startswith(f"{owner_prefix.lower()}/")


def _host_matches(key: str, domain_suffix: str = DOMAIN_SUFFIX) -> bool:
    host = key.split("/", 1)[0].strip().lower()
    suffix = domain_suffix.lower()
    return host == suffix or host.endswith(f".{suffix}")


def _md_cell(value: object, limit: int = 360) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if len(text) > limit:
        text = text[: limit - 1] + "…"
    return text.replace("|", "\\|") or "—"


def _md_code(value: object, limit: int = 360) -> str:
    text = _md_cell(value, limit)
    if text == "—":
        return text
    fence = "``" if "`" in text else "`"
    pad = " " if "`" in text else ""
    return f"{fence}{pad}{text}{pad}{fence}"


def _issue_role(issue_body: str) -> tuple[str, str] | None:
    """Identify paired upstream tracker family and role (primary state-holder vs companion view)."""
    body = issue_body or ""
    for family, spec in PAIR_SPECS.items():
        if spec["companion_marker"] in body:
            return family, "companion"
        if spec["primary_marker"] in body:
            return family, "primary"
    if "<!-- tracker-state:" in body:
        return "bridgepatcher", "primary"
    if "<!-- state:" in body:
        return "upstream", "primary"
    return None


def _is_companion_entry(family: str, section: str, key: str, entry: dict) -> bool:
    """Match upstream split-issue routing between primary typosquat and companion lookalike issues."""
    if family == "bridgepatcher":
        if section == "repos":
            return entry.get("source") in ("fork", "impersonation", "typosquat-site")
        if section == "sites":
            return bool(entry.get("fork")) or entry.get("source") == "impersonation"
        if "lookalike" in entry:
            return bool(entry["lookalike"])
        inner = entry.get("entry")
        target = inner if isinstance(inner, dict) else entry
        inner_sec = "repos" if "/" in key and "." not in key.split("/", 1)[0] else "sites"
        return _is_companion_entry(family, inner_sec, key, target)
    if family == "upstream":
        return bool(entry.get("fork"))
    return False


def _is_upstream_resolved(entry: dict) -> bool:
    """Return True when upstream has marked a tracker entry resolved (✅) during its drop cooldown."""
    return str(entry.get("status") or "").strip().startswith("✅")


def _has_matching_table_row(body: str, owner_prefix: str, domain_suffix: str) -> bool:
    owner_needle = f"{owner_prefix.lower()}/"
    domain_needle = domain_suffix.lower()
    in_details = False
    for line in (body or "").splitlines():
        stripped = line.strip()
        low = stripped.lower()
        if "<details" in low:
            in_details = True
        if "</details>" in low:
            in_details = False
            continue
        if in_details or not stripped.startswith("|") or stripped.startswith("|---"):
            continue
        if owner_needle in low or domain_needle in low:
            return True
    return False


def _is_tracker_issue(
    issue: dict,
    owner_prefix: str = OWNER_PREFIX,
    domain_suffix: str = DOMAIN_SUFFIX,
    from_bot_list: bool = False,
) -> bool:
    if not isinstance(issue, dict) or "pull_request" in issue:
        return False
    body = issue.get("body") or ""
    if STATE_RE.search(body) or TRACKER_COMMENT_RE.search(body):
        return True
    if from_bot_list:
        labels = " ".join(str((lbl or {}).get("name") or "") for lbl in (issue.get("labels") or []))
        title = str(issue.get("title") or "")
        return bool(TRACKER_NAME_RE.search(labels) or TRACKER_NAME_RE.search(title))
    return _has_matching_table_row(body, owner_prefix, domain_suffix)


def discover_upstream_issues(
    token: str = "",
    owner_prefix: str = OWNER_PREFIX,
    domain_suffix: str = DOMAIN_SUFFIX,
    upstream_repo: str = UPSTREAM_TRACKER_REPO,
) -> list[dict]:
    """Dynamically find all open tracker issues in upstream_repo."""
    discovered: dict[int, dict] = {}

    queries = [f"repo:{upstream_repo} is:issue is:open {owner_prefix}"]
    if domain_suffix and domain_suffix != owner_prefix:
        queries.append(f"repo:{upstream_repo} is:issue is:open {domain_suffix}")

    for q in queries:
        try:
            encoded = urllib.parse.quote(q, safe="")
            resp = gh_request("GET", f"/search/issues?q={encoded}&per_page=50", token) or {}
        except (urllib.error.URLError, urllib.error.HTTPError, ValueError):
            resp = {}
        for issue in resp.get("items") or []:
            if _is_tracker_issue(issue, owner_prefix, domain_suffix, from_bot_list=False):
                num = issue.get("number")
                if isinstance(num, int):
                    discovered[num] = issue

    try:
        bot_issues = gh_request(
            "GET",
            f"/repos/{upstream_repo}/issues?state=open&creator=github-actions%5Bbot%5D&per_page=30",
            token,
        ) or []
    except (urllib.error.URLError, urllib.error.HTTPError, ValueError):
        bot_issues = []

    for issue in bot_issues:
        if _is_tracker_issue(issue, owner_prefix, domain_suffix, from_bot_list=True):
            num = issue.get("number")
            if isinstance(num, int):
                discovered[num] = issue

    # Companion lookalike issues render from their primary issue's state JSON even if the
    # primary issue was auto-closed while empty; pull the paired primary issue when missing.
    present_primaries = {
        role[0]
        for issue in discovered.values()
        for role in (_issue_role(issue.get("body") or ""),)
        if role and role[1] == "primary"
    }
    for issue in list(discovered.values()):
        role = _issue_role(issue.get("body") or "")
        if not role or role[1] != "companion" or role[0] in present_primaries:
            continue
        family = role[0]
        spec = PAIR_SPECS[family]
        primary = None
        link_m = COMPANION_PRIMARY_LINK_RE.search(issue.get("body") or "")
        if link_m:
            try:
                cand = gh_request("GET", f"/repos/{upstream_repo}/issues/{link_m.group(1)}", token)
                if isinstance(cand, dict) and STATE_RE.search(cand.get("body") or ""):
                    primary = cand
            except (urllib.error.URLError, urllib.error.HTTPError, ValueError):
                pass
        if primary is None:
            try:
                lbl = urllib.parse.quote(spec["primary_label"], safe="")
                cands = gh_request(
                    "GET",
                    f"/repos/{upstream_repo}/issues?labels={lbl}&state=all&per_page=10",
                    token,
                ) or []
                for cand in cands:
                    if isinstance(cand, dict) and "pull_request" not in cand and STATE_RE.search(cand.get("body") or ""):
                        primary = cand
                        break
            except (urllib.error.URLError, urllib.error.HTTPError, ValueError):
                pass
        if primary and isinstance(primary.get("number"), int):
            discovered[primary["number"]] = primary
            present_primaries.add(family)

    return [discovered[num] for num in sorted(discovered)]


def extract_matches(
    issue_body: str,
    owner_prefix: str = OWNER_PREFIX,
    domain_suffix: str = DOMAIN_SUFFIX,
) -> dict:
    """Extract matching repo, site, and handled entries from a single tracker issue body."""
    repos: dict[str, dict] = {}
    sites: dict[str, dict] = {}
    handled: dict[str, dict] = {}

    match = STATE_RE.search(issue_body or "")
    if match:
        try:
            decoded = base64.b64decode(match.group(1)).decode("utf-8")
            state = json.loads(decoded)
            if isinstance(state, dict):
                seen = state.get("seen")
                has_seen = isinstance(seen, dict) and any(seen.get(k) for k in ("repos", "sites", "spam"))
                seen_repos = set(seen.get("repos") or ()) if has_seen else set()
                seen_sites = set(seen.get("sites") or ()) if has_seen else set()

                for key, val in (state.get("repos") or {}).items():
                    if not isinstance(val, dict):
                        continue
                    display = str(val.get("name") or key).strip()
                    if not (_repo_matches(key, owner_prefix) or _repo_matches(display, owner_prefix)):
                        continue
                    if _is_upstream_resolved(val) or (
                        has_seen and key not in seen_repos and not str(val.get("status") or "").startswith("🔴")
                    ):
                        handled[display] = val
                    else:
                        repos[display] = val

                for key, val in (state.get("sites") or {}).items():
                    if not isinstance(val, dict):
                        continue
                    display = str(val.get("name") or key).strip()
                    if not (_host_matches(key, domain_suffix) or _host_matches(display, domain_suffix)):
                        continue
                    if _is_upstream_resolved(val) or (
                        has_seen and key not in seen_sites and not str(val.get("status") or "").startswith("🔴")
                    ):
                        handled[display] = val
                    else:
                        sites[display] = val

                for section_name in ("handled", "dismissed"):
                    for key, val in (state.get(section_name) or {}).items():
                        if not isinstance(val, dict):
                            continue
                        display = str(val.get("name") or key).strip()
                        if not (
                            _repo_matches(key, owner_prefix)
                            or _repo_matches(display, owner_prefix)
                            or _host_matches(key, domain_suffix)
                            or _host_matches(display, domain_suffix)
                        ):
                            continue
                        if section_name == "dismissed" and not val.get("status") and val.get("reason"):
                            handled[display] = {**val, "status": f"dismissed: {val['reason']}"}
                        else:
                            handled[display] = val

                return {
                    "source": "state_json",
                    "repos": dict(sorted(repos.items())),
                    "sites": dict(sorted(sites.items())),
                    "handled": dict(sorted(handled.items())),
                }
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
            pass

    owner_needle = f"{owner_prefix.lower()}/"
    domain_needle = domain_suffix.lower()
    in_details = False
    for line in (issue_body or "").splitlines():
        stripped = line.strip()
        low = stripped.lower()
        if "<details" in low:
            in_details = True
        if "</details>" in low:
            in_details = False
            continue
        if in_details or not stripped.startswith("|") or stripped.startswith("|---"):
            continue
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        row_status = cells[1] if len(cells) >= 2 else ""
        if owner_needle in low:
            repo_m = re.search(rf"`({re.escape(owner_prefix)}/[A-Za-z0-9._-]+)`", stripped, re.IGNORECASE)
            key = repo_m.group(1) if repo_m else f"{owner_prefix}/unknown"
            if row_status.startswith("✅"):
                handled[key] = {"status": row_status}
            else:
                repos[key] = {"status": "listed (markdown fallback)", "reasons": stripped}
        elif domain_needle in low:
            site_m = re.search(rf"`([A-Za-z0-9.-]*{re.escape(domain_suffix)}(?:/[^`]*)?)`", stripped, re.IGNORECASE)
            key = site_m.group(1) if site_m else domain_suffix
            if row_status.startswith("✅"):
                handled[key] = {"status": row_status}
            else:
                sites[key] = {"status": "listed (markdown fallback)", "title": stripped, "downloads": ""}

    return {
        "source": "markdown_fallback",
        "repos": dict(sorted(repos.items())),
        "sites": dict(sorted(sites.items())),
        "handled": dict(sorted(handled.items())),
    }


def _insert_entry(target: dict[str, dict], key: str, value: dict, issue_num: int | None) -> None:
    low = key.lower()
    existing = next((k for k in target if k.lower() == low), None)
    entry_key = key if existing is None else f"{key} (#{issue_num})"
    target[entry_key] = value


def extract_all_matches(
    issues: list[dict],
    owner_prefix: str = OWNER_PREFIX,
    domain_suffix: str = DOMAIN_SUFFIX,
) -> dict:
    """Aggregate matching entries across all discovered tracker issues."""
    all_repos: dict[str, dict] = {}
    all_sites: dict[str, dict] = {}
    all_handled: dict[str, dict] = {}
    matched_issue_nums: set[int] = set()
    scanned_issues: list[dict] = []
    source = "state_json"

    indexed: list[tuple[dict, dict, tuple[str, str] | None]] = []
    companions: dict[str, dict] = {}
    for issue in issues:
        num = issue.get("number")
        url = issue.get("html_url") or (f"https://github.com/{UPSTREAM_TRACKER_REPO}/issues/{num}" if num else "")
        title = issue.get("title") or ""
        info = {"number": num, "title": title, "html_url": url}
        scanned_issues.append(info)
        role = _issue_role(issue.get("body") or "")
        indexed.append((issue, info, role))
        if role and role[1] == "companion":
            companions[role[0]] = info

    primary_decoded: set[str] = set()
    covered_repos: dict[str, set[str]] = {}
    covered_sites: dict[str, set[str]] = {}

    # Pass 1: decode primary state-holders and standalone issues first so companion lookalike
    # issues rendered from the same state JSON don't duplicate rows or trigger markdown fallback.
    for issue, info, role in indexed:
        if role and role[1] == "companion":
            continue
        part = extract_matches(issue.get("body") or "", owner_prefix, domain_suffix)
        family = role[0] if role and role[1] == "primary" else None
        if family and part.get("source") == "state_json":
            primary_decoded.add(family)
            covered_repos.setdefault(family, set())
            covered_sites.setdefault(family, set())
        elif part.get("source") == "markdown_fallback" and (part.get("repos") or part.get("sites")):
            source = "markdown_fallback"

        for sec, dest_map in (("repos", all_repos), ("sites", all_sites), ("handled", all_handled)):
            for key, val in (part.get(sec) or {}).items():
                if family and part.get("source") == "state_json":
                    if sec == "repos" or (sec == "handled" and "/" in key and "." not in key.split("/", 1)[0]):
                        covered_repos[family].add(key.lower())
                    else:
                        covered_sites[family].add(key.lower())
                target_info = (
                    companions[family]
                    if family and family in companions and _is_companion_entry(family, sec, key, val)
                    else info
                )
                target_num = target_info.get("number")
                _insert_entry(
                    dest_map,
                    key,
                    {**val, "upstream_issue": target_num, "upstream_issue_url": target_info.get("html_url") or ""},
                    target_num,
                )
                if sec in ("repos", "sites") and isinstance(target_num, int):
                    matched_issue_nums.add(target_num)

    # Pass 2: cross-check companion issues against decoded primary state; fall back to Markdown
    # only if the primary state was missing/undecodable or omits a row rendered in the companion.
    for issue, info, role in indexed:
        if not role or role[1] != "companion":
            continue
        family = role[0]
        num = info.get("number")
        url = info.get("html_url") or ""
        part = extract_matches(issue.get("body") or "", owner_prefix, domain_suffix)
        cov_repos = covered_repos.get(family, set())
        cov_sites = covered_sites.get(family, set())

        if family in primary_decoded and part.get("source") == "markdown_fallback":
            uncovered_repos = {k: v for k, v in (part.get("repos") or {}).items() if k.lower() not in cov_repos}
            uncovered_sites = {k: v for k, v in (part.get("sites") or {}).items() if k.lower() not in cov_sites}
            if uncovered_repos or uncovered_sites:
                source = "markdown_fallback"
                if isinstance(num, int):
                    matched_issue_nums.add(num)
                for key, val in uncovered_repos.items():
                    _insert_entry(all_repos, key, {**val, "upstream_issue": num, "upstream_issue_url": url}, num)
                for key, val in uncovered_sites.items():
                    _insert_entry(all_sites, key, {**val, "upstream_issue": num, "upstream_issue_url": url}, num)
            continue

        if part.get("source") == "markdown_fallback" and (part.get("repos") or part.get("sites")):
            source = "markdown_fallback"
        for sec, dest_map, cov in (
            ("repos", all_repos, cov_repos),
            ("sites", all_sites, cov_sites),
            ("handled", all_handled, cov_repos | cov_sites),
        ):
            for key, val in (part.get(sec) or {}).items():
                if family in primary_decoded and key.lower() in cov:
                    continue
                _insert_entry(dest_map, key, {**val, "upstream_issue": num, "upstream_issue_url": url}, num)
                if sec in ("repos", "sites") and isinstance(num, int):
                    matched_issue_nums.add(num)

    matched_issues = [info for info in scanned_issues if info.get("number") in matched_issue_nums]

    return {
        "source": source,
        "repos": dict(sorted(all_repos.items())),
        "sites": dict(sorted(all_sites.items())),
        "handled": dict(sorted(all_handled.items())),
        "matched_issues": matched_issues,
        "scanned_issues": scanned_issues,
    }


def _is_impersonation_description_false_positive(name: str, what: str) -> bool:
    """Return True only when impersonation_watch.py fired solely on a description mention."""
    repo_name = name.split("/", 1)[-1]
    norm_name = re.sub(r"\s+", " ", re.sub(r"[-_]", " ", repo_name)).strip().lower()
    if any(marker in norm_name for marker in ("bridgepatcher", "opencore legacy patcher t2", "oclp t2")):
        return False
    low_what = what.lower()
    return (
        low_what.startswith("presents itself as the project in its name/description")
        and "; no;" in low_what
        and "downloads outside github:" not in low_what
    )


def classify_repo_entry(name: str, entry: dict) -> tuple[str, list[tuple[str, str, str, str]]]:
    """Classify each triggered check on a flagged repository."""
    if str(entry.get("status") or "").startswith("listed (markdown fallback)") and not any(
        entry.get(f) for f in REPO_CHECK_FIELDS
    ):
        return (
            "needs_audit",
            [("markdown_table", "needs_audit", "Upstream state JSON missing or schema changed; verify row manually.", str(entry.get("reasons", "")))],
        )

    findings: list[tuple[str, str, str, str]] = []
    for field in REPO_CHECK_FIELDS:
        raw = str(entry.get(field) or "").strip()
        if not raw:
            continue
        if field == "malware":
            body = raw.removeprefix("malware found: ").strip()
            parts = [p.strip() for p in body.split("; ") if p.strip()]
            if parts and all(SIZE_LIMIT_RE.search(part) for part in parts):
                findings.append((
                    field,
                    "known_scanner_bug",
                    "Oversized archive (>200 MB) skipped by malware_tree_scan.js:84-86 and mislabeled as 'malware found' by lookalike_malware.py:220-222; zero malware detected.",
                    raw,
                ))
            else:
                findings.append((
                    field,
                    "needs_audit",
                    "Non-size-limit malware scanner hit — requires immediate maintainer audit.",
                    raw,
                ))
        elif field in ("fake_version", "version_jump", "unreleased_version"):
            low = raw.lower()
            if "diagnostics-v" in low or "volunteer-kit" in low:
                findings.append((
                    field,
                    "known_false_positive",
                    "Standalone utility release tag parsed as an OCLP app version against constants.py.",
                    raw,
                ))
            else:
                findings.append((
                    field,
                    "needs_audit",
                    "Version check mismatch — verify release tag and constants.py.",
                    raw,
                ))
        else:
            findings.append((
                field,
                "needs_audit",
                f"Flagged by `{field}` check — verify manually.",
                raw,
            ))

    if not findings:
        source = str(entry.get("source") or "").strip()
        what = str(entry.get("what") or "").strip()
        reasons = str(entry.get("reasons") or "").strip()
        if source == "impersonation" and what:
            if _is_impersonation_description_false_positive(name, what):
                findings.append((
                    "impersonation",
                    "known_false_positive",
                    "Description-only BridgePatcher compatibility mention on a non-fork companion repo; zero copied code and no off-GitHub downloads.",
                    what,
                ))
            else:
                findings.append((
                    "impersonation",
                    "needs_audit",
                    "Impersonation watch match requires manual audit.",
                    what,
                ))
        elif what:
            findings.append((
                source or "tracker_entry",
                "needs_audit",
                f"Flagged by `{source or 'tracker'}` watch — verify manually.",
                what,
            ))
        elif reasons:
            findings.append((
                "listing_reason",
                "needs_audit",
                "Listed in upstream tracker without a known false-positive signature — verify manually.",
                reasons,
            ))

    if any(cat == "needs_audit" for _, cat, _, _ in findings):
        overall = "needs_audit"
    elif findings:
        overall = "known_false_positive"
    else:
        overall = "informational"
    return overall, findings


def classify_site_entry(host: str, entry: dict, owner_prefix: str = OWNER_PREFIX) -> tuple[str, str]:
    title = str(entry.get("title") or "")
    low_title = title.lower()
    if f"site of '{owner_prefix.lower()}/" in low_title or f"site of `{owner_prefix.lower()}/" in low_title:
        return "knock_on_site", "Automatically listed because the linked fork repository was flagged."
    return "needs_audit", f"Site `{host}` listed without fork back-reference — verify manually."


VOLATILE_AGE_RE = re.compile(r"\bowner account (?:is only )?\d+ days old\b", re.IGNORECASE)
VOLATILE_PUSH_RE = re.compile(r",\s*last push \d{4}-\d{2}-\d{2}\b", re.IGNORECASE)


def _normalize_digest_value(field: str, value: object) -> object:
    if field in ("status", "what", "reasons") and isinstance(value, str):
        text = VOLATILE_AGE_RE.sub("owner account <N> days old", value)
        return VOLATILE_PUSH_RE.sub("", text)
    return value


def compute_digest(matches: dict) -> str:
    """Compute a deterministic digest of active findings, ignoring volatile dates."""
    canonical = {
        "source": matches.get("source", "state_json"),
        "repos": {
            key: {field: _normalize_digest_value(field, entry.get(field, "")) for field in REPO_DIGEST_FIELDS}
            for key, entry in sorted((matches.get("repos") or {}).items())
        },
        "sites": {
            key: {
                "upstream_issue": entry.get("upstream_issue"),
                "status": entry.get("status", ""),
                "title": entry.get("title", ""),
                "downloads": entry.get("downloads", ""),
                "has_abuse_contacts": bool(entry.get("report")),
            }
            for key, entry in sorted((matches.get("sites") or {}).items())
        },
        "handled": {
            key: {
                "upstream_issue": entry.get("upstream_issue"),
                "status": entry.get("status", ""),
                "kind": entry.get("kind", ""),
            }
            for key, entry in sorted((matches.get("handled") or {}).items())
        },
    }
    blob = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def _recent_issue_comments(issue: dict, token: str = "", upstream_repo: str = UPSTREAM_TRACKER_REPO) -> list[dict]:
    num = issue.get("number")
    if not num:
        return []
    total = int(issue.get("comments") or 0)
    last_page = max(1, (total - 1) // 100 + 1) if total > 100 else 1
    comments = gh_request(
        "GET",
        f"/repos/{upstream_repo}/issues/{num}/comments?per_page=100&page={last_page}",
        token,
    ) or []
    if last_page > 1 and len(comments) < 15:
        prev = gh_request(
            "GET",
            f"/repos/{upstream_repo}/issues/{num}/comments?per_page=100&page={last_page - 1}",
            token,
        ) or []
        comments = prev + comments
    return comments


def _run_summary(run: dict, matched_via: str, comment_url: str = "") -> dict:
    return {
        "id": run.get("id"),
        "run_number": run.get("run_number"),
        "workflow_name": run.get("name") or "",
        "workflow_path": run.get("path") or "",
        "head_sha": run.get("head_sha") or "",
        "html_url": run.get("html_url") or "",
        "created_at": run.get("created_at") or "",
        "updated_at": run.get("updated_at") or "",
        "conclusion": run.get("conclusion") or "",
        "status": run.get("status") or "",
        "event": run.get("event") or "",
        "matched_via": matched_via,
        "matched_comment_url": comment_url,
    }


def _is_executed_run(run: dict) -> bool:
    """Return False for completed workflow runs that did not execute (e.g. skipped issue_comment triggers)."""
    return str(run.get("conclusion") or "").lower() not in {"skipped", "cancelled", "neutral"}


def _is_tracker_watch_run(run: dict) -> bool:
    """Return True for watch/tracker workflow runs (excluding PR-only scanners and cleanup jobs)."""
    if str(run.get("event") or "").lower() in {"pull_request", "pull_request_target"}:
        return False
    ident = f"{run.get('name', '')} {run.get('path', '')}"
    return bool(TRACKER_NAME_RE.search(ident) and not WORKFLOW_EXCLUDE_RE.search(ident))


def discover_latest_upstream_run(
    issues: list[dict],
    matches: dict,
    token: str = "",
    owner_prefix: str = OWNER_PREFIX,
    domain_suffix: str = DOMAIN_SUFFIX,
    upstream_repo: str = UPSTREAM_TRACKER_REPO,
) -> dict:
    """Correlate the upstream Actions run via bot comment timestamps or active watch workflows."""
    matched_nums = {i.get("number") for i in (matches.get("matched_issues") or []) if i.get("number")}
    handled_nums = {
        e.get("upstream_issue")
        for e in (matches.get("handled") or {}).values()
        if isinstance(e, dict) and e.get("upstream_issue")
    }
    ordered_issues = (
        [i for i in issues if i.get("number") in matched_nums]
        or [i for i in issues if i.get("number") in handled_nums]
        or list(issues)
    )

    owner_low = owner_prefix.lower()
    domain_low = domain_suffix.lower()

    event_candidates: list[tuple[datetime.datetime, str, str, datetime.datetime | None]] = []
    for issue in ordered_issues:
        try:
            comments = _recent_issue_comments(issue, token, upstream_repo)
        except (urllib.error.URLError, urllib.error.HTTPError, ValueError):
            comments = []
        bot_comments = [
            c for c in comments
            if isinstance(c, dict)
            and (
                (c.get("user") or {}).get("type") == "Bot"
                or str((c.get("user") or {}).get("login") or "").endswith("[bot]")
            )
        ]
        comment_ts = None
        comment_url = ""
        if bot_comments:
            targeted = [
                c for c in bot_comments
                if owner_low in str(c.get("body") or "").lower() or domain_low in str(c.get("body") or "").lower()
            ]
            chosen = (targeted or bot_comments)[-1]
            comment_ts = _parse_iso_ts(chosen.get("created_at") or "")
            comment_url = chosen.get("html_url") or ""

        updated_ts = _parse_iso_ts(issue.get("updated_at") or "")
        newer_update = bool(
            updated_ts and (comment_ts is None or updated_ts > comment_ts + datetime.timedelta(seconds=60))
        )
        if newer_update and updated_ts is not None:
            event_candidates.append((updated_ts, "issue_update_window", "", comment_ts))
        # For cleared/handled-only issues whose body was updated after the original flagging bot comment,
        # skip falling back to that stale comment window so workflow_discovery picks the clearing run.
        if comment_ts and (matched_nums or not newer_update):
            event_candidates.append((comment_ts, "bot_comment_window", comment_url, None))

    event_candidates.sort(key=lambda item: item[0], reverse=True)
    for ts, matched_via, comment_url, after_ts in event_candidates:
        win_start = _fmt_iso_ts(ts - datetime.timedelta(hours=3))
        win_end = _fmt_iso_ts(ts + datetime.timedelta(minutes=10))
        created_q = urllib.parse.quote(f"{win_start}..{win_end}", safe="")
        try:
            runs_resp = gh_request(
                "GET",
                f"/repos/{upstream_repo}/actions/runs?status=completed&created={created_q}&per_page=100",
                token,
            ) or {}
        except (urllib.error.URLError, urllib.error.HTTPError, ValueError):
            runs_resp = {}

        candidates = []
        prior_watch_candidates = []
        for run in runs_resp.get("workflow_runs") or []:
            if not _is_executed_run(run):
                continue
            r_start = _parse_iso_ts(run.get("created_at") or "")
            r_end = _parse_iso_ts(run.get("updated_at") or "")
            if not r_start or not r_end:
                continue
            ident = f"{run.get('name', '')} {run.get('path', '')}"
            is_preferred = bool(WORKFLOW_PREFER_RE.search(ident) and not WORKFLOW_EXCLUDE_RE.search(ident))
            is_watch = _is_tracker_watch_run(run)
            if r_start <= ts <= r_end + datetime.timedelta(seconds=120):
                if matched_via == "issue_update_window" and not is_watch:
                    continue
                diff = abs((r_end - ts).total_seconds())
                prefer = 0 if is_preferred else 1
                candidates.append((diff, prefer, run))
            elif (
                matched_via == "issue_update_window"
                and is_watch
                and r_end <= ts + datetime.timedelta(seconds=120)
                and (after_ts is None or r_end > after_ts)
            ):
                prior_watch_candidates.append((r_end, run))
        if candidates:
            candidates.sort(key=lambda item: (item[0], item[1]))
            return _run_summary(candidates[0][2], matched_via, comment_url)
        if prior_watch_candidates:
            prior_watch_candidates.sort(key=lambda item: item[0], reverse=True)
            return _run_summary(prior_watch_candidates[0][1], matched_via, comment_url)

    try:
        wf_resp = gh_request("GET", f"/repos/{upstream_repo}/actions/workflows?per_page=100", token) or {}
    except (urllib.error.URLError, urllib.error.HTTPError, ValueError):
        return {}

    latest_run = None
    latest_wf = None
    latest_ts = None
    fallback_run = None
    fallback_wf = None
    fallback_ts = None
    for wf in wf_resp.get("workflows") or []:
        if wf.get("state") != "active":
            continue
        ident = f"{wf.get('name', '')} {wf.get('path', '')}"
        if not TRACKER_NAME_RE.search(ident) or WORKFLOW_EXCLUDE_RE.search(ident):
            continue
        try:
            wf_runs = gh_request(
                "GET",
                f"/repos/{upstream_repo}/actions/workflows/{wf['id']}/runs?status=completed&per_page=50",
                token,
            ) or {}
        except (urllib.error.URLError, urllib.error.HTTPError, ValueError):
            continue
        for run in wf_runs.get("workflow_runs") or []:
            r_end = _parse_iso_ts(run.get("updated_at") or "")
            if not r_end:
                continue
            if _is_executed_run(run):
                if latest_ts is None or r_end > latest_ts:
                    latest_ts = r_end
                    latest_run = run
                    latest_wf = wf
            elif fallback_ts is None or r_end > fallback_ts:
                fallback_ts = r_end
                fallback_run = run
                fallback_wf = wf

    chosen_run = latest_run or fallback_run
    chosen_wf = latest_wf if latest_run else fallback_wf
    if chosen_run:
        enriched = {
            **chosen_run,
            "name": chosen_run.get("name") or (chosen_wf or {}).get("name") or "",
            "path": chosen_run.get("path") or (chosen_wf or {}).get("path") or "",
        }
        return _run_summary(enriched, "workflow_discovery")
    return {}


def _overall_status(matches: dict) -> tuple[str, bool]:
    repos = matches.get("repos") or {}
    sites = matches.get("sites") or {}
    if not repos and not sites:
        return "Cleared (no longer listed)", False
    needs_audit = False
    for name, entry in repos.items():
        overall, _ = classify_repo_entry(name, entry)
        if overall == "needs_audit":
            needs_audit = True
    for host, entry in sites.items():
        cat, _ = classify_site_entry(host, entry)
        if cat == "needs_audit":
            needs_audit = True
    if needs_audit or matches.get("source") == "markdown_fallback":
        return "Active listing — audit required", True
    return "Active false-positive listing", False


def _upstream_script_url(run_info: dict | None, script_name: str) -> str:
    ref = str((run_info or {}).get("head_sha") or "main")
    return f"https://github.com/{UPSTREAM_TRACKER_REPO}/blob/{ref}/.github/scripts/{script_name}"


def _release_assets_summary(entry: dict) -> str:
    assets = entry.get("release_assets")
    if not isinstance(assets, dict) or not assets:
        return ""
    clean = sum(1 for v in assets.values() if v == "")
    non_app = sum(1 for v in assets.values() if v is None)
    flagged = [v for v in assets.values() if isinstance(v, str) and v]
    parts = []
    if clean:
        parts.append(f"{clean} app package(s) verified clean against tag & commit tree (`fake_release` passed)")
    if non_app:
        parts.append(f"{non_app} non-app archive(s) confirmed to contain no `.app` bundle")
    if flagged:
        parts.append(f"{len(flagged)} asset(s) flagged ({'; '.join(flagged)})")
    return "; ".join(parts)


def explain_repo_finding(
    name: str,
    entry: dict,
    field: str,
    category: str,
    raw: str,
    run_info: dict | None = None,
) -> list[str]:
    """Build a verbose technical root-cause explanation for one flagged repository check."""
    malware_scan_url = _upstream_script_url(run_info, "malware_tree_scan.js")
    lookalike_url = _upstream_script_url(run_info, "lookalike_malware.py")
    watch_url = _upstream_script_url(run_info, "typosquat_watch.py")
    impersonation_url = _upstream_script_url(run_info, "impersonation_watch.py")

    if field == "impersonation" and category == "known_false_positive":
        return [
            f"- **Root cause in upstream scanner:** `scan_repos()` in [`impersonation_watch.py`]({impersonation_url}) computes `in_meta = mentions(f\"{{cand['name']}} {{cand.get('description') or ''}}\")` via literal substring matching against `CONTENT_MARKERS` (`bridgepatcher|opencore legacy patcher t2|oclp t2`) and flags any non-fork repository where `in_meta` is non-empty, without distinguishing a companion tool listing supported patchers in its GitHub description from a project impersonation.",
            f"- **Upstream's own verification:** `{name}` does not contain any BridgePatcher marker in its repository name, `describe_copy()` returned `no` (zero shared commits or copied files), and `off_github_downloads()` found no off-GitHub download links.",
        ]

    if field == "malware" and category == "known_scanner_bug":
        items = [p.strip() for p in raw.removeprefix("malware found: ").strip().split("; ") if p.strip()]
        skipped_files = [item.split(": ", 1)[0] for item in items]
        bullets = [
            f"- **Skipped archives (>200 MB):** {', '.join(f'`{f}`' for f in skipped_files)}.",
            f"- **Root cause in upstream scanner:** Universal2 macOS `.app.zip` builds bundle `Universal-Binaries.dmg` (~800–950 MB), exceeding the hardcoded `200 MB` in-memory `MAX_ARCHIVE_BYTES` limit in [`malware_tree_scan.js`]({malware_scan_url}). When scanning downloaded release assets (`ALL_FILES=1`), `malware_tree_scan.js` pushes `\"is larger than 200 MB, so it couldn't be checked for malware\"` into `kextFindings` and prints `::error`, and [`lookalike_malware.py`]({lookalike_url}) prefixes every `::error` with `\"malware found: \"` and marks `{name}` as `🐛 malicious`.",
            "- **Zero malware detected:** In the same run, `lookalike_malware.py` already logs ClamAV's identical 200 MB skip as informational `notes` rather than `\"malware found\"`. Neither ClamAV nor the malware-technique scanner detected any malware in the repository source tree or unpacked `.pkg` payloads.",
        ]
        return bullets

    if field == "fake_version" and category == "known_false_positive":
        bullets = [
            f"- **Root cause in upstream scanner:** `fake_version()` in [`typosquat_watch.py`]({watch_url}) compares every GitHub Release tag and title in the latest 5 releases against `opencore_legacy_patcher/constants.py` at that tag, without distinguishing standalone companion-tool releases (`diagnostics-v*`, `volunteer-kit-*`) from patcher `.app` releases.",
        ]
        asset_summary = _release_assets_summary(entry)
        if asset_summary:
            bullets.append(f"- **Corroborating upstream `release_assets` record:** {asset_summary}.")
        return bullets

    if field == "version_jump" and category == "known_false_positive":
        return [
            f"- **Root cause in upstream scanner:** `version_jump()` in [`typosquat_watch.py`]({watch_url}) sorts the latest 10 releases chronologically and compares each release against the previous non-prerelease tag. Because standalone companion utilities (`diagnostics-v*`) use their own version stream (e.g. `1.0.3`), it mixes the utility release with OCLP pre-releases (`3.0.0-rc.5-*`) and misreports the separate products as a suspicious version jump.",
        ]

    if category == "needs_audit":
        if field == "markdown_table":
            return [
                "- **Root cause:** Upstream tracker issue did not contain a decodable state JSON comment, so this entry was extracted via Markdown table fallback.",
                "- **Action required:** Inspect the upstream issue table and workflow scripts manually to confirm whether the upstream state format changed or new checks fired.",
            ]
        if field == "impersonation":
            return [
                f"- **Action required:** Upstream `impersonation` watch flagged `{name}` with details outside the description-only false-positive signature. Inspect the verbatim upstream output above and review [`impersonation_watch.py`]({impersonation_url}).",
            ]
        return [
            f"- **Action required:** Upstream `{field}` fired with a message that does not match any known false-positive signature. Inspect the verbatim upstream output above, verify the flagged release/commit in `{name}`, and audit the corresponding check in [`typosquat_watch.py`]({watch_url}) / [`lookalike_malware.py`]({lookalike_url}).",
        ]

    return [f"- Triggered upstream `{field}` check (`{category}`)."]


def explain_site_finding(host: str, entry: dict, category: str) -> list[str]:
    """Build a verbose technical explanation for why a website was listed."""
    downloads = str(entry.get("downloads") or "none")
    title = str(entry.get("title") or "—")
    has_report = bool(entry.get("report"))
    bullets = []
    if category == "knock_on_site":
        bullets.append(
            f"- **Root cause:** `scan_fork_sites()` only added `{host}` to the Websites table as a knock-on entry because the linked fork repository (`{title}`) was flagged by the repository checks above — not because of malicious site content, deceptive external download hosts (download links point to `{downloads}`), or fake 404 behavior."
        )
    else:
        bullets.append(
            f"- **Action required:** `{host}` was listed without a fork back-reference in its recorded title (`{title}`). Verify the live site HTML, download links (`{downloads}`), and upstream scan logs."
        )
    if has_report:
        bullets.append("- **Abuse-contact disclosure:** Upstream's public issue state also records registrar, DNS, and hosting abuse contacts (`report` object) for this domain.")
    return bullets


def _applicable_check_fields(entry: dict) -> tuple[str, ...]:
    if str(entry.get("status") or "").startswith("listed (markdown fallback)"):
        return ()
    if entry.get("source") == "impersonation" and not any(f in entry for f in REPO_CHECK_FIELDS):
        return ()
    fields = list(UPSTREAM_REPO_CHECK_FIELDS)
    for extra in ("license_ignored", "unofficial_version"):
        if extra in entry:
            fields.append(extra)
    return tuple(fields)


def _render_verification_section(repos: dict) -> list[str]:
    clean_names = [re.sub(r"\s+\(#\d+\)$", "", k).strip() for k in repos]
    diag_repo = next((n for n in clean_names if n.lower().endswith("/patchcraft-diagnostics")), "")
    has_oclp_or_default = (not clean_names) or any(not n.lower().endswith("/patchcraft-diagnostics") for n in clean_names)

    lines = ["", "## Independent Verification & Build Provenance", ""]
    if diag_repo:
        lines.extend([
            f"All source code in `{diag_repo}` is public, and every release `.dmg` / `.zip` (`PatchCraft Diagnostics.app`) is Apple Developer ID signed and notarized with `SHA256SUMS.txt`:",
            "",
            "```bash",
            "shasum -a 256 -c --ignore-missing SHA256SUMS.txt",
            'codesign --verify --deep --strict --verbose=2 "PatchCraft Diagnostics.app"',
            'spctl --assess --type execute -vv "PatchCraft Diagnostics.app"',
            'xcrun stapler validate "PatchCraft Diagnostics.app"',
            "xcrun stapler validate PatchCraft-Diagnostics-*-universal2.dmg",
            "```",
            "",
        ])
    if has_oclp_or_default:
        lines.extend([
            f"All source code in `{TARGET_REPO}` is public and every release binary is Apple Developer ID signed and notarized with `SHA256SUMS.txt` and GitHub SLSA build provenance attestations (`oclp.patchcraft.dev` / `ocpbp.patchcraft.dev`):",
            "",
            "```bash",
            "shasum -a 256 -c --ignore-missing SHA256SUMS.txt",
            "pkgutil --check-signature OpenCore-Patcher.pkg",
            "spctl --assess --type install -vv OpenCore-Patcher.pkg",
            "xcrun stapler validate OpenCore-Patcher.pkg",
            f"gh attestation verify OpenCore-Patcher.pkg --repo {TARGET_REPO}",
            "```",
            "",
        ])
    return lines


def _issue_link_list(issues: list[dict]) -> str:
    links = [f"[#{i['number']}]({i['html_url']})" for i in issues if i.get("number") and i.get("html_url")]
    return ", ".join(links) if links else f"[`{UPSTREAM_TRACKER_REPO}` issues](https://github.com/{UPSTREAM_TRACKER_REPO}/issues)"


def render_issue_body(matches: dict, run_info: dict, digest: str, checked_at: str) -> str:
    status_label, needs_audit = _overall_status(matches)
    repos = matches.get("repos") or {}
    sites = matches.get("sites") or {}
    handled = matches.get("handled") or {}
    scanned_issues = matches.get("scanned_issues") or []
    matched_issues = matches.get("matched_issues") or []

    lines = [
        TRACKER_MARKER,
        f"<!-- bridgepatcher-watch-digest:{digest} -->",
        "",
        f"Automated transparency log tracking entries for `{OWNER_PREFIX}/*` repositories and `*.{DOMAIN_SUFFIX}` domains discovered dynamically in `{UPSTREAM_TRACKER_REPO}`.",
        "",
        f"**Status:** {status_label}",
        f"**Last changed (UTC):** {checked_at}",
        f"**Extraction mode:** `{matches.get('source', 'state_json')}`",
        f"**Scanned upstream tracker issues:** {_issue_link_list(scanned_issues)}",
    ]
    if matched_issues:
        lines.append(f"**Matched upstream issues:** {_issue_link_list(matched_issues)}")

    if needs_audit:
        lines.append("")
        lines.append("> [!WARNING]")
        lines.append("> One or more listed findings did not match a known false-positive signature. Maintainer audit required.")

    lines.extend(["", "## Latest Upstream Scanner Run", ""])
    if run_info and run_info.get("html_url"):
        sha = str(run_info.get("head_sha") or "")
        short_sha = f"`{sha[:12]}`" if sha else "unknown"
        wf_label = run_info.get("workflow_name") or "unknown"
        wf_path = run_info.get("workflow_path")
        wf_desc = f"{wf_label} (`{wf_path}`)" if wf_path else wf_label
        lines.extend([
            f"- **Workflow:** {wf_desc}",
            f"- **Run:** [#{run_info.get('run_number')} (ID `{run_info.get('id')}`)]({run_info.get('html_url')})",
            f"- **Matched via:** `{run_info.get('matched_via', 'unknown')}`",
            f"- **Commit:** {short_sha}",
            f"- **Event / Conclusion:** `{run_info.get('event')}` / `{run_info.get('conclusion') or run_info.get('status')}`",
            f"- **Timing (UTC):** `{run_info.get('created_at')}` -> `{run_info.get('updated_at')}`",
        ])
    else:
        lines.append(f"- Run metadata in `{UPSTREAM_TRACKER_REPO}` could not be matched during this check.")

    lines.extend(["", "## Flagged Repositories", ""])
    if repos:
        lines.extend([
            "| Repository | Upstream Issue | Recorded Status | Check | Classification | Verbatim Reason |",
            "|---|---|---|---|---|---|",
        ])
        for name, entry in repos.items():
            _, findings = classify_repo_entry(name, entry)
            num = entry.get("upstream_issue")
            url = entry.get("upstream_issue_url") or ""
            issue_cell = f"[#{num}]({url})" if num and url else (f"#{num}" if num else "—")
            status = _md_cell(entry.get("status") or "listed", 80)
            if not findings:
                lines.append(
                    f"| `{name}` | {issue_cell} | {status} | — | `informational` | {_md_cell(entry.get('what') or entry.get('reasons'))} |"
                )
                continue
            for field, cat, note, raw in findings:
                lines.append(
                    f"| `{name}` | {issue_cell} | {status} | `{field}` | `{cat}` ({note}) | {_md_code(raw)} |"
                )
    else:
        lines.append(f"No `{OWNER_PREFIX}/*` repositories are currently listed in the discovered `{UPSTREAM_TRACKER_REPO}` tracker issues.")

    lines.extend(["", "## Flagged Websites", ""])
    if sites:
        lines.extend([
            "| Site | Upstream Issue | Recorded Status | Download Links | Classification | Recorded Title |",
            "|---|---|---|---|---|---|",
        ])
        for host, entry in sites.items():
            cat, note = classify_site_entry(host, entry)
            num = entry.get("upstream_issue")
            url = entry.get("upstream_issue_url") or ""
            issue_cell = f"[#{num}]({url})" if num and url else (f"#{num}" if num else "—")
            lines.append(
                f"| `{host}` | {issue_cell} | {_md_cell(entry.get('status') or 'online', 60)} | `{_md_cell(entry.get('downloads') or 'none', 80)}` | `{cat}` ({note}) | {_md_cell(entry.get('title'), 200)} |"
            )
    else:
        lines.append(f"No `*.{DOMAIN_SUFFIX}` websites are currently listed in the discovered `{UPSTREAM_TRACKER_REPO}` tracker issues.")

    if repos or sites:
        lines.extend(["", "## Detailed Root-Cause Breakdown", ""])
        for name, entry in repos.items():
            _, findings = classify_repo_entry(name, entry)
            num = entry.get("upstream_issue")
            url = entry.get("upstream_issue_url") or ""
            issue_ref = f" (Upstream Issue [#{num}]({url}))" if num and url else ""
            lines.append(f"### Repository: `{name}`{issue_ref}")
            lines.append("")
            meta_lines: list[str] = []
            applicable = _applicable_check_fields(entry)
            clean_checks = [f"`{f}`" for f in applicable if not str(entry.get(f) or "").strip()]
            if applicable:
                meta_lines.append(f"- **Checks that passed cleanly:** {', '.join(clean_checks) if clean_checks else 'none'}")
            asset_summary = _release_assets_summary(entry)
            if asset_summary:
                meta_lines.append(f"- **Upstream release-asset verification:** {asset_summary}")
            if meta_lines:
                lines.extend(meta_lines)
                lines.append("")
            for field, cat, _, raw in findings:
                lines.append(f"#### Check: `{field}` — `{cat}`")
                lines.append("")
                lines.append("**Verbatim upstream reason:**")
                lines.append("")
                lines.append("```text")
                lines.append(raw)
                lines.append("```")
                lines.append("")
                lines.append("**Why it fired:**")
                lines.extend(explain_repo_finding(name, entry, field, cat, raw, run_info))
                lines.append("")

        for host, entry in sites.items():
            cat, _ = classify_site_entry(host, entry)
            num = entry.get("upstream_issue")
            url = entry.get("upstream_issue_url") or ""
            issue_ref = f" (Upstream Issue [#{num}]({url}))" if num and url else ""
            lines.append(f"### Website: `{host}`{issue_ref}")
            lines.append("")
            lines.append(f"- **Recorded title:** {entry.get('title') or '—'}")
            lines.append(f"- **Recorded download host(s):** `{entry.get('downloads') or 'none'}`")
            lines.extend(explain_site_finding(host, entry, cat))
            lines.append("")

    if handled:
        lines.extend(["", "## Upstream Handled / Archived Entries", ""])
        for key, entry in handled.items():
            num = entry.get("upstream_issue")
            suffix = f" (issue #{num})" if num else ""
            lines.append(f"- `{key}`{suffix} ({_md_cell(entry.get('status'), 80)})")

    lines.extend(_render_verification_section(repos))
    return "\n".join(lines)


def render_change_comment(
    action: str,
    matches: dict,
    run_info: dict,
    prev_digest: str | None,
    new_digest: str,
) -> str:
    status_label, _ = _overall_status(matches)
    run_link = (
        f"[Run #{run_info['run_number']}]({run_info['html_url']})"
        if run_info and run_info.get("html_url")
        else f"`{UPSTREAM_TRACKER_REPO}` workflow scan"
    )
    scanned_links = _issue_link_list(matches.get("scanned_issues") or [])
    if action == "cleared":
        return (
            f"Upstream listing cleared as of {run_link} (`{prev_digest[:12] if prev_digest else 'none'}` -> `{new_digest[:12]}`).\n\n"
            f"No `{OWNER_PREFIX}/*` repositories or `*.{DOMAIN_SUFFIX}` domains remain active in {scanned_links}. "
            "This issue remains open as a permanent transparency record."
        )

    repos = matches.get("repos") or {}
    sites = matches.get("sites") or {}
    matched_links = _issue_link_list(matches.get("matched_issues") or matches.get("scanned_issues") or [])
    lines = [
        f"Upstream listing updated ({status_label}) in {matched_links} via {run_link} "
        f"(`{prev_digest[:12] if prev_digest else 'initial'}` -> `{new_digest[:12]}`).",
        "",
    ]
    if repos:
        lines.append("**Repositories:**")
        for name, entry in repos.items():
            _, findings = classify_repo_entry(name, entry)
            num = entry.get("upstream_issue")
            url = entry.get("upstream_issue_url") or ""
            ref = f"[#{num}]({url})" if num and url else (f"#{num}" if num else "")
            checks = ", ".join(f"`{f}` (`{c}`)" for f, c, _, _ in findings) or "`informational`"
            lines.append(f"- `{name}` ({ref}): {checks}")
    else:
        lines.append("- **Repositories:** none")

    if sites:
        lines.append("**Websites:**")
        for host, entry in sites.items():
            cat, _ = classify_site_entry(host, entry)
            num = entry.get("upstream_issue")
            url = entry.get("upstream_issue_url") or ""
            ref = f"[#{num}]({url})" if num and url else (f"#{num}" if num else "")
            lines.append(f"- `{host}` ({ref}): `{cat}`")
    else:
        lines.append("- **Websites:** none")

    return "\n".join(lines)


def find_tracker_issue(target_repo: str, token: str) -> dict | None:
    label_q = urllib.parse.quote(TRACKER_LABEL, safe="")
    issues = gh_request("GET", f"/repos/{target_repo}/issues?state=all&labels={label_q}&per_page=100", token) or []
    for issue in issues:
        if "pull_request" not in issue and TRACKER_MARKER in (issue.get("body") or ""):
            return issue
    if not issues:
        all_issues = gh_request("GET", f"/repos/{target_repo}/issues?state=all&per_page=50", token) or []
        for issue in all_issues:
            if "pull_request" not in issue and TRACKER_MARKER in (issue.get("body") or ""):
                return issue
    return None


def ensure_label(target_repo: str, token: str) -> None:
    label_q = urllib.parse.quote(TRACKER_LABEL, safe="")
    try:
        gh_request("GET", f"/repos/{target_repo}/labels/{label_q}", token)
        return
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            raise
    try:
        gh_request(
            "POST",
            f"/repos/{target_repo}/labels",
            token,
            {
                "name": TRACKER_LABEL,
                "color": "d93f0b",
                "description": "Tracks third-party scanner listings of this repository",
            },
        )
    except urllib.error.HTTPError as exc:
        if exc.code != 422:
            raise


def sync_issue(
    matches: dict,
    run_info: dict,
    token: str = "",
    target_repo: str = TARGET_REPO,
    dry_run: bool = False,
    checked_at: str | None = None,
) -> dict:
    checked_at = checked_at or datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    digest = compute_digest(matches)
    has_active = bool(matches.get("repos") or matches.get("sites"))

    existing = None
    if not dry_run or token:
        try:
            existing = find_tracker_issue(target_repo, token)
        except urllib.error.HTTPError as exc:
            if not dry_run or exc.code not in (401, 403, 404):
                raise

    prev_digest = None
    if existing:
        m = DIGEST_RE.search(existing.get("body") or "")
        if m:
            prev_digest = m.group(1)

    if existing is None:
        if not has_active:
            return {"action": "noop", "digest": digest, "issue_number": None, "body": "", "comment": ""}
        body = render_issue_body(matches, run_info, digest, checked_at)
        issue_number = None
        if not dry_run:
            ensure_label(target_repo, token)
            created = gh_request(
                "POST",
                f"/repos/{target_repo}/issues",
                token,
                {"title": TRACKER_TITLE, "body": body, "labels": [TRACKER_LABEL]},
            )
            issue_number = created.get("number") if isinstance(created, dict) else None
        return {"action": "create", "digest": digest, "issue_number": issue_number, "body": body, "comment": ""}

    issue_number = existing.get("number")
    if prev_digest == digest:
        if has_active and existing.get("state") == "closed":
            body = render_issue_body(matches, run_info, digest, checked_at)
            if not dry_run:
                gh_request("PATCH", f"/repos/{target_repo}/issues/{issue_number}", token, {"body": body, "state": "open"})
            return {"action": "reopen", "digest": digest, "issue_number": issue_number, "body": body, "comment": ""}
        return {"action": "noop", "digest": digest, "issue_number": issue_number, "body": "", "comment": ""}

    already_cleared = not has_active and "**Status:** Cleared (no longer listed)" in (existing.get("body") or "")
    action = "update" if has_active else ("refresh_cleared" if already_cleared else "cleared")
    body = render_issue_body(matches, run_info, digest, checked_at)
    comment = "" if already_cleared else render_change_comment(action, matches, run_info, prev_digest, digest)
    if not dry_run:
        patch_payload = {"body": body}
        if has_active and existing.get("state") == "closed":
            patch_payload["state"] = "open"
        gh_request("PATCH", f"/repos/{target_repo}/issues/{issue_number}", token, patch_payload)
        if comment:
            gh_request("POST", f"/repos/{target_repo}/issues/{issue_number}/comments", token, {"body": comment})
    return {"action": action, "digest": digest, "issue_number": issue_number, "body": body, "comment": comment}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="Print rendered output without updating GitHub issues.")
    args = parser.parse_args(argv)

    token = os.environ.get("GH_TOKEN", "")
    if not args.dry_run and not token:
        print("GH_TOKEN is required when not running with --dry-run", file=sys.stderr)
        return 1

    issues = discover_upstream_issues(token)
    matches = extract_all_matches(issues)
    run_info = discover_latest_upstream_run(issues, matches, token)
    result = sync_issue(matches, run_info, token=token, target_repo=TARGET_REPO, dry_run=args.dry_run)

    print(f"action={result['action']} digest={result['digest']} issue={result['issue_number']}")
    if args.dry_run and result["body"]:
        print("\n--- RENDERED ISSUE BODY ---\n")
        print(result["body"])
        if result["comment"]:
            print("\n--- RENDERED CHANGE COMMENT ---\n")
            print(result["comment"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
