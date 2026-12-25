#!/usr/bin/env python3
"""
Build-Project.command: Generate standard and/or OCPBP-bundled OpenCore-Patcher apps and installers
"""

import os
import sys
import time
import argparse
import subprocess

from pathlib import Path
from typing import Optional

from ci_tooling.build_modules import (
    application,
    disk_images,
    package,
    sign_notarize
)


def resolve_git_branch(
    git_branch: Optional[str],
    release_tag: Optional[str] = None,
    repo_root: Optional[Path] = None,
) -> Optional[str]:
    """
    Resolve the git ref embedded into Info.plist so tagged release builds do not
    fall back to an untagged branch name and trigger self-update loops.
    """
    if release_tag:
        tag = release_tag.removeprefix("refs/tags/").strip()
        if tag:
            return f"refs/tags/{tag}"

    branch = git_branch.strip() if isinstance(git_branch, str) else None
    if branch and (branch.startswith("refs/tags/") or branch.startswith("refs/pull/")):
        return branch

    if branch in (None, "", "main", "refs/heads/main"):
        cwd = repo_root or Path(__file__).resolve().parent
        try:
            tags_proc = subprocess.run(
                ["git", "tag", "--points-at", "HEAD"],
                cwd=cwd,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                check=False,
            )
            exact_tags = [line.strip() for line in tags_proc.stdout.splitlines() if line.strip()] if tags_proc.returncode == 0 else []
            if exact_tags:
                from opencore_legacy_patcher.support import updates as _updates

                release_candidates = [
                    (key, tag)
                    for tag in exact_tags
                    if not _updates.is_test_release_tag(tag)
                    and (key := _updates.parse_release_version(tag, allow_test_tag=False)) is not None
                ]
                if release_candidates:
                    best_tag = max(release_candidates, key=lambda item: item[0])[1]
                    return f"refs/tags/{best_tag}"

                non_test_tags = [tag for tag in exact_tags if not _updates.is_test_release_tag(tag)]
                if non_test_tags:
                    return f"refs/tags/{non_test_tags[0]}"
                return f"refs/tags/{exact_tags[0]}"

            proc = subprocess.run(
                ["git", "describe", "--exact-match", "--tags", "HEAD"],
                cwd=cwd,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                check=False,
            )
            exact_tag = proc.stdout.strip()
            if proc.returncode == 0 and exact_tag:
                return f"refs/tags/{exact_tag}"
        except OSError:
            pass

    return git_branch


def main() -> None:
    """
    Parse Command Line Arguments
    """

    parser = argparse.ArgumentParser(description="Build OpenCore Legacy Patcher Suite", add_help=False)

    # Signing Parameters
    parser.add_argument("--application-signing-identity", type=str, help="Application Signing Identity")
    parser.add_argument("--installer-signing-identity", type=str, help="Installer Signing Identity")

    # Notarization Parameters
    parser.add_argument("--notarization-apple-id", type=str, help="Notarization Apple ID", default=None)
    parser.add_argument("--notarization-password", type=str, help="Notarization Password", default=None)
    parser.add_argument("--notarization-team-id", type=str, help="Notarization Team ID", default=None)
    parser.add_argument("--notarization-keychain-profile", type=str, help="Notarization Keychain Profile (xcrun notarytool)", default=None)

    # GitHub Actions CI/CD Parameters
    parser.add_argument("--git-branch", type=str, help="Git Branch", default=None)
    parser.add_argument("--release-tag", type=str, help="Explicit release tag to embed as refs/tags/<tag>", default=None)
    parser.add_argument("--git-commit-url", type=str, help="Git Commit URL", default=None)
    parser.add_argument("--git-commit-date", type=str, help="Git Commit Date", default=None)

    # Local Build Parameters
    parser.add_argument("--reset-dmg-cache", action="store_true", help="Redownload PatcherSupportPkg.dmg and regenerate payloads.dmg", default=False)
    parser.add_argument("--reset-pyinstaller-cache", action="store_true", help="Clean PyInstaller Cache", default=False)
    parser.add_argument(
        "--build-variant",
        type=str,
        choices=["standard", "ocpbp", "all"],
        default="standard",
        help="Build variant: standard (regular OCLP), ocpbp (OCPBP-bundled OCLP + standalone ocpbp), or all (both)",
    )

    # CI/CD Parameters for individual steps
    # If not specified, will run all steps for the selected --build-variant
    parser.add_argument("--run-as-individual-steps", action="store_true", help="CI: Run as individual steps", default=False)
    parser.add_argument("--prepare-application", action="store_true", help="CI: Prepare Application", default=False)
    parser.add_argument("--prepare-ocpbp", action="store_true", help="CI: Prepare Headless ocpbp Binary", default=False)
    parser.add_argument("--prepare-package", action="store_true", help="CI: Prepare Package", default=False)
    parser.add_argument("--prepare-assets", action="store_true", help="CI: Prepare Assets", default=False)

    # Analytics Parameters
    parser.add_argument("--analytics-key", type=str, help="Analytics Key", default=None)
    parser.add_argument("--analytics-endpoint", type=str, help="Analytics Endpoint", default=None)

    # Help
    parser.add_argument("--help", action="store_true", help="Show this help message and exit", default=False)

    # Parse Arguments
    args = parser.parse_args()

    if args.help:
        parser.print_help()
        print("\n\nExamples:")
        print("$ python3 Build-Project.command                      # Standard OCLP build")
        print("$ python3 Build-Project.command --build-variant ocpbp  # OCPBP-bundled OCLP + standalone ocpbp")
        print("$ python3 Build-Project.command --build-variant all    # Both Standard and OCPBP builds")
        sys.exit(0)

    # Set 'Current Working Directory' to script directory
    repo_root = Path(__file__).resolve().parent
    os.chdir(repo_root)

    resolved_git_branch = resolve_git_branch(args.git_branch, release_tag=args.release_tag, repo_root=repo_root)

    build_standard = args.build_variant in ("standard", "all")
    build_ocpbp = args.build_variant in ("ocpbp", "all")

    if (args.run_as_individual_steps is False) or (args.run_as_individual_steps and args.prepare_assets):
        disk_images.GenerateDiskImages(args.reset_dmg_cache).generate()

    if (args.run_as_individual_steps is False and build_ocpbp) or (args.run_as_individual_steps and args.prepare_ocpbp):
        headless_builder = application.GenerateHeadlessApplication(
            reset_pyinstaller_cache=args.reset_pyinstaller_cache,
        )
        headless_builder.generate()

        sign_notarize.SignAndNotarize(
            path=Path("dist/ocpbp"),
            signing_identity=args.application_signing_identity,
            notarization_apple_id=args.notarization_apple_id,
            notarization_password=args.notarization_password,
            notarization_team_id=args.notarization_team_id,
            notarization_keychain_profile=args.notarization_keychain_profile,
            entitlements=Path("./ci_tooling/entitlements/entitlements.plist"),
        ).sign_and_notarize()

        headless_builder.stage_standalone_bundle(Path("dist/ocpbp-standalone"))

    if (args.run_as_individual_steps is False) or (args.run_as_individual_steps and args.prepare_application):
        # Prepare Privileged Helper Tool
        sign_notarize.SignAndNotarize(
            path=Path("./ci_tooling/privileged_helper_tool/com.dortania.opencore-legacy-patcher.privileged-helper"),
            signing_identity=args.application_signing_identity,
            notarization_apple_id=args.notarization_apple_id,
            notarization_password=args.notarization_password,
            notarization_team_id=args.notarization_team_id,
            notarization_keychain_profile=args.notarization_keychain_profile,
        ).sign_and_notarize()

        if build_standard:
            application.GenerateApplication(
                reset_pyinstaller_cache=args.reset_pyinstaller_cache,
                git_branch=resolved_git_branch,
                git_commit_url=args.git_commit_url,
                git_commit_date=args.git_commit_date,
                analytics_key=args.analytics_key,
                analytics_endpoint=args.analytics_endpoint,
                include_ocpbp=False,
                output_dir=Path("./dist"),
            ).generate()

            sign_notarize.SignAndNotarize(
                path=Path("dist/OpenCore-Patcher.app"),
                signing_identity=args.application_signing_identity,
                notarization_apple_id=args.notarization_apple_id,
                notarization_password=args.notarization_password,
                notarization_team_id=args.notarization_team_id,
                notarization_keychain_profile=args.notarization_keychain_profile,
                entitlements=Path("./ci_tooling/entitlements/entitlements.plist"),
            ).sign_and_notarize()

        if build_ocpbp:
            application.GenerateApplication(
                reset_pyinstaller_cache=args.reset_pyinstaller_cache and not build_standard,
                git_branch=resolved_git_branch,
                git_commit_url=args.git_commit_url,
                git_commit_date=args.git_commit_date,
                analytics_key=args.analytics_key,
                analytics_endpoint=args.analytics_endpoint,
                include_ocpbp=True,
                output_dir=Path("./dist/ocpbp-variant"),
            ).generate()

            sign_notarize.SignAndNotarize(
                path=Path("dist/ocpbp-variant/OpenCore-Patcher.app"),
                signing_identity=args.application_signing_identity,
                notarization_apple_id=args.notarization_apple_id,
                notarization_password=args.notarization_password,
                notarization_team_id=args.notarization_team_id,
                notarization_keychain_profile=args.notarization_keychain_profile,
                entitlements=Path("./ci_tooling/entitlements/entitlements.plist"),
            ).sign_and_notarize()

    if (args.run_as_individual_steps is False) or (args.run_as_individual_steps and args.prepare_package):
        pkgs_to_sign: list[Path] = []

        if build_standard:
            package.GeneratePackage(
                app_path=Path("./dist/OpenCore-Patcher.app"),
                include_ocpbp=False,
                include_uninstaller=True,
            ).generate()
            pkgs_to_sign.extend([
                Path("dist/OpenCore-Patcher.pkg"),
                Path("dist/OpenCore-Patcher-Uninstaller.pkg"),
                Path("dist/AutoPkg-Assets.pkg"),
            ])

        if build_ocpbp:
            package.GeneratePackage(
                app_path=Path("./dist/ocpbp-variant/OpenCore-Patcher.app"),
                include_ocpbp=True,
                include_uninstaller=not build_standard,
            ).generate()
            pkgs_to_sign.extend([
                Path("dist/OpenCore-Patcher-OCPBP.pkg"),
                Path("dist/AutoPkg-Assets-OCPBP.pkg"),
            ])
            if not build_standard:
                pkgs_to_sign.append(Path("dist/OpenCore-Patcher-Uninstaller.pkg"))

        for pkg_path in pkgs_to_sign:
            sign_notarize.SignAndNotarize(
                path=pkg_path,
                signing_identity=args.installer_signing_identity,
                notarization_apple_id=args.notarization_apple_id,
                notarization_password=args.notarization_password,
                notarization_team_id=args.notarization_team_id,
                notarization_keychain_profile=args.notarization_keychain_profile,
            ).sign_and_notarize()


if __name__ == '__main__':
    _start = time.time()
    main()
    print(f"Build script completed in {str(round(time.time() - _start, 2))} seconds")
