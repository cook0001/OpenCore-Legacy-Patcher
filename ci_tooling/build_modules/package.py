"""
package.py: Generate packages (Installer, Uninstaller, AutoPkg-Assets) for standard and OCPBP variants
"""

import tempfile
import macos_pkg_builder

from pathlib import Path

from opencore_legacy_patcher import constants

from .package_scripts import GenerateScripts


class GeneratePackage:
    """
    Generate OpenCore-Patcher installer, uninstaller, and AutoPkg-Assets packages
    """

    def __init__(
        self,
        app_path: Path = Path("./dist/OpenCore-Patcher.app"),
        include_ocpbp: bool = False,
        include_uninstaller: bool = True,
    ) -> None:
        self._include_ocpbp = bool(include_ocpbp)
        self._include_uninstaller = bool(include_uninstaller)
        self._app_path = str(app_path)
        self._files = {
            self._app_path: "/Library/Application Support/Dortania/OpenCore-Patcher.app",
            "./ci_tooling/privileged_helper_tool/com.dortania.opencore-legacy-patcher.privileged-helper": "/Library/PrivilegedHelperTools/com.dortania.opencore-legacy-patcher.privileged-helper",
        }
        self._autopkg_files = {
            "./payloads/Launch Services/com.dortania.opencore-legacy-patcher.auto-patch.plist": "/Library/LaunchAgents/com.dortania.opencore-legacy-patcher.auto-patch.plist",
        }
        self._autopkg_files.update(self._files)


    def _generate_installer_welcome(self) -> str:
        c = constants.Constants()
        _welcome = ""

        _welcome += "# Overview\n"
        if self._include_ocpbp:
            _welcome += (
                f"This package will install the OpenCore Legacy Patcher application (v{c.patcher_version}) "
                f"with OpenCore Post-Boot Patcher (OCPBP v{c.ocpbp_version}) offline Recovery support on your system."
            )
        else:
            _welcome += f"This package will install the OpenCore Legacy Patcher application (v{c.patcher_version}) on your system."

        _welcome += "\n\nAdditionally, a shortcut for OpenCore Legacy Patcher will be added in the '/Applications' folder."
        _welcome += "\n\nThis package will not 'Build and Install OpenCore' or install any 'Root Patches' on your machine. If required, you can run OpenCore Legacy Patcher to install any patches you may need."
        if self._include_ocpbp:
            _welcome += f"\n\nFor offline Recovery workflow instructions, see the [OCPBP guide]({c.ocpbp_docs_link})."
        _welcome += f"\n\nFor more information on OpenCore Legacy Patcher usage, see our [documentation]({c.guide_link}) and [GitHub repository]({c.repo_link})."
        _welcome += "\n\n"

        _welcome += "## Files Installed"
        _welcome += "\n\nInstallation of this package will add the following files to your system:"
        for _, value in self._files.items():
            _welcome += f"\n\n- `{value}`"

        return _welcome


    def _generate_uninstaller_welcome(self) -> str:
        c = constants.Constants()
        _welcome = ""

        _welcome += "# Application Uninstaller\n"
        _welcome += "This package will uninstall the OpenCore Legacy Patcher application and its Privileged Helper Tool from your system."
        _welcome += "\n\n"
        _welcome += "This will not remove any root patches or OpenCore configurations that you may have installed using OpenCore Legacy Patcher."
        _welcome += "\n\n"
        _welcome += f"For more information on OpenCore Legacy Patcher usage, see our [documentation]({c.guide_link}) and [GitHub repository]({c.repo_link})."

        return _welcome


    def _generate_autopkg_welcome(self) -> str:
        c = constants.Constants()
        _welcome = ""

        _welcome += "# DO NOT RUN AUTOPKG-ASSETS MANUALLY!\n\n"
        _welcome += "## THIS CAN BREAK YOUR SYSTEM'S INSTALL!\n\n"
        _welcome += "This package should only ever be invoked by the Patcher itself, never downloaded or run by the user. Download the installer package from the GitHub Repository.\n\n"
        _welcome += f"[OpenCore Legacy Patcher GitHub Release]({c.repo_link})"

        return _welcome


    def generate(self) -> None:
        c = constants.Constants()

        if self._include_uninstaller:
            print("Generating OpenCore-Patcher-Uninstaller.pkg")
            _tmp_uninstall = tempfile.NamedTemporaryFile(delete=False)
            with open(_tmp_uninstall.name, "w") as f:
                f.write(GenerateScripts().uninstall())

            assert macos_pkg_builder.Packages(
                pkg_output="./dist/OpenCore-Patcher-Uninstaller.pkg",
                pkg_bundle_id="com.dortania.opencore-legacy-patcher-uninstaller",
                pkg_version=c.patcher_version,
                pkg_background="./ci_tooling/pkg_assets/PkgBackground-Uninstaller.png",
                pkg_preinstall_script=_tmp_uninstall.name,
                pkg_as_distribution=True,
                pkg_title="OpenCore Legacy Patcher Uninstaller",
                pkg_welcome=self._generate_uninstaller_welcome(),
            ).build() is True

        installer_pkg_name = "OpenCore-Patcher-OCPBP.pkg" if self._include_ocpbp else "OpenCore-Patcher.pkg"
        installer_title = "OpenCore Legacy Patcher (OCPBP)" if self._include_ocpbp else "OpenCore Legacy Patcher"
        print(f"Generating {installer_pkg_name}")

        _tmp_pkg_preinstall = tempfile.NamedTemporaryFile(delete=False)
        _tmp_pkg_postinstall = tempfile.NamedTemporaryFile(delete=False)
        with open(_tmp_pkg_preinstall.name, "w") as f:
            f.write(GenerateScripts().preinstall_pkg())
        with open(_tmp_pkg_postinstall.name, "w") as f:
            f.write(GenerateScripts().postinstall_pkg())

        assert macos_pkg_builder.Packages(
            pkg_output=f"./dist/{installer_pkg_name}",
            pkg_bundle_id="com.dortania.opencore-legacy-patcher",
            pkg_version=c.patcher_version,
            pkg_allow_relocation=False,
            pkg_as_distribution=True,
            pkg_background="./ci_tooling/pkg_assets/PkgBackground-Installer.png",
            pkg_preinstall_script=_tmp_pkg_preinstall.name,
            pkg_postinstall_script=_tmp_pkg_postinstall.name,
            pkg_file_structure=self._files,
            pkg_title=installer_title,
            pkg_welcome=self._generate_installer_welcome(),
        ).build() is True

        autopkg_name = "AutoPkg-Assets-OCPBP.pkg" if self._include_ocpbp else "AutoPkg-Assets.pkg"
        autopkg_title = "AutoPkg Assets (OCPBP)" if self._include_ocpbp else "AutoPkg Assets"
        print(f"Generating {autopkg_name}")

        _tmp_auto_pkg_preinstall = tempfile.NamedTemporaryFile(delete=False)
        _tmp_auto_pkg_postinstall = tempfile.NamedTemporaryFile(delete=False)
        with open(_tmp_auto_pkg_preinstall.name, "w") as f:
            f.write(GenerateScripts().preinstall_autopkg())
        with open(_tmp_auto_pkg_postinstall.name, "w") as f:
            f.write(GenerateScripts().postinstall_autopkg())

        assert macos_pkg_builder.Packages(
            pkg_output=f"./dist/{autopkg_name}",
            pkg_bundle_id="com.dortania.pkg.AutoPkg-Assets",
            pkg_version=c.patcher_version,
            pkg_allow_relocation=False,
            pkg_as_distribution=True,
            pkg_background="./ci_tooling/pkg_assets/PkgBackground-AutoPkg.png",
            pkg_preinstall_script=_tmp_auto_pkg_preinstall.name,
            pkg_postinstall_script=_tmp_auto_pkg_postinstall.name,
            pkg_file_structure=self._autopkg_files,
            pkg_title=autopkg_title,
            pkg_welcome=self._generate_autopkg_welcome(),
        ).build() is True
