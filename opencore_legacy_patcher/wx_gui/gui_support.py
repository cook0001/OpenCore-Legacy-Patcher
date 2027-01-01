"""
gui_support.py: Utilities for interacting with wxPython GUI
"""

import wx
import sys
import time
import logging
import plistlib
import threading
import subprocess
import applescript
import contextlib
import packaging.version

from pathlib import Path

from . import gui_about, gui_strings

from .. import constants

from ..detections import device_probe
from ..support import updates

from ..datasets import (
    model_array,
    os_data,
    smbios_data
)


def get_font_face():
    if not get_font_face.font_face:
        get_font_face.font_face = wx.SystemSettings.GetFont(wx.SYS_DEFAULT_GUI_FONT).GetFaceName() or "Lucida Grande"

    return get_font_face.font_face


get_font_face.font_face = None


# Centralize the common options for font creation
def font_factory(size: int, weight):
    return wx.Font(size, wx.FONTFAMILY_DEFAULT, wx.FONTSTYLE_NORMAL, weight, False, get_font_face())


def monospace_font_factory(size: int, weight=None):
    w = wx.FONTWEIGHT_NORMAL if weight is None else weight
    return wx.Font(size, wx.FONTFAMILY_TELETYPE, wx.FONTSTYLE_NORMAL, w, False)


class AutoUpdateStages:
    INACTIVE = 0
    CHECKING = 1
    BUILDING = 2
    INSTALLING = 3
    UNPATCHING = 4
    FINISHED = 5


class GenerateMenubar:

    def __init__(self, frame: wx.Frame, global_constants: constants.Constants) -> None:
        self.frame: wx.Frame = frame
        self.constants: constants.Constants = global_constants


    def generate(self) -> wx.MenuBar:
        menubar = wx.MenuBar()
        fileMenu = wx.Menu()

        aboutItem = fileMenu.Append(wx.ID_ABOUT, "&About OpenCore Legacy Patcher")
        prefsItem = fileMenu.Append(wx.ID_PREFERENCES, gui_strings.MAIN_MENU["settings_menu"])
        checkUpdatesItem = fileMenu.Append(wx.ID_ANY, gui_strings.MAIN_MENU["check_updates_menu"])
        fileMenu.AppendSeparator()
        revealLogItem = fileMenu.Append(wx.ID_ANY, gui_strings.MAIN_MENU["reveal_log_menu"])
        exitItem = fileMenu.Append(wx.ID_EXIT, gui_strings.MAIN_MENU["quit_menu"])

        menubar.Append(fileMenu, "&File")
        self.frame.SetMenuBar(menubar)

        self.frame.Bind(wx.EVT_MENU, lambda event: gui_about.AboutFrame(self.constants), aboutItem)
        self.frame.Bind(
            wx.EVT_MENU,
            lambda event: self.frame.open_settings() if hasattr(self.frame, "open_settings") else None,
            prefsItem,
        )
        self.frame.Bind(
            wx.EVT_MENU,
            lambda event: self.frame.check_for_updates_manual() if hasattr(self.frame, "check_for_updates_manual") else None,
            checkUpdatesItem,
        )
        self.frame.Bind(
            wx.EVT_MENU,
            lambda event: subprocess.run(["/usr/bin/open", "--reveal", str(self.constants.log_filepath)]) if self.constants.log_filepath else None,
            revealLogItem,
        )
        self.frame.Bind(
            wx.EVT_MENU,
            lambda event: self.frame.request_quit() if hasattr(self.frame, "request_quit") else self.frame.Close(),
            exitItem,
        )


class GaugePulseCallback:
    """
    Uses an alternative Pulse() method for wx.Gauge() on macOS Monterey+ with non-Metal GPUs
    Dirty hack, however better to display some form of animation than none at all

    Note: This work-around is no longer needed on hosts using PatcherSupportPkg 1.1.2 or newer
    """

    def __init__(self, global_constants: constants.Constants, gauge: wx.Gauge) -> None:
        self.gauge: wx.Gauge = gauge

        self.pulse_thread: threading.Thread = None
        self.pulse_thread_active: bool = False

        self.gauge_value: int = 0
        self.pulse_forward: bool = True

        self.max_value: int = gauge.GetRange()

        self.non_metal_alternative: bool = CheckProperties(global_constants).host_is_non_metal()
        if self.non_metal_alternative is True:
            host_props = CheckProperties(global_constants)
            if host_props.host_psp_is_patchcraft() or host_props.host_psp_version() >= packaging.version.Version("1.1.2"):
                self.non_metal_alternative = False


    def start_pulse(self) -> None:
        if self.non_metal_alternative is False:
            self.gauge.Pulse()
            return
        if self.pulse_thread_active:
            return
        self.pulse_thread_active = True
        self.pulse_thread = threading.Thread(target=self._pulse, daemon=True)
        self.pulse_thread.start()


    def stop_pulse(self) -> None:
        if self.non_metal_alternative is False:
            return
        self.pulse_thread_active = False
        if self.pulse_thread and self.pulse_thread.is_alive():
            self.pulse_thread.join(timeout=1.0)


    def _set_value_safe(self, value: int) -> None:
        if not self.pulse_thread_active or not self.gauge:
            return
        try:
            if hasattr(self.gauge, "IsBeingDeleted") and self.gauge.IsBeingDeleted():
                return
            self.gauge.SetValue(value)
        except RuntimeError:
            self.pulse_thread_active = False

    def _pulse(self) -> None:
        while self.pulse_thread_active:
            if self.gauge_value == 0:
                self.pulse_forward = True

            elif self.gauge_value == self.max_value:
                self.pulse_forward = False

            if self.pulse_forward:
                self.gauge_value += 1
            else:
                self.gauge_value -= 1

            wx.CallAfter(self._set_value_safe, self.gauge_value)
            time.sleep(0.025)


class CheckProperties:

    def __init__(self, global_constants: constants.Constants) -> None:
        self.constants: constants.Constants = global_constants


    def host_can_build(self):
        """
        Check if host supports building OpenCore configs
        """
        if self.constants.custom_model:
            return True
        if self.constants.host_is_hackintosh is True:
            return False
        if self.constants.allow_oc_everywhere is True:
            return True
        if self.constants.computer.real_model in model_array.SupportedSMBIOS:
            return True

        return False


    def host_is_non_metal(self, general_check: bool = False):
        """
        Check if host is non-metal
        Primarily for wx.Gauge().Pulse() workaround (where animation doesn't work on Monterey+)
        """

        if self.constants.detected_os < os_data.os_data.monterey and general_check is False:
            return False
        if self.constants.detected_os < os_data.os_data.big_sur and general_check is True:
            return False
        if not Path("/System/Library/PrivateFrameworks/SkyLight.framework/Versions/A/SkyLightOld.dylib").exists():
            # SkyLight stubs are only used on non-Metal
            return False

        return True

    def host_is_solarium(self) -> bool:
        """
        Check if running on macOS 26, and if Solarium refresh is enabled
        """

        if self.constants.detected_os < os_data.os_data.tahoe:
            return False

        # If we are a release build, we are not Solarium for now
        if updates.is_tagged_release(self.constants.commit_info):
            return False

        return True


    def host_has_cpu_gen(self, gen: int) -> bool:
        """
        Check if host has a CPU generation equal to or greater than the specified generation
        """
        model = self.constants.custom_model if self.constants.custom_model else self.constants.computer.real_model
        if model in smbios_data.smbios_dictionary:
            if smbios_data.smbios_dictionary[model]["CPU Generation"] >= gen:
                return True
        return False


    def host_psp_is_patchcraft(self) -> bool:
        """
        Check if root volume was patched using PatchCraft's PatcherSupportPkg
        """
        oclp_plist_path = "/System/Library/CoreServices/OpenCore-Legacy-Patcher.plist"
        if not Path(oclp_plist_path).exists():
            return False

        oclp_plist = plistlib.load(open(oclp_plist_path, "rb"))
        source = oclp_plist.get("PatcherSupportPkgSource", "")
        return isinstance(source, str) and "cook0001/PatcherSupportPkg" in source


    def host_psp_version(self) -> packaging.version.Version:
        """
        Grab PatcherSupportPkg version from OpenCore-Legacy-Patcher.plist
        """
        oclp_plist_path = "/System/Library/CoreServices/OpenCore-Legacy-Patcher.plist"
        if not Path(oclp_plist_path).exists():
            return packaging.version.Version("0.0.0")

        oclp_plist = plistlib.load(open(oclp_plist_path, "rb"))
        if "PatcherSupportPkg" not in oclp_plist:
            return packaging.version.Version("0.0.0")

        if oclp_plist["PatcherSupportPkg"].startswith("v"):
            oclp_plist["PatcherSupportPkg"] = oclp_plist["PatcherSupportPkg"][1:]

        return packaging.version.parse(oclp_plist["PatcherSupportPkg"])

    def host_has_3802_gpu(self) -> bool:
        """
        Check if either host, or override model, has a 3802 GPU
        """

        gpu_archs = []
        if self.constants.custom_model:
            model = self.constants.custom_model
        else:
            model = self.constants.computer.real_model
            gpu_archs = [gpu.arch for gpu in self.constants.computer.gpus if getattr(gpu, "class_code", 0) != 0xFFFFFFFF]

        if not gpu_archs:
            gpu_archs = smbios_data.smbios_dictionary.get(model, {}).get("Stock GPUs", [])

        for arch in gpu_archs:
            if arch in [
                device_probe.Intel.Archs.Ivy_Bridge,
                device_probe.Intel.Archs.Haswell,
                device_probe.NVIDIA.Archs.Kepler,
            ]:
                return True

        return False

    def host_has_gmux(self) -> bool:
        """
        Check if target model has switchable dual GPUs (GMUX), matching efi_builder/graphics_audio.py
        """
        model = self.constants.custom_model if self.constants.custom_model else getattr(self.constants.computer, "real_model", "")
        return "Switchable GPUs" in smbios_data.smbios_dictionary.get(model, {})

    def host_has_3rd_party_nvme(self) -> bool:
        """
        Check if host has a non-Apple NVMe SSD, or allow opt-in when building for another model.
        Matches efi_builder/storage.py.
        """
        if self.constants.custom_model:
            return True

        storage = getattr(self.constants.computer, "storage", None) or []
        return any(
            isinstance(controller, device_probe.NVMeController) and controller.vendor_id != 0x106b
            for controller in storage
        )

    def host_supports_wake_on_wlan(self) -> bool:
        """
        Check if host or target model uses a Broadcom card handled by AirportBrcmFixup.
        Matches efi_builder/networking/wireless.py.
        """
        wifi = getattr(self.constants.computer, "wifi", None)
        if not self.constants.custom_model and wifi:
            if not isinstance(wifi, device_probe.Broadcom):
                return False
            if wifi.chipset == device_probe.Broadcom.Chipsets.AirportBrcmNIC:
                return bool(self.constants.allow_brcm_fixup)
            return wifi.chipset == device_probe.Broadcom.Chipsets.AirPortBrcm4360

        model = self.constants.custom_model if self.constants.custom_model else getattr(self.constants.computer, "real_model", "")
        wireless_model = smbios_data.smbios_dictionary.get(model, {}).get("Wireless Model")
        if wireless_model == device_probe.Broadcom.Chipsets.AirportBrcmNIC:
            return bool(self.constants.allow_brcm_fixup)
        return wireless_model == device_probe.Broadcom.Chipsets.AirPortBrcm4360

class PayloadMount:

    def __init__(self, global_constants: constants.Constants, frame: wx.Frame) -> None:
        self.constants: constants.Constants = global_constants
        self.frame: wx.Frame = frame


    def is_unpack_finished(self):
        if self.frame is not None:
            if getattr(self.frame, "_closing", False):
                return True
            try:
                if not bool(self.frame) or self.frame.IsBeingDeleted():
                    return True
            except RuntimeError:
                return True

        if self.constants.unpack_thread is not None and self.constants.unpack_thread.is_alive():
            return False

        if Path(self.constants.payload_kexts_path).exists():
            return True

        mount_err = getattr(self.constants, "payload_mount_error", "")
        detail = f"\n\nDetails: {mount_err}" if mount_err else ""
        # Raise error to end program
        popup = wx.MessageDialog(
            self.frame,
            "During unpacking of our internal files, we seemed to have encountered an error."
            f"{detail}\n\nIf you keep seeing this error, please try rebooting and redownloading the application.",
            "Internal Error occurred!",
            style=wx.OK | wx.ICON_EXCLAMATION
        )
        popup.ShowModal()
        popup.Destroy()
        if self.frame is not None:
            try:
                self.frame.Freeze()
            except RuntimeError:
                pass
        sys.exit(1)


class ThreadHandler(logging.Handler):
    """
    Reroutes logging output to a wx.TextCtrl using safe UI callbacks
    """

    def __init__(self, text_box: wx.TextCtrl):
        logging.Handler.__init__(self)
        self.text_box = text_box
        self._closed = False

    def close(self) -> None:
        self._closed = True
        self.text_box = None
        super().close()

    def _append_safe(self, text_box: wx.TextCtrl, text: str) -> None:
        if self._closed or text_box is None:
            return
        try:
            if not bool(text_box) or (hasattr(text_box, "IsBeingDeleted") and text_box.IsBeingDeleted()):
                return
            text_box.AppendText(text)
        except RuntimeError:
            pass

    def emit(self, record: logging.LogRecord):
        if self._closed or self.text_box is None:
            return
        target = self.text_box
        msg = self.format(record) + '\n'
        try:
            wx.CallAfter(self._append_safe, target, msg)
        except (RuntimeError, AssertionError):
            pass


DEFAULT_THREAD_SLEEP_INTERVAL: float = 0.05


def wait_for_thread(thread: threading.Thread, sleep_interval=None):
    """
    Waits for a thread to finish while processing UI events at regular intervals
    to prevent UI freezing and excessive CPU usage.
    """
    interval = DEFAULT_THREAD_SLEEP_INTERVAL if sleep_interval is None else sleep_interval

    while thread.is_alive():
        wx.Yield()
        thread.join(timeout=interval)


class RestartHost:
    """
    Restarts the host machine
    """

    def __init__(self, frame: wx.Frame) -> None:
        self.frame: wx.Frame = frame


    def restart(self, event: wx.Event = None, message: str = ""):
        self.popup = wx.MessageDialog(
            self.frame,
            message,
            "Reboot to apply?",
            wx.YES_NO | wx.YES_DEFAULT | wx.ICON_INFORMATION
        )
        self.popup.SetYesNoLabels("Reboot", "Ignore")
        try:
            answer = self.popup.ShowModal()
        finally:
            self.popup.Destroy()
        if answer == wx.ID_YES:
            # Reboots with Count Down prompt (user can still dismiss if needed)
            self.frame.Hide()
            wx.Yield()
            try:
                applescript.AppleScript('tell app "loginwindow" to «event aevtrrst»').run()
            except applescript.ScriptError as e:
                logging.error(f"Error while trying to reboot: {e}")
            sys.exit(0)


@contextlib.contextmanager
def capture_logs(text_box: wx.TextCtrl):
    """
    Safely attach ThreadHandler to root logger and always detach and close that exact handler
    """
    logger = logging.getLogger()
    handler = ThreadHandler(text_box)
    logger.addHandler(handler)
    try:
        yield handler
    finally:
        logger.removeHandler(handler)
        handler.close()


class PageHeader(wx.Panel):
    """
    Standard top header bar for views inside the single-window shell
    """

    def __init__(self, parent: wx.Window, title: str, subtitle: str = "", back_label: str = gui_strings.NAV["back"], on_back=None) -> None:
        super().__init__(parent)
        self._raw_title = title
        self._raw_subtitle = subtitle
        self._last_wrap_width = -1

        outer = wx.BoxSizer(wx.VERTICAL)
        row = wx.BoxSizer(wx.HORIZONTAL)

        self.back_button = None
        if on_back is not None:
            self.back_button = wx.Button(self, label=f"← {back_label}")
            self.back_button.SetFont(font_factory(12, wx.FONTWEIGHT_NORMAL))
            self.back_button.Bind(wx.EVT_BUTTON, lambda event: on_back())
            row.Add(self.back_button, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 12)

        text_col = wx.BoxSizer(wx.VERTICAL)
        self.title_label = wx.StaticText(self, label=title)
        self.title_label.SetFont(font_factory(18, wx.FONTWEIGHT_BOLD))
        text_col.Add(self.title_label, 0, wx.EXPAND)

        self.subtitle_label = None
        if subtitle:
            self.subtitle_label = wx.StaticText(self, label=subtitle)
            self.subtitle_label.SetFont(font_factory(12, wx.FONTWEIGHT_NORMAL))
            self.subtitle_label.SetForegroundColour(wx.Colour(128, 128, 128))
            text_col.Add(self.subtitle_label, 0, wx.EXPAND | wx.TOP, 2)

        row.Add(text_col, 1, wx.ALIGN_CENTER_VERTICAL)
        outer.Add(row, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 16)
        outer.AddSpacer(10)
        outer.Add(wx.StaticLine(self), 0, wx.EXPAND | wx.LEFT | wx.RIGHT, 16)
        self.SetSizer(outer)
        self.Bind(wx.EVT_SIZE, self._on_resize)

    def _compute_text_wrap_width(self) -> int:
        try:
            client_size = self.GetClientSize()
            total_w = client_size.GetWidth() if hasattr(client_size, "GetWidth") else int(client_size[0])
        except Exception:
            return 0
        if not isinstance(total_w, int) or total_w <= 0:
            return 0
        reserved = 32  # left + right outer margins (16px each)
        if self.back_button is not None:
            try:
                back_size = self.back_button.GetBestSize()
                back_w = back_size.GetWidth() if hasattr(back_size, "GetWidth") else int(back_size[0])
                if isinstance(back_w, int) and back_w > 0:
                    reserved += back_w + 12
            except Exception:
                pass
        return max(160, total_w - reserved)

    def _rewrap_labels(self, force: bool = False) -> None:
        avail_w = self._compute_text_wrap_width()
        if avail_w <= 0 or (not force and avail_w == self._last_wrap_width):
            return
        self._last_wrap_width = avail_w

        prev_height = None
        try:
            best = self.GetBestSize()
            prev_height = best.GetHeight() if hasattr(best, "GetHeight") else int(best[1])
        except Exception:
            pass

        self.title_label.SetLabel(self._raw_title)
        self.title_label.Wrap(avail_w)
        if self.subtitle_label is not None:
            self.subtitle_label.SetLabel(self._raw_subtitle)
            self.subtitle_label.Wrap(avail_w)
        self.InvalidateBestSize()
        self.Layout()

        parent = self.GetParent()
        if parent is not None:
            try:
                new_best = self.GetBestSize()
                new_height = new_best.GetHeight() if hasattr(new_best, "GetHeight") else int(new_best[1])
                if prev_height is None or new_height != prev_height:
                    parent.Layout()
            except Exception:
                pass

    def _on_resize(self, event: wx.SizeEvent) -> None:
        event.Skip()
        self._rewrap_labels()

    def set_subtitle(self, subtitle: str) -> None:
        self._raw_subtitle = subtitle
        if self.subtitle_label is not None:
            self.subtitle_label.SetLabel(subtitle)
            self._rewrap_labels(force=True)

    def set_back_enabled(self, enabled: bool) -> None:
        if self.back_button is not None:
            self.back_button.Enable(enabled)


class IndeterminateProgressPanel(wx.Panel):
    """
    Reusable loading/progress panel supporting both indeterminate pulsing and
    determinate percentage/ETA updates, plus optional Back disable while busy.
    """

    def __init__(
        self,
        parent: wx.Window,
        global_constants: constants.Constants,
        title: str,
        message: str = "",
        back_label: str = None,
        on_back=None,
        disable_back: bool = True,
    ) -> None:
        super().__init__(parent)
        self._constants = global_constants
        self._determinate = False
        sizer = wx.BoxSizer(wx.VERTICAL)
        self.header = PageHeader(self, title, back_label=back_label or gui_strings.NAV["return_main"], on_back=on_back)
        if on_back is not None and disable_back:
            self.header.set_back_enabled(False)
        sizer.Add(self.header, 0, wx.EXPAND)

        sizer.AddStretchSpacer(1)

        self.status_label = wx.StaticText(self, label=message, style=wx.ALIGN_CENTER_HORIZONTAL)
        self.status_label.SetFont(font_factory(14, wx.FONTWEIGHT_NORMAL))
        sizer.Add(self.status_label, 0, wx.ALIGN_CENTER_HORIZONTAL | wx.LEFT | wx.RIGHT, 30)
        sizer.AddSpacer(8)

        self.detail_label = wx.StaticText(self, label="", style=wx.ALIGN_CENTER_HORIZONTAL)
        self.detail_label.SetFont(font_factory(12, wx.FONTWEIGHT_NORMAL))
        self.detail_label.SetForegroundColour(wx.Colour(128, 128, 128))
        sizer.Add(self.detail_label, 0, wx.ALIGN_CENTER_HORIZONTAL | wx.LEFT | wx.RIGHT, 30)
        sizer.AddSpacer(12)

        self.progress_bar = wx.Gauge(self, range=1000, size=(380, 24), style=wx.GA_HORIZONTAL | wx.GA_SMOOTH)
        sizer.Add(self.progress_bar, 0, wx.ALIGN_CENTER_HORIZONTAL)

        sizer.AddStretchSpacer(2)
        self.SetSizer(sizer)

        self._pulse = GaugePulseCallback(global_constants, self.progress_bar)
        self._pulse.start_pulse()

    def set_message(self, message: str) -> None:
        try:
            if not bool(self) or self.IsBeingDeleted():
                return
            self.status_label.SetLabel(message)
            self.Layout()
        except RuntimeError:
            pass

    def set_progress(self, percent: float, detail: str = None, eta_text: str = None) -> None:
        try:
            if not bool(self) or self.IsBeingDeleted():
                return
            if percent is None or percent < 0:
                if self._determinate:
                    self._determinate = False
                    self._pulse = GaugePulseCallback(self._constants, self.progress_bar)
                    self._pulse.start_pulse()
            else:
                if not self._determinate:
                    self.stop()
                    self._determinate = True
                    self.progress_bar.SetRange(1000)
                clamped = max(0.0, min(float(percent), 100.0))
                self.progress_bar.SetValue(int(round(clamped * 10)))

            parts = []
            if percent is not None and percent >= 0:
                parts.append(f"{min(percent, 100.0):.1f}%")
            if detail:
                parts.append(detail)
            if eta_text:
                parts.append(f"ETA: {eta_text}")
            if parts:
                self.detail_label.SetLabel(" — ".join(parts))
            elif detail is not None:
                self.detail_label.SetLabel(detail)
            self.Layout()
        except RuntimeError:
            pass

    def stop(self) -> None:
        if self._pulse:
            self._pulse.stop_pulse()

    def Destroy(self) -> bool:
        self.stop()
        return super().Destroy()


class LogOutputPanel(wx.Panel):
    """
    Reusable log-streaming task view (used for Build, Install OpenCore, Root Patching)
    """

    def __init__(
        self,
        parent: wx.Window,
        title: str,
        subtitle: str = "",
        summary_lines: list = None,
        primary_label: str = None,
        on_primary=None,
        on_back=None,
        global_constants: constants.Constants = None,
    ) -> None:
        super().__init__(parent)
        self._constants = global_constants or getattr(parent, "constants", None)
        self._pulse = None
        sizer = wx.BoxSizer(wx.VERTICAL)

        self.header = PageHeader(self, title, subtitle=subtitle, back_label=gui_strings.NAV["return_main"], on_back=on_back)
        self.header.set_back_enabled(False)
        sizer.Add(self.header, 0, wx.EXPAND)

        if summary_lines:
            summary = wx.StaticText(self, label="\n".join(summary_lines))
            summary.SetFont(font_factory(12, wx.FONTWEIGHT_NORMAL))
            sizer.Add(summary, 0, wx.LEFT | wx.RIGHT | wx.TOP, 16)

        self.activity_bar = wx.Gauge(self, range=100, size=(-1, 10), style=wx.GA_HORIZONTAL | wx.GA_SMOOTH)
        sizer.Add(self.activity_bar, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 16)
        if self._constants is not None:
            self._pulse = GaugePulseCallback(self._constants, self.activity_bar)
            self._pulse.start_pulse()
        else:
            self.activity_bar.Pulse()

        self.text_box = wx.TextCtrl(self, value="", style=wx.TE_READONLY | wx.TE_MULTILINE | wx.TE_RICH2)
        self.text_box.SetFont(monospace_font_factory(11, wx.FONTWEIGHT_NORMAL))
        sizer.Add(self.text_box, 1, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP | wx.BOTTOM, 16)

        btn_row = wx.BoxSizer(wx.HORIZONTAL)
        self.copy_button = wx.Button(self, label=gui_strings.NAV["copy_log"], size=(100, 30))
        self.copy_button.SetFont(font_factory(12, wx.FONTWEIGHT_NORMAL))
        self.copy_button.Bind(wx.EVT_BUTTON, self._on_copy_log)
        btn_row.Add(self.copy_button, 0, wx.RIGHT, 8)

        self.reveal_button = None
        log_fp = getattr(self._constants, "log_filepath", None) if self._constants is not None else None
        if log_fp:
            self.reveal_button = wx.Button(self, label=gui_strings.NAV["reveal_log"], size=(105, 30))
            self.reveal_button.SetFont(font_factory(12, wx.FONTWEIGHT_NORMAL))
            self.reveal_button.Bind(wx.EVT_BUTTON, self._on_reveal_log)
            btn_row.Add(self.reveal_button, 0, wx.RIGHT, 12)

        self.primary_button = None
        if primary_label and on_primary is not None:
            self.primary_button = wx.Button(self, label=primary_label, size=(185, 30))
            self.primary_button.SetFont(font_factory(13, wx.FONTWEIGHT_NORMAL))
            self.primary_button.Bind(wx.EVT_BUTTON, lambda event: on_primary())
            self.primary_button.Disable()
            btn_row.Add(self.primary_button, 0, wx.RIGHT, 8)

        self.return_button = wx.Button(self, label=gui_strings.NAV["return_main"], size=(170, 30))
        self.return_button.SetFont(font_factory(13, wx.FONTWEIGHT_NORMAL))
        if on_back is not None:
            self.return_button.Bind(wx.EVT_BUTTON, lambda event: on_back())
        self.return_button.Disable()
        btn_row.Add(self.return_button, 0)

        sizer.Add(btn_row, 0, wx.ALIGN_CENTER_HORIZONTAL | wx.LEFT | wx.RIGHT | wx.BOTTOM, 16)
        self.SetSizer(sizer)

    def _on_copy_log(self, event: wx.Event = None) -> None:
        try:
            content = self.text_box.GetValue()
        except RuntimeError:
            return
        clipboard = wx.Clipboard.Get()
        if clipboard.Open():
            try:
                clipboard.SetData(wx.TextDataObject(content))
            finally:
                clipboard.Close()
            self.copy_button.SetLabel(gui_strings.NAV["copied_log"])
            wx.CallLater(1500, self._reset_copy_label)

    def _reset_copy_label(self) -> None:
        try:
            if self.copy_button and not self.copy_button.IsBeingDeleted():
                self.copy_button.SetLabel(gui_strings.NAV["copy_log"])
        except RuntimeError:
            pass

    def _on_reveal_log(self, event: wx.Event = None) -> None:
        log_fp = getattr(self._constants, "log_filepath", None) if self._constants is not None else None
        if log_fp:
            subprocess.run(["/usr/bin/open", "--reveal", str(log_fp)])

    def finish(self, enable_primary: bool = False) -> None:
        if self._pulse is not None:
            self._pulse.stop_pulse()
            self._pulse = None
        try:
            if self.activity_bar and not self.activity_bar.IsBeingDeleted():
                self.activity_bar.Hide()
            self.header.set_back_enabled(True)
            self.return_button.Enable(True)
            if self.primary_button is not None:
                self.primary_button.Enable(enable_primary)
            self.Layout()
        except RuntimeError:
            pass

    def Destroy(self) -> bool:
        if self._pulse is not None:
            self._pulse.stop_pulse()
            self._pulse = None
        return super().Destroy()