"""
start.py: Start automatic patching of host
"""

import ctypes
import logging
import os
import plistlib
import signal
import subprocess
import sys
import time
import webbrowser

import packaging.version

from ... import constants

from ...datasets import css_data, os_data, smbios_data
from ...detections import amfi_detect

from ...support import (
    utilities,
    updates,
    global_settings,
)
from ..patchsets import (
    HardwarePatchsetDetection,
    HardwarePatchsetValidation
)


class StartAutomaticPatching:
    """
    Start automatic patching of host
    """

    SETUP_ASSISTANT_PROCESS_NAME = "Setup Assistant"
    SETUP_ASSISTANT_BOOKEND_POLL_INTERVAL = 1.0
    SETUP_ASSISTANT_BOOKEND_MAX_WAIT = 15.0
    SETUP_ASSISTANT_LOG_WINDOW = "15m"
    SETUP_ASSISTANT_EXIT_MARKERS = (
        "Buddy is ready to exit",
        "Setup Assistant is transitioning to the desktop now",
        "Wrote minibuddy launch setting: false",
        "Cleared minibuddy launch setting",
    )

    def __init__(self, global_constants: constants.Constants):
        self.constants: constants.Constants = global_constants


    @staticmethod
    def _has_metal_device() -> bool:
        """
        Return True when Metal reports a default GPU device (or on non-macOS /
        indeterminate probes so recovery fails safe).
        """
        if sys.platform != "darwin":
            return True
        try:
            metal = ctypes.CDLL("/System/Library/Frameworks/Metal.framework/Metal")
            create_default = metal.MTLCreateSystemDefaultDevice
            create_default.argtypes = []
            create_default.restype = ctypes.c_void_p
            device = create_default()
            if device:
                try:
                    objc = ctypes.CDLL("/usr/lib/libobjc.A.dylib")
                    objc_release = objc.objc_release
                    objc_release.argtypes = [ctypes.c_void_p]
                    objc_release.restype = None
                    objc_release(device)
                except Exception:
                    pass
                return True
            return False
        except Exception as exc:
            logging.warning(f"- Unable to probe Metal device availability: {exc}")
            return True


    @classmethod
    def _find_setup_assistant_pids(cls) -> list[int]:
        try:
            result = subprocess.run(
                ["/usr/bin/pgrep", "-u", str(os.geteuid()), "-x", cls.SETUP_ASSISTANT_PROCESS_NAME],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=5,
            )
        except Exception as exc:
            logging.warning(f"- Unable to check running Setup Assistant processes: {exc}")
            return []

        if result.returncode != 0:
            return []

        pids: list[int] = []
        for line in result.stdout.splitlines():
            line = line.strip()
            if line.isdigit():
                pids.append(int(line))
        return pids


    @classmethod
    def _is_setup_assistant_stuck_on_bookend(cls, pid: int) -> bool:
        predicate = (
            f'processID == {pid} AND ('
            f'subsystem == "com.apple.macbuddy" '
            f'OR eventMessage CONTAINS "Buddy is ready to exit" '
            f'OR eventMessage CONTAINS "Setup Assistant is transitioning to the desktop now" '
            f'OR eventMessage CONTAINS "minibuddy launch setting"'
            f')'
        )
        try:
            result = subprocess.run(
                [
                    "/usr/bin/log",
                    "show",
                    "--last",
                    cls.SETUP_ASSISTANT_LOG_WINDOW,
                    "--style",
                    "compact",
                    "--predicate",
                    predicate,
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=10,
            )
        except Exception as exc:
            logging.warning(f"- Unable to inspect Setup Assistant unified logs (PID {pid}): {exc}")
            return False

        if result.returncode != 0 or not result.stdout:
            return False

        output = result.stdout
        has_texture_failure = "Fail to create texture" in output
        has_exit_phase = any(marker in output for marker in cls.SETUP_ASSISTANT_EXIT_MARKERS)
        return has_texture_failure and has_exit_phase


    def _recover_stuck_tahoe_setup_assistant(self) -> bool:
        """
        On macOS Tahoe without a Metal device, Setup Assistant's exit Welcome
        bookend fails to create its Metal background texture and deadlocks
        fullscreen over the desktop and OCLP prompts while ignoring SIGTERM.
        If Setup Assistant is confirmed stuck in that exit bookend after
        finishing all setup stages, terminate it with SIGKILL.
        """
        if (self.constants.detected_os or 0) < os_data.os_data.tahoe:
            return False
        if self._has_metal_device():
            return False

        pids = self._find_setup_assistant_pids()
        if not pids:
            return False

        logging.info(
            f"- Detected Tahoe without Metal while Setup Assistant is running (PIDs: {pids}); "
            "checking for exit bookend deadlock"
        )
        deadline = time.monotonic() + self.SETUP_ASSISTANT_BOOKEND_MAX_WAIT
        while pids:
            for pid in pids:
                if not self._is_setup_assistant_stuck_on_bookend(pid):
                    continue
                logging.warning(
                    f"- Setup Assistant (PID {pid}) is stuck on the Tahoe Metal exit bookend; "
                    "sending SIGKILL to reveal desktop and patcher prompts"
                )
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    return True
                except OSError as exc:
                    logging.warning(f"- Failed to terminate stuck Setup Assistant (PID {pid}): {exc}")
                    continue

                exit_deadline = time.monotonic() + 1.0
                while time.monotonic() < exit_deadline:
                    if pid not in self._find_setup_assistant_pids():
                        break
                    time.sleep(0.1)
                return True

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(self.SETUP_ASSISTANT_BOOKEND_POLL_INTERVAL, remaining))
            pids = self._find_setup_assistant_pids()

        logging.info("- Setup Assistant exited normally or is not stuck on the exit bookend")
        return False


    def start_auto_patch(self):
        """
        Initiates automatic patching

        Auto Patching's main purpose is to try and tell the user they're missing root patches
        New users may not realize OS updates remove our patches, so we try and run when nessasary

        Conditions for running:
            - Verify running GUI
            - Verify the Snapshot Seal is intact (if not, assume user is running patches)
            - Verify this model needs patching (if not, assume user upgraded hardware and OCLP was not removed)
            - Verify there are no updates for OCLP (ensure we have the latest patch sets)

        If all these tests pass, start Root Patcher

        """

        from ...wx_gui import gui_entry

        logging.info("- Starting Automatic Patching")
        self._recover_stuck_tahoe_setup_assistant()

        update_check_failed = False
        skipped_newer_version = None
        if updates.CheckBinaryUpdates.should_auto_check(self.constants):
            checker = updates.CheckBinaryUpdates(self.constants)
            update_info = checker.check_binary_updates()
            if checker.last_error:
                update_check_failed = True

            if update_info:
                version = update_info["Version"]
                logging.info(f"- Found new version: {version}")
                if updates.CheckBinaryUpdates.is_version_skipped(version):
                    logging.info(f"- Skipping update notification for {version} (user skipped)")
                    skipped_newer_version = str(version)
                else:
                    action = self._prompt_update_dialog(update_info)
                    if action == "github":
                        webbrowser.open(update_info["Github Link"])
                        return
                    if action == "update":
                        gui_entry.EntryPoint(self.constants).start(
                            entry=gui_entry.SupportedEntryPoints.UPDATE_APP,
                            update_info=update_info,
                        )
                        return
                    if action == "skip":
                        updates.CheckBinaryUpdates.skip_version(version)
                        skipped_newer_version = str(version)
                    elif action == "ignore":
                        skipped_newer_version = str(version)

        if utilities.check_seal() is True:
            logging.info("- Detected Snapshot seal intact, detecting patches")
            patches = HardwarePatchsetDetection(self.constants).device_properties
            if not any(not patch.startswith("Settings") and not patch.startswith("Validation") and patches[patch] is True for patch in patches):
                patches = {}
            if patches:
                logging.info("- Detected applicable patches, determining whether possible to patch")
                if patches[HardwarePatchsetValidation.PATCHING_NOT_POSSIBLE] is True:
                    logging.info("- Cannot run patching")
                    if self._needs_coretrust_anchor_opencore():
                        logging.info("- Booted OpenCore lacks CoreTrustAnchor.kext; prompting to update OpenCore first")
                        self._prompt_opencore_update(coretrust_migration=True)
                    return

                logging.info("- Determined patching is possible, checking for OCLP updates")
                patch_string = ""
                for patch in patches:
                    if patches[patch] is True and not patch.startswith("Settings") and not patch.startswith("Validation"):
                        patch_string += f"- {patch}\n"

                current_ver = updates.format_current_version(self.constants)
                if update_check_failed:
                    warning_str = f"""\n\nWARNING: We're unable to verify whether there are any new releases of OpenCore Legacy Patcher on Github. Be aware that you may be using an outdated version for this OS. If you're unsure, verify on Github that OpenCore Legacy Patcher {current_ver} is the latest official release"""
                elif skipped_newer_version:
                    warning_str = f"\n\nNOTE: OpenCore Legacy Patcher {skipped_newer_version} is available on GitHub (currently running {current_ver})."
                else:
                    logging.info("- No new binaries found on Github, proceeding with patching")
                    warning_str = ""

                args = [
                    "/usr/bin/osascript",
                    "-e",
                    f"""display dialog "OpenCore Legacy Patcher has detected you're running without Root Patches, and would like to install them.\n\nmacOS wipes all root patches during OS installs and updates, so they need to be reinstalled.\n\nFollowing Patches have been detected for your system: \n{patch_string}\nWould you like to apply these patches?{warning_str}" """
                    f'with icon POSIX file "{self.constants.app_icon_path}"',
                ]
                output = subprocess.run(
                    args,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT
                )
                if output.returncode == 0:
                    gui_entry.EntryPoint(self.constants).start(entry=gui_entry.SupportedEntryPoints.SYS_PATCH, start_patching=True)
                return

            else:
                logging.info("- No patches detected")
        else:
            logging.info("- Detected Snapshot seal not intact, skipping")

        if self._determine_if_versions_match():
            self._determine_if_boot_matches()

    def _prompt_update_dialog(self, update_info: dict) -> str:
        import wx
        import wx.html2
        from ...wx_gui import gui_strings, gui_support

        version = update_info["Version"]
        changelog = update_info.get("Changelog") or gui_strings.MAIN_MENU["changelog_unavailable"]
        current_version = updates.format_current_version(self.constants)
        html_code = updates.render_changelog_html(changelog, css_data.updater_css)

        app = wx.App()
        app.SetAppName(self.constants.patcher_name)
        try:
            from Cocoa import NSApp, NSApplication
            NSApplication.sharedApplication()
            NSApp().activateIgnoringOtherApps_(True)
        except Exception:
            pass

        mainframe = wx.Frame(None, -1, gui_strings.APP_NAME)
        frame = wx.Dialog(
            None,
            -1,
            title=gui_strings.APP_NAME,
            size=(660, 520),
            style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER | wx.STAY_ON_TOP,
        )
        try:
            frame.SetMinSize((620, 460))

            ID_SKIP = wx.NewId()
            ID_GITHUB = wx.NewId()
            ID_UPDATE = wx.NewId()

            panel = wx.Panel(frame)
            raw_title = gui_strings.MAIN_MENU["update_available_title"]
            raw_desc = gui_strings.MAIN_MENU["update_available_desc"].format(
                new_version=version,
                current_version=current_version,
            )

            title_text = wx.StaticText(panel, label=raw_title, style=wx.ALIGN_CENTER_HORIZONTAL)
            description = wx.StaticText(panel, label=raw_desc, style=wx.ALIGN_CENTER_HORIZONTAL)
            title_text.SetFont(gui_support.font_factory(19, wx.FONTWEIGHT_BOLD))
            description.SetFont(gui_support.font_factory(13, wx.FONTWEIGHT_NORMAL))

            web_view = wx.html2.WebView.New(panel, style=wx.BORDER_SUNKEN)
            web_view.SetPage(html_code, "")
            web_view.Bind(wx.html2.EVT_WEBVIEW_NAVIGATING, self._onWebviewNav)
            web_view.Bind(wx.html2.EVT_WEBVIEW_NEWWINDOW, self._onWebviewNav)
            web_view.EnableContextMenu(False)

            skip_button = wx.Button(panel, ID_SKIP, label=gui_strings.MAIN_MENU["skip_version"])
            skip_button.Bind(wx.EVT_BUTTON, lambda event: frame.EndModal(ID_SKIP))
            close_button = wx.Button(panel, wx.ID_CANCEL, label="Ignore")
            close_button.Bind(wx.EVT_BUTTON, lambda event: frame.EndModal(wx.ID_CANCEL))
            view_button = wx.Button(panel, ID_GITHUB, label=gui_strings.MAIN_MENU["view_github"])
            view_button.Bind(wx.EVT_BUTTON, lambda event: frame.EndModal(ID_GITHUB))
            install_button = wx.Button(panel, ID_UPDATE, label=gui_strings.MAIN_MENU["download_install"])
            install_button.Bind(wx.EVT_BUTTON, lambda event: frame.EndModal(ID_UPDATE))
            install_button.SetDefault()

            buttonsizer = wx.BoxSizer(wx.HORIZONTAL)
            buttonsizer.Add(skip_button, 0, wx.ALIGN_CENTRE | wx.RIGHT, 5)
            buttonsizer.Add(close_button, 0, wx.ALIGN_CENTRE | wx.LEFT | wx.RIGHT, 5)
            buttonsizer.Add(view_button, 0, wx.ALIGN_CENTRE | wx.LEFT | wx.RIGHT, 5)
            buttonsizer.Add(install_button, 0, wx.ALIGN_CENTRE | wx.LEFT, 5)

            sizer = wx.BoxSizer(wx.VERTICAL)
            sizer.Add(title_text, 0, wx.EXPAND | wx.TOP | wx.LEFT | wx.RIGHT, 20)
            sizer.AddSpacer(8)
            sizer.Add(description, 0, wx.EXPAND | wx.LEFT | wx.RIGHT, 20)
            sizer.AddSpacer(14)
            sizer.Add(web_view, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, 12)
            sizer.Add(buttonsizer, 0, wx.ALIGN_RIGHT | wx.ALL, 16)
            panel.SetSizer(sizer)

            last_wrap_width = [-1]

            def _rewrap(width: int) -> None:
                avail = max(320, width - 40)
                if avail == last_wrap_width[0]:
                    return
                last_wrap_width[0] = avail
                title_text.SetLabel(raw_title)
                title_text.Wrap(avail)
                description.SetLabel(raw_desc)
                description.Wrap(avail)
                panel.Layout()

            def _on_resize(event):
                event.Skip()
                client_w = panel.GetClientSize().GetWidth()
                if client_w > 0:
                    _rewrap(client_w)

            panel.Bind(wx.EVT_SIZE, _on_resize)
            _rewrap(frame.GetClientSize().GetWidth() or 660)
            frame.Bind(wx.EVT_CLOSE, lambda event: frame.EndModal(wx.ID_CANCEL))
            frame.Centre()

            result = frame.ShowModal()
            if result == ID_GITHUB:
                return "github"
            if result == ID_UPDATE:
                return "update"
            if result == ID_SKIP:
                return "skip"
            return "ignore"
        finally:
            frame.Destroy()
            mainframe.Destroy()
            app.ExitMainLoop()
            app.Destroy()


    def _onWebviewNav(self, event):
        url = event.GetURL() or ""
        if url.startswith(("https://", "http://")):
            event.Veto()
            webbrowser.open(url)


    def _needs_coretrust_anchor_opencore(self) -> bool:
        """
        Return True when PatchCraft PatcherSupportPkg requires installing and booting
        an updated OpenCore carrying CoreTrustAnchor.kext + PatchCraftAnchor.kext
        before root patching (no amfi=0x80 and CoreTrustAnchor not hooked for PatchCraft).
        """
        if not getattr(self.constants, "uses_patchcraft_support_pkg", False):
            return False
        if self.constants.detected_os < os_data.os_data.big_sur:
            return False
        computer = getattr(self.constants, "computer", None)
        model = getattr(computer, "real_model", None)
        if not model or model not in smbios_data.smbios_dictionary:
            return False
        if smbios_data.smbios_dictionary[model]["Max OS Supported"] >= os_data.os_data.tahoe:
            return False
        if amfi_detect.AmfiConfigurationDetection().check_config(
            amfi_detect.AmfiConfigDetectLevel.ALLOW_ALL,
        ):
            return False
        ct_version = utilities.check_kext_loaded("org.legacymackexts.CoreTrustAnchor")
        if ct_version:
            try:
                if (
                    packaging.version.parse(ct_version) >= packaging.version.parse(self.constants.coretrust_anchor_compatibility_version)
                    and utilities.check_coretrust_anchor_loaded(self.constants.patchcraft_anchor_id)
                ):
                    return False
            except Exception:
                pass
        return True


    def _prompt_opencore_update(self, coretrust_migration: bool = False) -> None:
        if coretrust_migration:
            prompt_text = (
                "OpenCore Legacy Patcher requires updating and rebooting OpenCore before applying or updating root patches "
                "so CoreTrustAnchor.kext and PatchCraftAnchor.kext are loaded for PatchCraft-signed root patches.\n\n"
                "Install OpenCore to disk, reboot, and then run Post-Install Root Patch.\n\n"
                "Would you like to update the OpenCore bootloader now?"
            )
        else:
            prompt_text = (
                f"OpenCore Legacy Patcher has detected that you are booting "
                f"{'a different' if self.constants.special_build else 'an outdated'} OpenCore build\n"
                f"- Booted: {self.constants.computer.oclp_version}\n"
                f"- Installed: {self.constants.patcher_version}\n\n"
                f"Would you like to update the OpenCore bootloader?"
            )
        args = [
            "/usr/bin/osascript",
            "-e",
            f'display dialog "{prompt_text}" with icon POSIX file "{self.constants.app_icon_path}"',
        ]
        output = subprocess.run(
            args,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT
        )
        if output.returncode == 0:
            logging.info("- Launching GUI's Build/Install menu")
            self.constants.start_build_install = True
            from ...wx_gui import gui_entry
            gui_entry.EntryPoint(self.constants).start(entry=gui_entry.SupportedEntryPoints.BUILD_OC)


    def _determine_if_versions_match(self):
        """
        Determine if the booted version of OCLP matches the installed version

        ie. Installed app is 0.2.0, but EFI version is 0.1.0

        Returns:
            bool: True if versions match, False if not
        """

        logging.info("- Checking booted vs installed OCLP Build")
        if self._needs_coretrust_anchor_opencore():
            logging.info("- Booted OpenCore lacks CoreTrustAnchor.kext for PatchCraft PatcherSupportPkg; prompting OpenCore update first")
            self._prompt_opencore_update(coretrust_migration=True)
            return False

        if self.constants.computer.oclp_version is None:
            logging.info("- Booted version not found")
            return True

        if self.constants.computer.oclp_version == self.constants.patcher_version:
            logging.info("- Versions match")
            return True

        if self.constants.special_build is True:
            # Version doesn't match and we're on a special build
            # Special builds don't have good ways to compare versions
            logging.info("- Special build detected, assuming installed is older")
            return False

        # Check if installed version is newer than booted version
        if updates.CheckBinaryUpdates(self.constants).check_if_newer(self.constants.computer.oclp_version):
            logging.info("- Installed version is newer than booted version")
            return True

        self._prompt_opencore_update(coretrust_migration=False)

        return False


    def _determine_if_boot_matches(self):
        """
        Determine if the boot drive matches the macOS drive
        ie. Booted from USB, but macOS is on internal disk

        Goal of this function is to determine whether the user
        is using a USB drive to Boot OpenCore but macOS does not
        reside on the same drive as the USB.

        If we determine them to be mismatched, notify the user
        and ask if they want to install to install to disk.
        """

        logging.info("- Determining if macOS drive matches boot drive")

        should_notify = global_settings.GlobalEnviromentSettings().read_property("AutoPatch_Notify_Mismatched_Disks")
        if should_notify is False:
            logging.info("- Skipping due to user preference")
            return
        if self.constants.host_is_hackintosh is True:
            logging.info("- Skipping due to hackintosh")
            return
        if not self.constants.booted_oc_disk:
            logging.info("- Failed to find disk OpenCore launched from")
            return

        root_disk = self.constants.booted_oc_disk.strip("disk")
        root_disk = "disk" + root_disk.split("s")[0]

        logging.info(f"  - Boot Drive: {self.constants.booted_oc_disk} ({root_disk})")
        macOS_disk = utilities.get_disk_path()
        logging.info(f"  - macOS Drive: {macOS_disk}")
        physical_stores = utilities.find_apfs_physical_volume(macOS_disk)
        logging.info(f"  - APFS Physical Stores: {physical_stores}")

        disk_match = False
        for disk in physical_stores:
            if root_disk in disk:
                logging.info(f"- Boot drive matches macOS drive ({disk})")
                disk_match = True
                break

        if disk_match is True:
            return

        # Check if OpenCore is on a USB drive
        logging.info("- Boot Drive does not match macOS drive, checking if OpenCore is on a USB drive")

        disk_info = plistlib.loads(subprocess.run(["/usr/sbin/diskutil", "info", "-plist", root_disk], stdout=subprocess.PIPE).stdout)
        try:
            if disk_info["Ejectable"] is False:
                logging.info("- Boot Disk is not removable, skipping prompt")
                return

            logging.info("- Boot Disk is ejectable, prompting user to install to internal")

            args = [
                "/usr/bin/osascript",
                "-e",
                f"""display dialog "OpenCore Legacy Patcher has detected that you are booting OpenCore from an USB or External drive.\n\nIf you would like to boot your Mac normally without a USB drive plugged in, you can install OpenCore to the internal hard drive.\n\nWould you like to launch OpenCore Legacy Patcher and install to disk?" """
                f'with icon POSIX file "{self.constants.app_icon_path}"',
            ]
            output = subprocess.run(
                args,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT
            )
            if output.returncode == 0:
                logging.info("- Launching GUI's Build/Install menu")
                self.constants.start_build_install = True
                from ...wx_gui import gui_entry
                gui_entry.EntryPoint(self.constants).start(entry=gui_entry.SupportedEntryPoints.BUILD_OC)

        except KeyError:
            logging.info("- Unable to determine if boot disk is removable, skipping prompt")