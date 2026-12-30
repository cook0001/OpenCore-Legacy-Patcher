#!/usr/bin/env python3
"""Update pinned PatchCraft assets (PatcherSupportPkg & LegacyMacKexts) in OCLP.

Checks latest stable releases of cook0001/PatcherSupportPkg and
cook0001/LegacyMacKexts (AngleMetalFixup, KeplerFixup, CoreTrustAnchor).
For each newer stable release:
  - Verifies exact SHA-256 against release SHA256SUMS.txt / sha256sum.txt and
    GitHub's published release asset digest when present.
  - For LegacyMacKexts, extracts only <KextName>.kext/... entries (rejecting
    path traversal, symlinks, or missing Info.plist/Mach-O) and repackages clean
    deterministic RELEASE/DEBUG zips into payloads/Kexts/Misc/.
  - Updates opencore_legacy_patcher/constants.py and matching version assertions
    in tests/test_efi_builder_regressions.py.

Never auto-merges; changes are tested and opened as a draft PR by the workflow.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import pathlib
import re
import tempfile
import urllib.request
import zipfile
from dataclasses import dataclass
from typing import Any

FIXED_ZIP_DATE = (2026, 1, 1, 0, 0, 0)


@dataclass(frozen=True)
class KextAssetSpec:
    name: str
    source_repo: str
    const_attr: str
    tag_prefix: str
    bundle_name: str
    subdir: str = "Misc"


PSP_REPO = "cook0001/PatcherSupportPkg"

KEXT_SPECS: tuple[KextAssetSpec, ...] = (
    KextAssetSpec(
        name="AngleMetalFixup",
        source_repo="cook0001/LegacyMacKexts",
        const_attr="anglemetalfixup_version",
        tag_prefix="AngleMetalFixup-v",
        bundle_name="AngleMetalFixup.kext",
    ),
    KextAssetSpec(
        name="KeplerFixup",
        source_repo="cook0001/LegacyMacKexts",
        const_attr="kepler_fixup_version",
        tag_prefix="KeplerFixup-v",
        bundle_name="KeplerFixup.kext",
    ),
    KextAssetSpec(
        name="CoreTrustAnchor",
        source_repo="cook0001/LegacyMacKexts",
        const_attr="coretrust_anchor_version",
        tag_prefix="CoreTrustAnchor-v",
        bundle_name="CoreTrustAnchor.kext",
    ),
)


def parse_semver(ver: str) -> tuple[int, ...]:
    nums = [int(n) for n in re.findall(r"\d+", ver.strip().lstrip("vV").split("-", 1)[0])]
    return tuple(nums) if nums else (0,)


def is_newer(candidate: str, current: str) -> bool:
    a, b = parse_semver(candidate), parse_semver(current)
    width = max(len(a), len(b))
    return a + (0,) * (width - len(a)) > b + (0,) * (width - len(b))


def is_stable_version_tag(tag: str, prefix: str = "") -> str | None:
    raw = tag.strip()
    if prefix:
        if not raw.startswith(prefix):
            return None
        ver = raw[len(prefix) :].lstrip("vV")
    else:
        ver = raw.lstrip("vV")
    low = raw.lower()
    if any(tok in low for tok in ("-test", "-rc", "-beta", "-alpha", "-arm64", "staging-")):
        return None
    if not re.fullmatch(r"\d+\.\d+(?:\.\d+)*", ver):
        return None
    return ver


def parse_sha256sums(text: str) -> dict[str, str]:
    checksums: dict[str, str] = {}
    for line in text.splitlines():
        m = re.match(r"^\s*([0-9a-fA-F]{64})\s+\*?(.+?)\s*$", line)
        if m:
            filename = pathlib.PurePosixPath(m.group(2).strip()).name
            checksums[filename] = m.group(1).lower()
    return checksums


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest().lower()


def verify_asset_sha256(
    filename: str,
    data: bytes,
    sums_map: dict[str, str],
    github_digest: str = "",
) -> str:
    actual = sha256_bytes(data)
    expected = sums_map.get(filename)
    if not expected:
        raise ValueError(f"Checksum missing for {filename} in release checksums file")
    if actual != expected:
        raise ValueError(f"SHA-256 mismatch for {filename}: expected {expected}, got {actual}")
    if github_digest.startswith("sha256:"):
        gh_expected = github_digest.removeprefix("sha256:").lower()
        if actual != gh_expected:
            raise ValueError(f"GitHub digest mismatch for {filename}: expected {gh_expected}, got {actual}")
    return actual


def repackage_kext_zip(src_zip_bytes: bytes, bundle_name: str, out_path: pathlib.Path) -> None:
    """Extract only <bundle_name>/... entries into a clean deterministic zip."""
    prefix = f"{bundle_name}/"
    kext_stem = bundle_name.removesuffix(".kext")
    info_plist = f"{prefix}Contents/Info.plist"
    macho_bin = f"{prefix}Contents/MacOS/{kext_stem}"

    with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as tmp:
        tmp.write(src_zip_bytes)
        tmp_path = pathlib.Path(tmp.name)

    try:
        entries: list[tuple[zipfile.ZipInfo, bytes]] = []
        found_names: set[str] = set()
        with zipfile.ZipFile(tmp_path, "r") as zin:
            for info in zin.infolist():
                name = info.filename
                if name.startswith("/") or ".." in pathlib.PurePosixPath(name).parts:
                    raise ValueError(f"Unsafe zip entry path: {name}")
                # Reject symlinks (Unix S_IFLNK = 0o120000)
                if ((info.external_attr >> 16) & 0o170000) == 0o120000:
                    raise ValueError(f"Refusing symlink inside kext archive: {name}")
                if not name.startswith(prefix):
                    continue
                found_names.add(name)
                payload = b"" if info.is_dir() else zin.read(info)
                entries.append((info, payload))

        if info_plist not in found_names:
            raise ValueError(f"Repackaged archive missing required {info_plist}")
        if macho_bin not in found_names:
            raise ValueError(f"Repackaged archive missing required {macho_bin}")

        entries.sort(key=lambda pair: pair[0].filename)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zout:
            for orig, payload in entries:
                zi = zipfile.ZipInfo(orig.filename, date_time=FIXED_ZIP_DATE)
                zi.external_attr = orig.external_attr
                zi.compress_type = zipfile.ZIP_STORED if orig.is_dir() else zipfile.ZIP_DEFLATED
                zout.writestr(zi, payload)
    finally:
        tmp_path.unlink(missing_ok=True)


def read_constant_version(constants_text: str, attr: str) -> str:
    m = re.search(rf"self\.{re.escape(attr)}\s*(?::\s*str)?\s*=\s*['\"]([^'\"]+)['\"]", constants_text)
    if not m:
        raise ValueError(f"Could not find self.{attr} in constants.py")
    return m.group(1).strip()


def replace_constant_version(constants_text: str, attr: str, old_ver: str, new_ver: str) -> str:
    pattern = re.compile(
        rf"(self\.{re.escape(attr)}\s*(?::\s*str)?\s*=\s*['\"]){re.escape(old_ver)}(['\"])"
    )
    next_text, count = pattern.subn(rf"\g<1>{new_ver}\g<2>", constants_text, count=1)
    if count != 1:
        raise ValueError(f"Expected 1 replacement for self.{attr}, performed {count}")
    return next_text


def gh_json(url: str, token: str) -> Any:
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "patchcraft-oclp-asset-updater",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def download_bytes(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "patchcraft-oclp-asset-updater"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return resp.read()


def find_asset(release: dict[str, Any], filename: str) -> dict[str, Any] | None:
    for asset in release.get("assets") or []:
        if str(asset.get("name") or "") == filename:
            return asset
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=".", help="Path to OpenCore-Legacy-Patcher repo root")
    parser.add_argument("--dry-run", action="store_true", help="Report available updates without modifying files")
    parser.add_argument("--summary-out", default="", help="Optional path to write markdown summary")
    args = parser.parse_args()

    repo_root = pathlib.Path(args.root).resolve()
    constants_path = repo_root / "opencore_legacy_patcher" / "constants.py"
    constants_text = constants_path.read_text(encoding="utf-8")
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or ""

    updates: list[dict[str, Any]] = []

    # 1. Check PatcherSupportPkg
    cur_psp = read_constant_version(constants_text, "patcher_support_pkg_version")
    psp_releases = gh_json(f"https://api.github.com/repos/{PSP_REPO}/releases?per_page=15", token)
    for rel in psp_releases:
        if rel.get("draft") or rel.get("prerelease"):
            continue
        ver = is_stable_version_tag(str(rel.get("tag_name") or ""))
        if not ver:
            continue
        if is_newer(ver, cur_psp):
            dmg_asset = find_asset(rel, "Universal-Binaries.dmg")
            sums_asset = find_asset(rel, "sha256sum.txt") or find_asset(rel, "SHA256SUMS.txt")
            if not dmg_asset or not sums_asset:
                raise RuntimeError(f"PatcherSupportPkg {ver} is missing Universal-Binaries.dmg or sha256sum.txt")
            sums_map = parse_sha256sums(download_bytes(sums_asset["browser_download_url"]).decode("utf-8"))
            dmg_sha = sums_map.get("Universal-Binaries.dmg")
            if not dmg_sha:
                raise RuntimeError(f"PatcherSupportPkg {ver} sha256sum.txt missing Universal-Binaries.dmg entry")
            if str(dmg_asset.get("digest") or "").startswith("sha256:"):
                gh_sha = dmg_asset["digest"].removeprefix("sha256:").lower()
                if gh_sha != dmg_sha:
                    raise RuntimeError(f"PatcherSupportPkg {ver} GitHub digest mismatch: {gh_sha} != {dmg_sha}")
            updates.append({
                "component": "PatcherSupportPkg",
                "source_repo": PSP_REPO,
                "old_version": cur_psp,
                "new_version": ver,
                "tag": rel["tag_name"],
                "url": rel["html_url"],
                "sha256": {"Universal-Binaries.dmg": dmg_sha},
            })
            if not args.dry_run:
                constants_text = replace_constant_version(constants_text, "patcher_support_pkg_version", cur_psp, ver)
                reg_test = repo_root / "tests" / "test_efi_builder_regressions.py"
                if reg_test.exists():
                    t_raw = reg_test.read_text(encoding="utf-8")
                    t_next = t_raw.replace(
                        f'self.assertEqual(c.patcher_support_pkg_version, "{cur_psp}")',
                        f'self.assertEqual(c.patcher_support_pkg_version, "{ver}")',
                    )
                    if t_next != t_raw:
                        reg_test.write_text(t_next, encoding="utf-8")
        break

    # 2. Check LegacyMacKexts components
    lmk_releases = gh_json("https://api.github.com/repos/cook0001/LegacyMacKexts/releases?per_page=30", token)
    for spec in KEXT_SPECS:
        cur_ver = read_constant_version(constants_text, spec.const_attr)
        for rel in lmk_releases:
            if rel.get("draft") or rel.get("prerelease"):
                continue
            ver = is_stable_version_tag(str(rel.get("tag_name") or ""), spec.tag_prefix)
            if not ver:
                continue
            if is_newer(ver, cur_ver):
                sums_asset = find_asset(rel, "SHA256SUMS.txt")
                rel_asset = find_asset(rel, f"{spec.name}-{ver}-Release.zip")
                dbg_asset = find_asset(rel, f"{spec.name}-{ver}-Debug.zip")
                if not sums_asset or not rel_asset or not dbg_asset:
                    raise RuntimeError(f"{spec.name} {ver} missing expected Release/Debug zip or SHA256SUMS.txt")
                sums_map = parse_sha256sums(download_bytes(sums_asset["browser_download_url"]).decode("utf-8"))
                verified_shas: dict[str, str] = {}

                if not args.dry_run:
                    misc_dir = repo_root / "payloads" / "Kexts" / spec.subdir
                    for variant, asset in (("RELEASE", rel_asset), ("DEBUG", dbg_asset)):
                        raw_zip = download_bytes(asset["browser_download_url"])
                        verified_shas[asset["name"]] = verify_asset_sha256(
                            asset["name"], raw_zip, sums_map, str(asset.get("digest") or "")
                        )
                        out_zip = misc_dir / f"{spec.name}-v{ver}-{variant}.zip"
                        repackage_kext_zip(raw_zip, spec.bundle_name, out_zip)
                        old_zip = misc_dir / f"{spec.name}-v{cur_ver}-{variant}.zip"
                        if old_zip.exists() and old_zip != out_zip:
                            old_zip.unlink()
                    constants_text = replace_constant_version(constants_text, spec.const_attr, cur_ver, ver)
                else:
                    verified_shas[rel_asset["name"]] = sums_map.get(rel_asset["name"], "")
                    verified_shas[dbg_asset["name"]] = sums_map.get(dbg_asset["name"], "")

                updates.append({
                    "component": spec.name,
                    "source_repo": spec.source_repo,
                    "old_version": cur_ver,
                    "new_version": ver,
                    "tag": rel["tag_name"],
                    "url": rel["html_url"],
                    "sha256": verified_shas,
                })
            break

    if updates and not args.dry_run:
        constants_path.write_text(constants_text, encoding="utf-8")

    summary_lines = [
        "### PatchCraft Asset Updates",
        "",
        "| Component | Previous | New | Release |",
        "| --- | --- | --- | --- |",
    ]
    for u in updates:
        summary_lines.append(
            f"| `{u['component']}` | `{u['old_version']}` | `{u['new_version']}` | [{u['tag']}]({u['url']}) |"
        )
    summary_lines.append("")
    if updates:
        summary_lines.append("Verified SHA-256 digests:")
        summary_lines.append("```text")
        for u in updates:
            for fname, digest in sorted(u["sha256"].items()):
                summary_lines.append(f"{digest}  {fname}")
        summary_lines.append("```")
    summary_md = "\n".join(summary_lines) + "\n"

    if args.summary_out:
        pathlib.Path(args.summary_out).write_text(summary_md, encoding="utf-8")

    print(json.dumps({"dry_run": args.dry_run, "changed": bool(updates), "updates": updates}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
