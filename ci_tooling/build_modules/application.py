import sys
import time
import plistlib
import subprocess

from pathlib import Path

from opencore_legacy_patcher import constants
from opencore_legacy_patcher.volume  import generate_copy_arguments
from opencore_legacy_patcher.support import macos_installer_handler, subprocess_wrapper


def _patch_min_macosx_load_command(binary_path: Path) -> None:
    """
    Patch LC_VERSION_MIN_MACOSX in Load Command from 10.13 (0xA0D) to 10.10 (0xA0A).
    """
    print(f"Patching LC_VERSION_MIN_MACOSX ({binary_path.name})")
    data = binary_path.read_bytes()
    data = data.replace(b"\x00\x0D\x0A\x00", b"\x00\x0A\x0A\x00", 1)
    binary_path.write_bytes(data)


class GenerateApplication:
    """
    Generate OpenCore-Patcher.app (standard or OCPBP-bundled variant)
    """

    def __init__(
        self,
        reset_pyinstaller_cache: bool = False,
        git_branch: str = None,
        git_commit_url: str = None,
        git_commit_date: str = None,
        analytics_key: str = None,
        analytics_endpoint: str = None,
        include_ocpbp: bool = False,
        output_dir: Path = Path("./dist"),
    ) -> None:
        self._pyinstaller = [sys.executable, "-m", "PyInstaller"]
        self._output_dir = Path(output_dir)
        self._application_output = self._output_dir / "OpenCore-Patcher.app"
        self._include_ocpbp = bool(include_ocpbp)

        self._reset_pyinstaller_cache = reset_pyinstaller_cache

        self._git_branch = git_branch
        self._git_commit_url = git_commit_url
        self._git_commit_date = git_commit_date

        self._analytics_key = analytics_key
        self._analytics_endpoint = analytics_endpoint


    def _generate_application(self) -> None:
        """
        Generate PyInstaller Application
        """
        self._output_dir.mkdir(parents=True, exist_ok=True)
        if self._application_output.exists():
            subprocess_wrapper.run_and_verify(["/bin/rm", "-rf", self._application_output], stdout=subprocess.PIPE, stderr=subprocess.PIPE)

        variant_label = "OCPBP" if self._include_ocpbp else "Standard"
        print(f"Generating OpenCore-Patcher.app ({variant_label} variant -> {self._application_output})")
        _args = self._pyinstaller + ["./OpenCore-Patcher-GUI.spec", "--noconfirm", "--distpath", str(self._output_dir)]
        if self._reset_pyinstaller_cache:
            _args.append("--clean")

        subprocess_wrapper.run_and_verify(_args, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


    def _embed_analytics_key(self) -> None:
        """
        Embed analytics key
        """
        _file = Path("./opencore_legacy_patcher/support/analytics_handler.py")

        if not all([self._analytics_key, self._analytics_endpoint]):
            print("Analytics key or endpoint not provided, skipping embedding")
            return

        print("Embedding analytics data")
        if not Path(_file).exists():
            raise FileNotFoundError("analytics_handler.py not found")

        lines = []
        with open(_file, "r") as f:
            lines = f.readlines()

        for i, line in enumerate(lines):
            if line.startswith("SITE_KEY:         str = "):
                lines[i] = f"SITE_KEY:         str = \"{self._analytics_key}\"\n"
            elif line.startswith("ANALYTICS_SERVER: str = "):
                lines[i] = f"ANALYTICS_SERVER: str = \"{self._analytics_endpoint}\"\n"

        with open(_file, "w") as f:
            f.writelines(lines)


    def _remove_analytics_key(self) -> None:
        """
        Remove analytics key
        """
        _file = Path("./opencore_legacy_patcher/support/analytics_handler.py")

        if not all([self._analytics_key, self._analytics_endpoint]):
            return

        print("Removing analytics data")
        if not _file.exists():
            raise FileNotFoundError("analytics_handler.py not found")

        lines = []
        with open(_file, "r") as f:
            lines = f.readlines()

        for i, line in enumerate(lines):
            if line.startswith("SITE_KEY:         str = "):
                lines[i] = "SITE_KEY:         str = \"\"\n"
            elif line.startswith("ANALYTICS_SERVER: str = "):
                lines[i] = "ANALYTICS_SERVER: str = \"\"\n"

        with open(_file, "w") as f:
            f.writelines(lines)


    def _patch_load_command(self):
        """
        Patch LC_VERSION_MIN_MACOSX in Load Command to report 10.10
        """
        _file = self._application_output / "Contents" / "MacOS" / "OpenCore-Patcher"
        _patch_min_macosx_load_command(_file)


    def _patch_sdk_version(self) -> None:
        """
        Patch LC_BUILD_VERSION in Load Command to report the macOS 26 SDK
        """
        _file = self._application_output / "Contents" / "MacOS" / "OpenCore-Patcher"

        _find    = b'\x00\x01\x0C\x00'
        _replace = b'\x00\x00\x1A\x00'

        print("Patching LC_BUILD_VERSION")
        with open(_file, "rb") as f:
            data = f.read()
            data = data.replace(_find, _replace)

        with open(_file, "wb") as f:
            f.write(data)


    def _embed_git_data(self) -> None:
        """
        Embed git and build variant metadata into Info.plist
        """
        _file = self._application_output / "Contents" / "Info.plist"

        _git_branch = self._git_branch or "Built from source"
        _git_commit = self._git_commit_url or ""
        _git_commit_date = self._git_commit_date or time.strftime("%Y-%m-%d %H:%M:%S %z", time.localtime())

        print("Embedding git and variant metadata")
        with _file.open("rb") as handle:
            _plist = plistlib.load(handle)

        _plist["Github"] = {
            "Branch": _git_branch,
            "Commit URL": _git_commit,
            "Commit Date": _git_commit_date
        }
        _plist["OCPBPEnabled"] = self._include_ocpbp
        if self._include_ocpbp:
            _plist["OCPBPVersion"] = constants.Constants().ocpbp_version
        else:
            _plist.pop("OCPBPVersion", None)

        with _file.open("wb") as handle:
            plistlib.dump(_plist, handle, sort_keys=True)


    def _embed_resources(self) -> None:
        """
        Embed resources (and headless ocpbp binary only on OCPBP variant builds)
        """
        print("Embedding resources")
        for file in Path("payloads/Icon/AppIcons").glob("*.icns"):
            subprocess_wrapper.run_and_verify(
                generate_copy_arguments(str(file), self._application_output / "Contents" / "Resources/"),
                stdout=subprocess.PIPE, stderr=subprocess.PIPE
            )

        subprocess_wrapper.run_and_verify(
            generate_copy_arguments("payloads/Icon/AppIcons/Assets.car", self._application_output / "Contents/Resources/"),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE
        )

        dst_ocpbp = self._application_output / "Contents" / "MacOS" / "ocpbp"
        if self._include_ocpbp:
            ocpbp_binary = Path("./dist/ocpbp")
            if not ocpbp_binary.is_file():
                raise FileNotFoundError("Headless dist/ocpbp binary missing; build with --prepare-ocpbp before building OCPBP app variant")
            print(f"Embedding headless ocpbp binary into {dst_ocpbp}")
            subprocess_wrapper.run_and_verify(
                generate_copy_arguments(str(ocpbp_binary), str(dst_ocpbp)),
                stdout=subprocess.PIPE, stderr=subprocess.PIPE
            )
            if dst_ocpbp.exists():
                dst_ocpbp.chmod(0o755)
        elif dst_ocpbp.exists():
            dst_ocpbp.unlink()


    def _refresh_adhoc_signature(self) -> None:
        """
        Re-seal the outer app bundle ad-hoc after post-PyInstaller Info.plist
        and resource mutations so unsigned builds pass codesign --verify cleanly.
        Developer ID signing in SignAndNotarize replaces this seal when enabled.
        """
        print("Refreshing ad-hoc bundle signature")
        subprocess_wrapper.run_and_verify(
            [
                "/usr/bin/codesign",
                "--force",
                "--sign", "-",
                "--identifier", "com.dortania.opencore-legacy-patcher",
                str(self._application_output),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )


    def generate(self) -> None:
        """
        Generate OpenCore-Patcher.app
        """
        self._embed_analytics_key()
        self._generate_application()
        self._remove_analytics_key()

        self._patch_load_command()
        self._patch_sdk_version() if not self._git_branch or not self._git_branch.startswith('refs/tags') else None
        self._embed_git_data()
        self._embed_resources()
        self._refresh_adhoc_signature()


class GenerateHeadlessApplication:
    """
    Generate standalone payload-free headless ocpbp Recovery CLI/TUI binary
    """

    def __init__(self, reset_pyinstaller_cache: bool = False) -> None:
        self._pyinstaller = [sys.executable, "-m", "PyInstaller"]
        self._binary_output = Path("./dist/ocpbp")
        self._reset_pyinstaller_cache = reset_pyinstaller_cache

    def _generate_binary(self) -> None:
        if self._binary_output.exists():
            subprocess_wrapper.run_and_verify(
                ["/bin/rm", "-rf", self._binary_output],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE
            )

        print("Generating headless ocpbp binary")
        args = self._pyinstaller + ["./OpenCore-Post-Boot-Patcher.spec", "--noconfirm"]
        if self._reset_pyinstaller_cache:
            args.append("--clean")

        subprocess_wrapper.run_and_verify(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if self._binary_output.exists():
            self._binary_output.chmod(0o755)

    def _patch_load_command(self) -> None:
        if not self._binary_output.is_file():
            return
        _patch_min_macosx_load_command(self._binary_output)

    def stage_standalone_bundle(self, bundle_dir: Path = Path("./dist/ocpbp-standalone")) -> Path:
        """
        Stage self-contained standalone OCPBP directory (ocpbp + ocpbp.command + payloads/).
        """
        if not self._binary_output.is_file():
            raise FileNotFoundError(f"Headless ocpbp binary not found at {self._binary_output}")

        target = Path(bundle_dir)
        if target.exists():
            subprocess_wrapper.run_and_verify(["/bin/rm", "-rf", str(target)], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        target.mkdir(parents=True, exist_ok=True)

        dst_bin = target / "ocpbp"
        subprocess_wrapper.run_and_verify(
            generate_copy_arguments(str(self._binary_output), str(dst_bin)),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE
        )
        dst_bin.chmod(0o755)

        macos_installer_handler.InstallerCreation._write_ocpbp_launcher(target)

        payloads_src = Path("./payloads")
        if payloads_src.is_dir():
            subprocess_wrapper.run_and_verify(
                generate_copy_arguments(str(payloads_src), str(target / "payloads")),
                stdout=subprocess.PIPE, stderr=subprocess.PIPE
            )

        return target

    def _refresh_adhoc_signature(self) -> None:
        if not self._binary_output.is_file():
            return
        print("Refreshing ad-hoc signature (ocpbp)")
        subprocess_wrapper.run_and_verify(
            ["/usr/bin/codesign", "--force", "--sign", "-", str(self._binary_output)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

    def generate(self) -> None:
        self._generate_binary()
        self._patch_load_command()
        self._refresh_adhoc_signature()
