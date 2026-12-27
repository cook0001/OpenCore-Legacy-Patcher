"""
gui_sys_patch_start.py: In-window Root Patching execution view
"""

import wx
import sys
import time
import logging
import traceback
import threading
import subprocess

from .. import constants
from ..datasets import os_data
from ..support import kdk_handler, metallib_handler, utilities
from ..sys_patch import sys_patch
from ..sys_patch.patchsets import HardwarePatchsetDetection, HardwarePatchsetSettings
from ..wx_gui import gui_support, gui_strings


class SysPatchStartPanel(wx.Panel):
    """
    Downloads KDK/Metallib if needed and applies or reverts root patches in-window
    """

    def __init__(
        self,
        parent: wx.Window,
        app,
        global_constants: constants.Constants,
        patches: dict = None,
        action: str = "patch",
    ) -> None:
        super().__init__(parent)
        logging.info("Initializing Root Patching Panel")
        self.app = app
        self.constants = global_constants
        self.patches = patches or {}
        self.action = action
        self.active_step: wx.Panel = None
        self._pending_update_requires_reboot = False
        self._relocated_kexts: list[str] = []
        self._failure_reason: str = ""
        self._restart_unsafe: bool = False
        self._rollback_performed: bool = False

        self.sizer = wx.BoxSizer(wx.VERTICAL)
        self.SetSizer(self.sizer)

        if not self.patches:
            self.patches = HardwarePatchsetDetection(constants=self.constants).device_properties

    def _set_step(self, panel: wx.Panel) -> None:
        if self.active_step is not None:
            self.sizer.Detach(self.active_step)
            self.active_step.Destroy()
        self.active_step = panel
        self.sizer.Add(panel, 1, wx.EXPAND)
        self.Layout()

    def start(self) -> None:
        if self.action == "revert":
            self.revert_root_patching()
        else:
            self.start_root_patching()

    def _kdk_download(self) -> bool:
        logging.info("KDK missing, preparing KDK download")
        prog = gui_support.IndeterminateProgressPanel(
            self,
            self.constants,
            "Downloading Kernel Debug Kit",
            message="Fetching KDK database...",
        )
        self._set_step(prog)

        self.kdk_obj: kdk_handler.KernelDebugKitObject = None

        def _fetch():
            self.kdk_obj = kdk_handler.KernelDebugKitObject(
                self.constants,
                self.constants.detected_os_build,
                self.constants.detected_os_version,
            )

        thread = threading.Thread(target=_fetch)
        thread.start()
        gui_support.wait_for_thread(thread)

        if self.kdk_obj is None or self.kdk_obj.success is False:
            error_msg = self.kdk_obj.error_msg if self.kdk_obj else "Unknown error"
            wx.MessageBox(f"KDK download failed: {error_msg}", "Error", wx.OK | wx.ICON_ERROR, parent=self.app)
            return False

        kdk_download_obj = self.kdk_obj.retrieve_download()
        if not kdk_download_obj:
            return True

        if not self.app.show_download(kdk_download_obj, f"KDK Build {self.kdk_obj.kdk_url_build}"):
            return False

        val_panel = gui_support.IndeterminateProgressPanel(
            self,
            self.constants,
            f"Validating KDK: {self.kdk_obj.kdk_url_build}",
            message="Checking KDK disk image integrity...",
        )
        self._set_step(val_panel)

        val_tracker = utilities.ProgressTracker(total=100.0)
        val_state = {"percent": -1.0, "message": "Checking KDK disk image integrity...", "ok": False}

        def _on_kdk_val_progress(pct: float) -> None:
            val_tracker.update(pct)
            val_state["percent"] = pct

        def _on_kdk_val_message(msg: str) -> None:
            val_state["message"] = msg

        def _validate() -> None:
            val_state["ok"] = self.kdk_obj.validate_kdk_checksum(
                on_progress=_on_kdk_val_progress,
                on_message=_on_kdk_val_message,
            )

        val_thread = threading.Thread(target=_validate)
        val_thread.start()
        last_msg = ""
        last_pct_bucket = -1
        while val_thread.is_alive():
            if val_state["message"] != last_msg:
                last_msg = val_state["message"]
                val_panel.set_message(last_msg)
            cur_pct = val_state["percent"]
            if cur_pct >= 0.0:
                bucket = int(round(cur_pct * 10))
                if bucket != last_pct_bucket:
                    last_pct_bucket = bucket
                    val_panel.set_progress(cur_pct, eta_text=val_tracker.eta_text())
            wx.Yield()
            val_thread.join(timeout=self.constants.thread_sleep_interval)

        if val_state["ok"] is False:
            logging.error(f"KDK checksum validation failed: {self.kdk_obj.error_msg}")
            dlg = wx.MessageDialog(self.app, f"KDK checksum validation failed: {self.kdk_obj.error_msg}", "Error", wx.OK | wx.ICON_ERROR)
            try:
                dlg.ShowModal()
            finally:
                dlg.Destroy()
            return False

        logging.info("KDK download complete")
        return True

    def _metallib_download(self) -> bool:
        logging.info("MetallibSupportPkg missing, preparing Metallib download")
        prog = gui_support.IndeterminateProgressPanel(
            self,
            self.constants,
            "Downloading Metal Libraries",
            message="Fetching MetallibSupportPkg database...",
        )
        self._set_step(prog)

        self.metallib_obj: metallib_handler.MetalLibraryObject = None

        def _fetch():
            self.metallib_obj = metallib_handler.MetalLibraryObject(
                self.constants,
                self.constants.detected_os_build,
                self.constants.detected_os_version,
            )

        thread = threading.Thread(target=_fetch)
        thread.start()
        gui_support.wait_for_thread(thread)

        if self.metallib_obj is None or self.metallib_obj.success is False:
            error_msg = self.metallib_obj.error_msg if self.metallib_obj else "Unknown error"
            wx.MessageBox(f"Metallib download failed: {error_msg}", "Error", wx.OK | wx.ICON_ERROR, parent=self.app)
            return False

        dl_obj = self.metallib_obj.retrieve_download()
        if not dl_obj:
            return True

        if not self.app.show_download(dl_obj, f"Metallib Build {self.metallib_obj.metallib_url_build}"):
            return False

        inst_panel = gui_support.IndeterminateProgressPanel(
            self,
            self.constants,
            f"Installing Metallib: {self.metallib_obj.metallib_url_build}",
            message="Installing MetallibSupportPkg PKG...",
        )
        self._set_step(inst_panel)

        self.metallib_result = False
        inst_tracker = utilities.ProgressTracker(total=100.0)
        inst_state = {"percent": -1.0, "phase": "Installing MetallibSupportPkg PKG..."}

        def _on_inst_progress(pct: float) -> None:
            inst_tracker.update(pct)
            inst_state["percent"] = pct

        def _on_inst_phase(phase: str) -> None:
            inst_state["phase"] = phase

        def _install():
            self.metallib_result = self.metallib_obj.install_metallib(
                on_progress=_on_inst_progress,
                on_phase=_on_inst_phase,
            )

        thread = threading.Thread(target=_install)
        thread.start()
        last_phase = ""
        last_pct_bucket = -1
        while thread.is_alive():
            if inst_state["phase"] != last_phase:
                last_phase = inst_state["phase"]
                inst_panel.set_message(last_phase)
            cur_pct = inst_state["percent"]
            if cur_pct >= 0.0:
                bucket = int(round(cur_pct * 10))
                if bucket != last_pct_bucket:
                    last_pct_bucket = bucket
                    inst_panel.set_progress(cur_pct, eta_text=inst_tracker.eta_text())
            wx.Yield()
            thread.join(timeout=self.constants.thread_sleep_interval)

        if self.metallib_result is False:
            wx.MessageBox(f"Metallib installation failed: {self.metallib_obj.error_msg}", "Error", wx.OK | wx.ICON_ERROR, parent=self.app)
            return False

        logging.info("Metallib installation complete")
        return True

    def _prompt_clear_pending_update(self, pending_info: sys_patch.PendingUpdateInfo) -> bool:
        if pending_info.found_version and pending_info.found_build:
            msg = gui_strings.SYS_PATCH["pending_update_msg"].format(
                found_version=pending_info.found_version,
                found_build=pending_info.found_build,
                expected_version=pending_info.expected_version,
                expected_build=pending_info.expected_build,
            )
        else:
            msg = gui_strings.SYS_PATCH["pending_update_msg_generic"]

        if threading.current_thread() is threading.main_thread():
            dlg = wx.MessageDialog(
                self.app,
                msg,
                gui_strings.SYS_PATCH["pending_update_title"],
                wx.YES_NO | wx.NO_DEFAULT | wx.ICON_WARNING,
            )
            dlg.SetYesNoLabels(gui_strings.SYS_PATCH["pending_update_clear_btn"], gui_strings.NAV["cancel"])
            try:
                return dlg.ShowModal() == wx.ID_YES
            finally:
                dlg.Destroy()

        result = {"clear": False}
        done = threading.Event()

        def _show_dialog() -> None:
            try:
                dlg = wx.MessageDialog(
                    self.app,
                    msg,
                    gui_strings.SYS_PATCH["pending_update_title"],
                    wx.YES_NO | wx.NO_DEFAULT | wx.ICON_WARNING,
                )
                dlg.SetYesNoLabels(gui_strings.SYS_PATCH["pending_update_clear_btn"], gui_strings.NAV["cancel"])
                try:
                    result["clear"] = dlg.ShowModal() == wx.ID_YES
                finally:
                    dlg.Destroy()
            finally:
                done.set()

        wx.CallAfter(_show_dialog)
        done.wait()
        return result["clear"]

    def start_root_patching(self) -> None:
        logging.info("Starting root patching")
        self._pending_update_requires_reboot = False
        self._relocated_kexts = []
        self._failure_reason = ""
        self._restart_unsafe = False
        self._rollback_performed = False
        self.app.set_busy(True, "root patching")
        try:
            while gui_support.PayloadMount(self.constants, self.app).is_unpack_finished() is False:
                wx.Yield()
                time.sleep(self.constants.thread_sleep_interval)

            if self.patches.get(HardwarePatchsetSettings.KERNEL_DEBUG_KIT_REQUIRED) is True:
                if self._kdk_download() is False:
                    self.app.go_home()
                    return

            if self.patches.get(HardwarePatchsetSettings.METALLIB_SUPPORT_PKG_REQUIRED) is True:
                if self._metallib_download() is False:
                    self.app.go_home()
                    return

            summary = [
                f"• {p}" for p in self.patches
                if not p.startswith("Settings") and not p.startswith("Validation") and self.patches[p] is True
            ]
            if summary:
                summary.insert(0, gui_strings.SYS_PATCH["will_patch"])

            log_panel = gui_support.LogOutputPanel(
                self,
                title=gui_strings.SYS_PATCH["patching_title"],
                summary_lines=summary,
                on_back=self.app.go_home,
            )
            self._set_step(log_panel)

            def _worker():
                with gui_support.capture_logs(log_panel.text_box):
                    patcher = None
                    try:
                        patcher = sys_patch.PatchSysVolume(
                            self.constants.computer.real_model,
                            self.constants,
                            self.patches,
                            pending_update_prompt=self._prompt_clear_pending_update,
                        )
                        patcher.start_patch()
                    except Exception:
                        logging.error("An internal error occurred while running the Root Patcher:\n")
                        logging.error(traceback.format_exc())
                    finally:
                        if patcher is not None:
                            self._pending_update_requires_reboot = patcher.pending_update_requires_reboot
                            self._relocated_kexts = list(getattr(patcher, "relocated_kexts", []))
                            self._failure_reason = str(getattr(patcher, "failure_reason", "") or "")
                            self._restart_unsafe = bool(getattr(patcher, "restart_unsafe", False))
                            self._rollback_performed = bool(getattr(patcher, "rollback_performed", False))

            thread = threading.Thread(target=_worker)
            thread.start()
            gui_support.wait_for_thread(thread)
        finally:
            self.app.set_busy(False)

        log_panel.finish()
        self._post_patch()

    def revert_root_patching(self) -> None:
        logging.info("Reverting root patches")
        self._pending_update_requires_reboot = False
        self._relocated_kexts = []
        self._failure_reason = ""
        self._restart_unsafe = False
        self._rollback_performed = False
        log_panel = gui_support.LogOutputPanel(
            self,
            title=gui_strings.SYS_PATCH["reverting_title"],
            summary_lines=[gui_strings.SYS_PATCH["reverting_desc"]],
            on_back=self.app.go_home,
        )
        self._set_step(log_panel)

        self.app.set_busy(True, "reverting root patches")
        try:
            def _worker():
                with gui_support.capture_logs(log_panel.text_box):
                    patcher = None
                    try:
                        patcher = sys_patch.PatchSysVolume(self.constants.computer.real_model, self.constants, self.patches)
                        patcher.start_unpatch()
                    except Exception:
                        logging.error("An internal error occurred while running the Root Patcher:\n")
                        logging.error(traceback.format_exc())
                    finally:
                        if patcher is not None:
                            self._relocated_kexts = list(getattr(patcher, "relocated_kexts", []))
                            self._failure_reason = str(getattr(patcher, "failure_reason", "") or "")
                            self._restart_unsafe = bool(getattr(patcher, "restart_unsafe", False))
                            self._rollback_performed = bool(getattr(patcher, "rollback_performed", False))

            thread = threading.Thread(target=_worker)
            thread.start()
            gui_support.wait_for_thread(thread)
        finally:
            self.app.set_busy(False)

        log_panel.finish()
        self._post_patch()

    def _relocated_kext_notice(self) -> str:
        if not self._relocated_kexts:
            return ""
        listed = ", ".join(self._relocated_kexts)
        return f"\n\nNote: Moved incompatible legacy kext(s) to /Library/Relocated Extensions: {listed}"

    def _post_patch(self) -> None:
        if self.constants.root_patcher_succeeded is False:
            if self._pending_update_requires_reboot is True:
                gui_support.RestartHost(self.app).restart(
                    message=gui_strings.SYS_PATCH["pending_update_reboot_msg"]
                )
            elif self._failure_reason:
                if self._restart_unsafe:
                    detail = f"{self._failure_reason}\n\nDo NOT restart until cleanup completes. Review the log above for details."
                elif self._rollback_performed:
                    detail = f"{self._failure_reason}\n\nData-volume changes were rolled back and your current system snapshot is unchanged."
                else:
                    detail = f"{self._failure_reason}\n\nNo new snapshot was created. Your current system snapshot is unchanged."
                wx.MessageBox(detail, "Root Patcher Error", wx.OK | wx.ICON_ERROR, parent=self.app)
            return

        relocated_note = self._relocated_kext_notice()
        if self.constants.needs_to_open_preferences is False:
            gui_support.RestartHost(self.app).restart(
                message=f"Root Patcher finished successfully!{relocated_note}\n\nWould you like to reboot now?"
            )
            return

        if self.constants.detected_os >= os_data.os_data.ventura:
            gui_support.RestartHost(self.app).restart(
                message=f"Root Patcher finished successfully!\nIf prompted to open System Settings to authorize new kexts, that can be ignored. Your system is ready once restarted.{relocated_note}\n\nWould you like to reboot now?"
            )
            return

        dlg = wx.MessageDialog(
            self.app,
            "Root volume patches were installed.\n\nmacOS requires approving the new kernel extensions in System Preferences before rebooting.\n\nOpen System Preferences now?",
            "Open System Preferences?",
            wx.YES_NO | wx.ICON_INFORMATION,
        )
        dlg.SetYesNoLabels("Open System Preferences", "Ignore")
        try:
            open_prefs = dlg.ShowModal() == wx.ID_YES
        finally:
            dlg.Destroy()
        if open_prefs:
            output = subprocess.run(
                [
                    "/usr/bin/osascript", "-e",
                    'tell app "System Preferences" to activate',
                    "-e", 'tell app "System Preferences" to reveal anchor "General" of pane id "com.apple.preference.security"',
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            if output.returncode != 0:
                subprocess.run(["/usr/bin/open", "-a", "System Preferences"])
            time.sleep(5)
            sys.exit(0)