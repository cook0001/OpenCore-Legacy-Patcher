"""
sign_notarize.py: Sign, notarize, and staple a macOS binary, app bundle, or installer package
"""

import subprocess
import tempfile
import time

from pathlib import Path

import mac_signing_buddy
import macos_pkg_builder.utilities.signing


class SignAndNotarize:

    _SUBMIT_MAX_ATTEMPTS = 3
    _SUBMIT_BACKOFF_SECONDS = 15
    _TRANSIENT_SUBMIT_MARKERS = (
        "abortedupload",
        "connecttimeout",
        "httpclienterror",
        "nsurlerrordomain",
        "timed out",
        "connection reset",
        "temporarily unavailable",
        "502 bad gateway",
        "503 service unavailable",
        "504 gateway timeout",
    )

    def __init__(
        self,
        path: Path,
        signing_identity: str,
        notarization_apple_id: str = None,
        notarization_password: str = None,
        notarization_team_id: str = None,
        entitlements: Path = None,
        notarization_keychain_profile: str = None,
    ) -> None:
        self._path = Path(path)
        self._signing_identity = signing_identity
        self._notarization_apple_id = notarization_apple_id
        self._notarization_password = notarization_password
        self._notarization_team_id = notarization_team_id
        self._notarization_keychain_profile = notarization_keychain_profile
        self._entitlements = entitlements


    def _notary_auth_args(self) -> list[str]:
        if self._notarization_keychain_profile:
            return ["--keychain-profile", self._notarization_keychain_profile]
        if all([self._notarization_apple_id, self._notarization_password, self._notarization_team_id]):
            return [
                "--apple-id", self._notarization_apple_id,
                "--password", self._notarization_password,
                "--team-id", self._notarization_team_id,
            ]
        return []


    @staticmethod
    def _extract_submission_id(stdout: str) -> str:
        for line in stdout.splitlines():
            stripped = line.strip()
            if stripped.startswith("id: "):
                return stripped[4:].strip()
        return ""


    @classmethod
    def _is_transient_submit_error(cls, submission_id: str, detail: str) -> bool:
        if submission_id:
            return False
        lowered = detail.lower()
        return any(marker in lowered for marker in cls._TRANSIENT_SUBMIT_MARKERS)


    def _notarize_and_staple(self, auth_args: list[str]) -> None:
        print(f"Notarizing {self._path.name}")
        is_pkg = self._path.name.endswith(".pkg")
        is_app = self._path.name.endswith(".app")

        with tempfile.TemporaryDirectory(prefix="oclp_notarize_") as tmpdir:
            if is_pkg:
                submit_target = self._path
            else:
                submit_target = Path(tmpdir) / f"{self._path.name}.zip"
                prep = subprocess.run(
                    ["/usr/bin/ditto", "-c", "-k", "--sequesterRsrc", "--keepParent", str(self._path), str(submit_target)],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                if prep.returncode != 0:
                    raise RuntimeError(f"Failed to archive {self._path} for notarization: {prep.stderr.strip()}")

            for attempt in range(1, self._SUBMIT_MAX_ATTEMPTS + 1):
                submit = subprocess.run(
                    ["/usr/bin/xcrun", "notarytool", "submit", str(submit_target), *auth_args, "--wait"],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                if submit.returncode == 0 and "status: Accepted" in submit.stdout:
                    break

                submission_id = self._extract_submission_id(submit.stdout)
                detail = submit.stderr.strip() or submit.stdout.strip()
                if attempt < self._SUBMIT_MAX_ATTEMPTS and self._is_transient_submit_error(submission_id, detail):
                    delay = self._SUBMIT_BACKOFF_SECONDS * attempt
                    print(
                        f"Transient notarization upload error for {self._path.name} "
                        f"(attempt {attempt}/{self._SUBMIT_MAX_ATTEMPTS}); retrying in {delay}s..."
                    )
                    time.sleep(delay)
                    continue

                if submission_id:
                    log_res = subprocess.run(
                        ["/usr/bin/xcrun", "notarytool", "log", submission_id, *auth_args],
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        text=True,
                    )
                    if log_res.returncode == 0 and log_res.stdout.strip():
                        detail = log_res.stdout.strip()
                raise RuntimeError(f"Notarization failed for {self._path.name}:\n{detail}")

        if is_pkg or is_app:
            print(f"Stapling {self._path.name}")
            staple = subprocess.run(
                ["/usr/bin/xcrun", "stapler", "staple", str(self._path)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            if staple.returncode != 0:
                raise RuntimeError(f"Failed to staple {self._path.name}: {staple.stderr.strip() or staple.stdout.strip()}")


    def sign_and_notarize(self) -> None:
        auth_args = self._notary_auth_args()
        if not self._signing_identity or not auth_args:
            print("Signing and Notarization details not provided, skipping")
            return

        print(f"Signing {self._path.name}")
        if self._path.name.endswith(".pkg"):
            macos_pkg_builder.utilities.signing.SignPackage(
                identity=self._signing_identity,
                pkg=self._path,
            ).sign()
        else:
            mac_signing_buddy.Sign(
                identity=self._signing_identity,
                file=self._path,
                **({"entitlements": self._entitlements} if self._entitlements else {}),
            ).sign()

        self._notarize_and_staple(auth_args)
