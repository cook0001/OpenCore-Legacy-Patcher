"""
gui_macos_installer_flash.py: In-window macOS Installer Flash Panel
"""

import os
import wx
import queue
import logging
import plistlib
import tempfile
import threading
import subprocess
import webbrowser

from pathlib import Path

from .. import constants
from ..datasets import model_array, os_data
from ..wx_gui import gui_support, gui_strings
from ..support import (
    macos_installer_handler,
    utilities,
    network_handler,
    kdk_handler,
    metallib_handler,
    subprocess_wrapper,
    updates,
)


class macOSInstallerFlashPanel(wx.Panel):
    """
    In-window multi-step installer selector, USB disk picker, and sequential flash/asset pipeline
    """

    def __init__(self, parent: wx.Window, app, global_constants: constants.Constants) -> None:
        super().__init__(parent)
        logging.info("Initializing macOS Installer Flash Panel")
        self.app = app
        self.constants = global_constants

        self.available_installers_local: dict = {}
        self.available_disks: dict = {}
        self.prepare_result: bool = False
        self.result: bool = False
        self.flash_error = None
        self.active_step: wx.Panel = None
        self.build_ocpbp_usb: bool = False
        self.ocpbp_requested: bool = False
        self.selected_ocpbp_layout: dict = None
        self.selected_target_partition: str = None
        self.ocpbp_checkbox: wx.CheckBox = None
        self._installer_script_path: Path = None

        self.sizer = wx.BoxSizer(wx.VERTICAL)
        self.SetSizer(self.sizer)

    def _is_ocpbp_ui_enabled(self) -> bool:
        return bool(getattr(self.constants, "ocpbp_bundled_build", False))

    def _set_step(self, panel: wx.Panel) -> None:
        if self.active_step is not None:
            self.sizer.Detach(self.active_step)
            self.active_step.Destroy()
        self.active_step = panel
        self.sizer.Add(panel, 1, wx.EXPAND)
        self.Layout()

    def start(self) -> None:
        self._scan_installers()

    def _scan_installers(self) -> None:
        self._set_step(
            gui_support.IndeterminateProgressPanel(
                self,
                self.constants,
                gui_strings.INSTALLER["fetching_local"],
                message=gui_strings.INSTALLER["fetching_local"],
                back_label=gui_strings.NAV["back"],
                on_back=lambda: self.app.navigate("installer_choice"),
            )
        )

        def _fetch():
            self.available_installers_local = macos_installer_handler.LocalInstallerCatalog().available_apps or {}

        thread = threading.Thread(target=_fetch)
        thread.start()
        gui_support.wait_for_thread(thread)
        self._show_installer_list()

    def _show_installer_list(self) -> None:
        step = wx.Panel(self)
        outer = wx.BoxSizer(wx.VERTICAL)
        outer.Add(
            gui_support.PageHeader(
                step,
                gui_strings.INSTALLER["select_local"],
                back_label=gui_strings.NAV["back"],
                on_back=lambda: self.app.navigate("installer_choice"),
            ),
            0,
            wx.EXPAND,
        )

        scroll = wx.ScrolledWindow(step, style=wx.VSCROLL)
        scroll.SetScrollRate(0, 16)
        list_sizer = wx.BoxSizer(wx.VERTICAL)

        if self.available_installers_local:
            logging.info("Installer(s) found:")
            entries = len(self.available_installers_local)
            for app_key, info in self.available_installers_local.items():
                logging.info(f"- {info['Short Name']}: {info['Version']} ({info['Build']})")
                unsupported = info["Minimum Host OS"] > self.constants.detected_os
                if unsupported:
                    min_str = os_data.os_conversion.convert_kernel_to_marketing_name(info["Minimum Host OS"])
                    app_str = f"{info['Short Name']} (Requires {min_str})"
                else:
                    app_str = f"{info['Short Name']}: {info['Version']} ({info['Build']})"

                btn = wx.Button(scroll, label=app_str, size=(420, 32))
                btn.SetFont(gui_support.font_factory(13, wx.FONTWEIGHT_NORMAL))
                btn.Bind(wx.EVT_BUTTON, lambda event, inst=info: self.on_select(inst))
                if unsupported:
                    btn.Disable()
                elif entries == 1:
                    btn.SetDefault()
                list_sizer.Add(btn, 0, wx.ALIGN_CENTER_HORIZONTAL | wx.BOTTOM, 8)
        else:
            empty = wx.StaticText(scroll, label=gui_strings.INSTALLER["no_local"])
            empty.SetFont(gui_support.font_factory(13, wx.FONTWEIGHT_NORMAL))
            list_sizer.Add(empty, 0, wx.ALIGN_CENTER_HORIZONTAL | wx.TOP, 20)

        scroll.SetSizer(list_sizer)
        scroll.FitInside()
        outer.Add(scroll, 1, wx.EXPAND | wx.ALL, 16)

        ret_btn = wx.Button(step, label=gui_strings.NAV["return_main"], size=(170, 30))
        ret_btn.SetFont(gui_support.font_factory(13, wx.FONTWEIGHT_NORMAL))
        ret_btn.Bind(wx.EVT_BUTTON, lambda event: self.app.go_home())
        outer.Add(ret_btn, 0, wx.ALIGN_CENTER_HORIZONTAL | wx.BOTTOM, 16)

        step.SetSizer(outer)
        self._set_step(step)

    @staticmethod
    def _installer_xnu_major(installer: dict) -> int:
        os_major = installer.get("OS")
        if isinstance(os_major, int) and os_major > 0:
            return os_major
        build = str(installer.get("Build", ""))
        if len(build) >= 2 and build[:2].isdigit():
            return int(build[:2])
        return 0

    def on_select(self, installer: dict, skip_fusion_warning: bool = False, rescan: bool = False) -> None:
        if rescan:
            logging.info("Rescanning external disks...")
        else:
            logging.info(f"Selected installer: {installer['Short Name']} ({installer['Version']} ({installer['Build']}))")
        if (
            not skip_fusion_warning
            and not self.constants.custom_model
            and self._installer_xnu_major(installer) >= os_data.os_data.tahoe
            and utilities.detect_fusion_drive()
        ):
            logging.warning(f"Fusion Drive detected on host while selecting local installer {installer['Version']} ({installer['Build']})")
            dlg = wx.MessageDialog(
                self.app,
                gui_strings.INSTALLER["tahoe_fusion_msg"],
                gui_strings.INSTALLER["tahoe_fusion_title"],
                wx.YES_NO | wx.CANCEL | wx.ICON_WARNING,
            )
            dlg.SetYesNoCancelLabels("View GitHub Issue", "Continue", "Cancel")
            try:
                res = dlg.ShowModal()
            finally:
                dlg.Destroy()
            if res == wx.ID_CANCEL:
                return
            if res == wx.ID_YES:
                webbrowser.open("https://github.com/dortania/OpenCore-Legacy-Patcher/issues/1167")
                return

        self._set_step(
            gui_support.IndeterminateProgressPanel(
                self,
                self.constants,
                gui_strings.INSTALLER["fetching_usb"],
                message=gui_strings.INSTALLER["fetching_usb"],
                back_label=gui_strings.NAV["back"],
                on_back=self._show_installer_list,
            )
        )

        def _fetch_disks():
            self.available_disks = macos_installer_handler.InstallerCreation().list_disk_to_format() or {}
            ignore = ("disk image", "read-only", "virtual")
            for disk in list(self.available_disks.keys()):
                if any(token in self.available_disks[disk]["name"].lower() for token in ignore):
                    del self.available_disks[disk]

        thread = threading.Thread(target=_fetch_disks)
        thread.start()
        gui_support.wait_for_thread(thread)
        self._show_disk_list(installer)

    def _show_disk_list(self, installer: dict) -> None:
        step = wx.Panel(self)
        outer = wx.BoxSizer(wx.VERTICAL)
        outer.Add(
            gui_support.PageHeader(
                step,
                gui_strings.INSTALLER["select_usb"],
                subtitle=f"Installer: {installer['Short Name']} ({installer['Version']})",
                back_label=gui_strings.NAV["back"],
                on_back=self._show_installer_list,
            ),
            0,
            wx.EXPAND,
        )

        scroll = wx.ScrolledWindow(step, style=wx.VSCROLL)
        scroll.SetScrollRate(0, 16)
        list_sizer = wx.BoxSizer(wx.VERTICAL)

        self.ocpbp_checkbox = None
        self.build_ocpbp_usb = False
        self.ocpbp_requested = False
        self.selected_ocpbp_layout = None
        self.selected_target_partition = None
        layouts = {}

        if self.available_disks:
            logging.info("Available disks:")
            entries = len(self.available_disks)
            for disk_key, dinfo in self.available_disks.items():
                logging.info(f" - {disk_key}: {dinfo['name']} - {utilities.human_fmt(dinfo['size'])}")
                if self._is_ocpbp_ui_enabled():
                    layouts[disk_key] = macos_installer_handler.compute_ocpbp_usb_layout(
                        dinfo["size"],
                        installer["Path"],
                    )
                btn = wx.Button(scroll, label=f"{disk_key}: {dinfo['name']} - {utilities.human_fmt(dinfo['size'])}", size=(460, 32))
                btn.SetFont(gui_support.font_factory(13, wx.FONTWEIGHT_NORMAL))
                btn.Bind(wx.EVT_BUTTON, lambda event, dk=disk_key, d=dinfo: self._on_pick_disk(dk, d, installer))
                if entries == 1:
                    btn.SetDefault()
                list_sizer.Add(btn, 0, wx.ALIGN_CENTER_HORIZONTAL | wx.BOTTOM, 8)
        else:
            empty = wx.StaticText(scroll, label=gui_strings.INSTALLER["no_usb"])
            empty.SetFont(gui_support.font_factory(13, wx.FONTWEIGHT_BOLD))
            list_sizer.Add(empty, 0, wx.ALIGN_CENTER_HORIZONTAL | wx.TOP, 20)

        scroll.SetSizer(list_sizer)
        scroll.FitInside()
        outer.Add(scroll, 1, wx.EXPAND | wx.ALL, 16)

        if self.available_disks and self._is_ocpbp_ui_enabled():
            any_fits = any(layout["fits"] for layout in layouts.values())
            sample_layout = next(iter(layouts.values()))

            self.ocpbp_checkbox = wx.CheckBox(step, label=gui_strings.INSTALLER["ocpbp_checkbox"])
            self.ocpbp_checkbox.SetFont(gui_support.font_factory(12, wx.FONTWEIGHT_BOLD))
            self.ocpbp_checkbox.SetValue(any_fits)
            if not any_fits:
                self.ocpbp_checkbox.Disable()
            outer.Add(self.ocpbp_checkbox, 0, wx.ALIGN_CENTER_HORIZONTAL | wx.BOTTOM, 4)

            if any_fits:
                note_text = gui_strings.INSTALLER["ocpbp_fit_note"].format(
                    installer_size=sample_layout["installer_size_arg"]
                )
            else:
                note_text = gui_strings.INSTALLER["ocpbp_small_note"].format(
                    required_size=utilities.human_fmt(sample_layout["required_total_bytes"])
                )
            ocpbp_note = wx.StaticText(step, label=note_text, style=wx.ALIGN_CENTER_HORIZONTAL)
            ocpbp_note.SetFont(gui_support.font_factory(11, wx.FONTWEIGHT_NORMAL))
            ocpbp_note.SetForegroundColour(wx.Colour(128, 128, 128))
            outer.Add(ocpbp_note, 0, wx.ALIGN_CENTER_HORIZONTAL | wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)

        btn_row = wx.BoxSizer(wx.HORIZONTAL)
        rescan_btn = wx.Button(step, label=gui_strings.INSTALLER["rescan_usb"], size=(150, 30))
        rescan_btn.SetFont(gui_support.font_factory(13, wx.FONTWEIGHT_NORMAL))
        rescan_btn.Bind(wx.EVT_BUTTON, lambda event: self.on_select(installer, skip_fusion_warning=True, rescan=True))
        btn_row.Add(rescan_btn, 0, wx.RIGHT, 10)

        ret_btn = wx.Button(step, label=gui_strings.NAV["return_main"], size=(170, 30))
        ret_btn.SetFont(gui_support.font_factory(13, wx.FONTWEIGHT_NORMAL))
        ret_btn.Bind(wx.EVT_BUTTON, lambda event: self.app.go_home())
        btn_row.Add(ret_btn, 0)

        outer.Add(btn_row, 0, wx.ALIGN_CENTER_HORIZONTAL | wx.BOTTOM, 16)
        step.SetSizer(outer)
        self._set_step(step)

    def _on_pick_disk(self, disk_key: str, disk: dict, installer: dict) -> None:
        self.ocpbp_requested = bool(
            self._is_ocpbp_ui_enabled()
            and self.ocpbp_checkbox is not None
            and self.ocpbp_checkbox.GetValue()
        )
        if disk.get("partitions"):
            self.ocpbp_checkbox = None
            self._show_partition_list(disk_key, disk, installer)
            return
        self.on_select_disk(disk, installer)

    def _show_partition_list(self, disk_key: str, disk: dict, installer: dict) -> None:
        step = wx.Panel(self)
        outer = wx.BoxSizer(wx.VERTICAL)
        outer.Add(
            gui_support.PageHeader(
                step,
                gui_strings.INSTALLER["select_target_title"].format(disk=disk_key),
                subtitle=f"{disk['name']} ({utilities.human_fmt(disk['size'])}) - {installer['Short Name']}",
                back_label=gui_strings.NAV["back"],
                on_back=lambda: self._show_disk_list(installer),
            ),
            0,
            wx.EXPAND,
        )

        ocpbp_fits = False
        if self.ocpbp_requested:
            ocpbp_fits = macos_installer_handler.compute_ocpbp_usb_layout(
                disk["size"], installer["Path"]
            )["fits"]

        erase_label = (
            gui_strings.INSTALLER["erase_disk_ocpbp_btn"]
            if ocpbp_fits
            else gui_strings.INSTALLER["erase_disk_btn"]
        ).format(disk=disk_key, size=utilities.human_fmt(disk["size"]))

        erase_btn = wx.Button(step, label=erase_label, size=(480, 34))
        erase_btn.SetFont(gui_support.font_factory(13, wx.FONTWEIGHT_BOLD))
        erase_btn.SetDefault()
        erase_btn.Bind(wx.EVT_BUTTON, lambda event: self.on_select_disk(disk, installer, target_partition=None))
        outer.Add(erase_btn, 0, wx.ALIGN_CENTER_HORIZONTAL | wx.TOP | wx.BOTTOM, 12)

        part_heading = wx.StaticText(step, label=gui_strings.INSTALLER["or_select_partition"])
        part_heading.SetFont(gui_support.font_factory(12, wx.FONTWEIGHT_NORMAL))
        part_heading.SetForegroundColour(wx.Colour(128, 128, 128))
        outer.Add(part_heading, 0, wx.ALIGN_CENTER_HORIZONTAL | wx.BOTTOM, 6)

        scroll = wx.ScrolledWindow(step, style=wx.VSCROLL)
        scroll.SetScrollRate(0, 16)
        list_sizer = wx.BoxSizer(wx.VERTICAL)

        min_part_bytes = macos_installer_handler.compute_min_partition_bytes(installer["Path"])
        logging.info(f"Eligible GPT partitions on {disk_key} (min required: {utilities.human_fmt(min_part_bytes)}):")
        for part_key, pinfo in disk["partitions"].items():
            fs_label = pinfo.get("fs") or pinfo.get("type", "")
            fits_part = pinfo["size"] >= min_part_bytes
            logging.info(f" - {part_key}: {pinfo['name']} ({fs_label}) - {utilities.human_fmt(pinfo['size'])}")
            if fits_part:
                label = f"{part_key}: {pinfo['name']} ({fs_label}) - {utilities.human_fmt(pinfo['size'])}"
            else:
                label = (
                    f"{part_key}: {pinfo['name']} - {utilities.human_fmt(pinfo['size'])} "
                    f"(Needs {utilities.human_fmt(min_part_bytes)})"
                )
            btn = wx.Button(scroll, label=label, size=(480, 32))
            btn.SetFont(gui_support.font_factory(13, wx.FONTWEIGHT_NORMAL))
            if fits_part:
                btn.Bind(wx.EVT_BUTTON, lambda event, p=pinfo: self.on_select_disk(disk, installer, target_partition=p))
            else:
                btn.Disable()
            list_sizer.Add(btn, 0, wx.ALIGN_CENTER_HORIZONTAL | wx.BOTTOM, 8)

        scroll.SetSizer(list_sizer)
        scroll.FitInside()
        outer.Add(scroll, 1, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)

        if disk.get("has_efi") is False:
            efi_note = wx.StaticText(step, label=gui_strings.INSTALLER["no_efi_note"], style=wx.ALIGN_CENTER_HORIZONTAL)
            efi_note.SetFont(gui_support.font_factory(11, wx.FONTWEIGHT_NORMAL))
            efi_note.SetForegroundColour(wx.Colour(128, 128, 128))
            outer.Add(efi_note, 0, wx.ALIGN_CENTER_HORIZONTAL | wx.LEFT | wx.RIGHT | wx.BOTTOM, 6)

        if self.ocpbp_requested:
            ocpbp_note = wx.StaticText(step, label=gui_strings.INSTALLER["partition_ocpbp_note"], style=wx.ALIGN_CENTER_HORIZONTAL)
            ocpbp_note.SetFont(gui_support.font_factory(11, wx.FONTWEIGHT_NORMAL))
            ocpbp_note.SetForegroundColour(wx.Colour(128, 128, 128))
            outer.Add(ocpbp_note, 0, wx.ALIGN_CENTER_HORIZONTAL | wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)

        ret_btn = wx.Button(step, label=gui_strings.NAV["return_main"], size=(170, 30))
        ret_btn.SetFont(gui_support.font_factory(13, wx.FONTWEIGHT_NORMAL))
        ret_btn.Bind(wx.EVT_BUTTON, lambda event: self.app.go_home())
        outer.Add(ret_btn, 0, wx.ALIGN_CENTER_HORIZONTAL | wx.BOTTOM, 16)

        step.SetSizer(outer)
        self._set_step(step)

    @staticmethod
    def _read_disk_mb(root_disk: str, fallback: float = 0.0) -> float:
        try:
            return float(utilities.monitor_disk_output(root_disk))
        except Exception:
            return fallback

    def _msgbox(self, message: str, caption: str, style: int) -> int:
        parent = getattr(self, "app", None)
        if parent is not None:
            return wx.MessageBox(message, caption, style, parent=parent)
        return wx.MessageBox(message, caption, style)

    def on_select_disk(self, disk: dict, installer: dict, target_partition: dict = None) -> None:
        target_partition_node = target_partition["identifier"] if target_partition else None

        if target_partition is not None:
            ocpbp_requested = False
        else:
            ocpbp_requested = bool(
                self._is_ocpbp_ui_enabled()
                and (
                    self.ocpbp_checkbox.GetValue()
                    if self.ocpbp_checkbox is not None
                    else getattr(self, "ocpbp_requested", False)
                )
            )
        layout = None
        use_ocpbp = False
        if ocpbp_requested:
            layout = macos_installer_handler.compute_ocpbp_usb_layout(disk["size"], installer["Path"])
            if layout["fits"]:
                use_ocpbp = True
            else:
                fallback = self._msgbox(
                    f"'{disk['name']}' is too small for the 3-partition OCPBP layout ({layout['reason']}).\n\n"
                    "Continue with a standard 2-partition macOS installer USB instead?",
                    "USB Drive Size Warning",
                    wx.YES_NO | wx.NO_DEFAULT | wx.ICON_WARNING,
                )
                if fallback != wx.YES:
                    return

        if use_ocpbp:
            target_model = self.constants.custom_model or self.constants.computer.real_model
            host_is_hackintosh = bool(getattr(self.constants, "host_is_hackintosh", False))
            if (
                (not self.constants.custom_model and host_is_hackintosh)
                or (target_model not in model_array.SupportedSMBIOS and not self.constants.allow_oc_everywhere)
            ):
                self._msgbox(
                    f"Cannot build an OCPBP USB for unsupported Target Model '{target_model}'.\n\n"
                    "Open Settings and select your target Mac model under Target Model before creating an OCPBP USB.",
                    "Target Model Required",
                    wx.OK | wx.ICON_WARNING,
                )
                return

        self.build_ocpbp_usb = use_ocpbp
        self.selected_ocpbp_layout = layout if use_ocpbp else None
        self.selected_target_partition = target_partition_node

        if target_partition is not None:
            part_label = target_partition.get("partition") or target_partition_node
            part_name = target_partition.get("name", "Untitled")
            part_size = utilities.human_fmt(target_partition["size"])
            confirm_msg = (
                f"Are you sure you want to erase partition '{part_label}' ({part_name}, {part_size}) on '{disk['name']}'?\n"
                "All data on this partition will be lost, this cannot be undone.\n\n"
                f"Other partitions on '{disk['name']}' (including EFI) will remain untouched."
            )
        elif use_ocpbp:
            confirm_msg = (
                f"Are you sure you want to erase '{disk['name']}'?\nAll data will be lost, this cannot be undone.\n\n"
                f"Layout: EFI + OCLP-Installer ({layout['installer_size_arg']}) + OCPBP offline Recovery volume."
            )
        else:
            confirm_msg = f"Are you sure you want to erase '{disk['name']}'?\nAll data will be lost, this cannot be undone."

        answer = self._msgbox(
            confirm_msg,
            "Confirmation",
            wx.YES_NO | wx.NO_DEFAULT | wx.ICON_QUESTION,
        )
        if answer != wx.YES:
            return

        if target_partition_node:
            logging.info(f"Selected partition: {target_partition_node} on {disk['name']}")
        else:
            logging.info(f"Selected disk: {disk['name']}")

        step = wx.Panel(self)
        outer = wx.BoxSizer(wx.VERTICAL)
        header = gui_support.PageHeader(step, f"Creating Installer: {installer['Short Name']}")
        outer.Add(header, 0, wx.EXPAND)

        note1 = wx.StaticText(step, label="Creating macOS installers can take 30min+ on slower USB drives.", style=wx.ALIGN_CENTER_HORIZONTAL)
        note1.SetFont(gui_support.font_factory(11, wx.FONTWEIGHT_NORMAL))
        note1.SetForegroundColour(wx.Colour(128, 128, 128))
        outer.Add(note1, 0, wx.ALIGN_CENTER_HORIZONTAL | wx.TOP, 10)

        stage_label = wx.StaticText(step, label="Step 1 of 3: Preparing macOS Installer...", size=(580, -1), style=wx.ALIGN_CENTER_HORIZONTAL | wx.ST_NO_AUTORESIZE)
        stage_label.SetFont(gui_support.font_factory(14, wx.FONTWEIGHT_BOLD))
        outer.Add(stage_label, 0, wx.ALIGN_CENTER_HORIZONTAL | wx.TOP, 8)

        counter_label = wx.StaticText(step, label="Preparing temporary installer files...", size=(580, -1), style=wx.ALIGN_CENTER_HORIZONTAL | wx.ST_NO_AUTORESIZE)
        counter_label.SetFont(gui_support.font_factory(12, wx.FONTWEIGHT_NORMAL))
        outer.Add(counter_label, 0, wx.ALIGN_CENTER_HORIZONTAL | wx.TOP, 4)

        substatus_label = wx.StaticText(step, label="", size=(580, -1), style=wx.ALIGN_CENTER_HORIZONTAL | wx.ST_NO_AUTORESIZE)
        substatus_label.SetFont(gui_support.font_factory(11, wx.FONTWEIGHT_NORMAL))
        substatus_label.SetForegroundColour(wx.Colour(128, 128, 128))
        outer.Add(substatus_label, 0, wx.ALIGN_CENTER_HORIZONTAL | wx.TOP | wx.BOTTOM, 4)

        progress_bar = wx.Gauge(step, range=1000, size=(-1, 22), style=wx.GA_HORIZONTAL | wx.GA_SMOOTH)
        outer.Add(progress_bar, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 16)

        log_box = wx.TextCtrl(step, value="", style=wx.TE_READONLY | wx.TE_MULTILINE | wx.TE_RICH2)
        log_box.SetFont(gui_support.monospace_font_factory(11, wx.FONTWEIGHT_NORMAL))
        outer.Add(log_box, 1, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)

        cancel_btn = wx.Button(step, label=gui_strings.INSTALLER["cancel_after_step1"], size=(210, 30))
        cancel_btn.SetFont(gui_support.font_factory(12, wx.FONTWEIGHT_NORMAL))
        outer.Add(cancel_btn, 0, wx.ALIGN_CENTER_HORIZONTAL | wx.BOTTOM, 14)

        step.SetSizer(outer)
        self._set_step(step)

        log_queue: queue.Queue = queue.Queue()
        cancel_event = threading.Event()
        control_state = {
            "phase_step": 1,
            "cancel_after_step1": False,
            "active_download": None,
        }

        def _append_log(msg: str) -> None:
            text = (msg or "").strip()
            if text:
                log_queue.put(text)

        def _drain_logs() -> None:
            lines = []
            while True:
                try:
                    lines.append(log_queue.get_nowait())
                except queue.Empty:
                    break
            if not lines:
                return
            try:
                if bool(log_box) and not log_box.IsBeingDeleted():
                    log_box.AppendText("\n".join(lines) + "\n")
            except RuntimeError:
                pass

        def _on_cancel_click(event: wx.Event) -> None:
            if control_state["phase_step"] == 1:
                if control_state["cancel_after_step1"]:
                    return
                res = self._msgbox(
                    gui_strings.INSTALLER["cancel_step1_msg"],
                    gui_strings.INSTALLER["cancel_after_step1"],
                    wx.YES_NO | wx.NO_DEFAULT | wx.ICON_QUESTION,
                )
                if res == wx.YES:
                    control_state["cancel_after_step1"] = True
                    cancel_btn.SetLabel(gui_strings.INSTALLER["cancel_after_step1_pending"])
                    cancel_btn.Disable()
                    _append_log("Cancellation queued: will stop after Step 1 finishes.")
            else:
                if cancel_event.is_set():
                    return
                res = self._msgbox(
                    gui_strings.INSTALLER["cancel_step23_msg"],
                    gui_strings.NAV["cancel"],
                    wx.YES_NO | wx.NO_DEFAULT | wx.ICON_QUESTION,
                )
                if res == wx.YES:
                    cancel_event.set()
                    cancel_btn.SetLabel("Cancelling...")
                    cancel_btn.Disable()
                    _append_log("Cancelling operation...")
                    active_dl = control_state.get("active_download")
                    if active_dl is not None:
                        try:
                            active_dl.should_stop = True
                        except Exception:
                            pass

        cancel_btn.Bind(wx.EVT_BUTTON, _on_cancel_click)

        self.app.set_busy(True, "creating macOS installer")
        utilities.disable_sleep_while_running()
        progress_bar_animation = None
        pulsing = False

        def _set_pulse(enable: bool) -> None:
            nonlocal pulsing, progress_bar_animation
            if enable and not pulsing:
                progress_bar.SetRange(100)
                progress_bar_animation = gui_support.GaugePulseCallback(self.constants, progress_bar)
                progress_bar_animation.start_pulse()
                pulsing = True
            elif not enable and pulsing:
                if progress_bar_animation is not None:
                    progress_bar_animation.stop_pulse()
                    progress_bar_animation = None
                progress_bar.SetRange(1000)
                pulsing = False

        cancelled_by_user = False
        asset_state = {
            "stage": "Preparing Autopatching Assets...",
            "detail": "",
            "download": None,
            "copy_label": None,
            "copy_base_mb": 0.0,
            "copy_done": 0,
            "copy_total": 0,
            "copy_tracker": None,
            "log_fn": _append_log,
            "cancel_event": cancel_event,
            "failed": [],
        }

        try:
            _set_pulse(True)
            ver = installer.get("Version", "")
            ver_suffix = f" ({ver})" if ver else ""
            _append_log(f"Preparing {installer.get('Short Name', 'macOS Installer')}{ver_suffix} for {disk['name']}...")
            _drain_logs()
            if self._prepare_resources(installer["Path"], disk["identifier"], target_partition=target_partition_node) is False:
                _set_pulse(False)
                logging.error("Failed to prepare resources, cannot continue.")
                self._msgbox("Failed to prepare resources, cannot continue.", "Error", wx.OK | wx.ICON_ERROR)
                wx.CallAfter(self.app.go_home)
                return

            # Step 1: Flash macOS installer with measured app size, live createinstallmedia streaming,
            # and a 0.5s background iostat sampler (eliminating 100Hz main-thread subprocesses).
            _set_pulse(False)
            stage_label.SetLabel("Step 1 of 3: Flashing macOS Installer...")
            measured_bytes = macos_installer_handler.measure_installer_app_size(installer["Path"])
            total_installer_bytes = float(measured_bytes if measured_bytes > 0 else 16_000_000_000)
            _append_log(f"Measured installer size: {utilities.human_fmt(total_installer_bytes)}")

            root_disk = disk["identifier"].removeprefix("/dev/")
            installer_part = target_partition_node or (disk["identifier"] + "s2")
            initial_disk_mb = self._read_disk_mb(root_disk)
            self.result = False
            self.flash_error = None

            flash_state = {
                "disk_mb": initial_disk_mb,
                "phase": "Erasing and preparing USB drive...",
                "cim_pct": -1.0,
            }
            sampler_stop = threading.Event()

            def _sample_disk_io() -> None:
                while not sampler_stop.is_set():
                    flash_state["disk_mb"] = self._read_disk_mb(root_disk, flash_state["disk_mb"])
                    sampler_stop.wait(0.5)

            def _on_flash_line(line: str) -> None:
                _append_log(line)
                cim_pct, phase = utilities.parse_createinstallmedia_line(line)
                if phase:
                    flash_state["phase"] = phase
                if cim_pct is not None and cim_pct > flash_state["cim_pct"]:
                    flash_state["cim_pct"] = cim_pct

            def _flash() -> None:
                logging.info(f"Flashing {installer['Path']} to {installer_part}")
                self.result = self._flash_installer(on_line=_on_flash_line)

            sampler_thread = threading.Thread(target=_sample_disk_io, daemon=True)
            flash_thread = threading.Thread(target=_flash)
            sampler_thread.start()
            flash_thread.start()

            step1_tracker = utilities.ProgressTracker(total=total_installer_bytes, alpha=0.2, stall_threshold=8.0)
            last_counter = ""
            last_substatus = ""

            try:
                while flash_thread.is_alive():
                    _drain_logs()
                    written_bytes = max(0.0, (flash_state["disk_mb"] - initial_disk_mb) * 1_000_000.0)
                    effective_bytes = min(written_bytes, total_installer_bytes * 0.99)
                    if flash_state["cim_pct"] >= 0.0:
                        cim_bytes = (flash_state["cim_pct"] / 100.0) * total_installer_bytes
                        effective_bytes = max(effective_bytes, min(cim_bytes, total_installer_bytes * 0.99))

                    step1_tracker.update(effective_bytes)
                    pct = step1_tracker.percent()
                    speed = step1_tracker.speed()
                    eta = step1_tracker.eta_text()

                    progress_bar.SetValue(max(0, min(int(round(pct * 10)), 1000)))
                    counter_text = (
                        f"{pct:.1f}% — {utilities.human_fmt(effective_bytes)} / {utilities.human_fmt(total_installer_bytes)} "
                        f"({utilities.human_fmt(speed)}/s) — ETA: {eta}"
                    )
                    if counter_text != last_counter:
                        last_counter = counter_text
                        counter_label.SetLabel(counter_text)

                    sub_text = flash_state["phase"]
                    if step1_tracker.is_stalled():
                        sub_text = f"{sub_text} (waiting for USB write cache flush...)"
                    if sub_text != last_substatus:
                        last_substatus = sub_text
                        substatus_label.SetLabel(sub_text)

                    wx.Yield()
                    flash_thread.join(timeout=0.05)
            finally:
                sampler_stop.set()
                sampler_thread.join(timeout=1.0)
                _drain_logs()

            if self.result is False:
                logging.error("Failed to flash installer, cannot continue.")
                if self.flash_error:
                    output, error = self.flash_error
                    dlg = wx.MessageDialog(
                        self.app,
                        f"Failed to create macOS installer\n\nOutput: {output}\n\nError: {error}",
                        "Error",
                        wx.OK | wx.ICON_ERROR,
                    )
                    try:
                        dlg.ShowModal()
                    finally:
                        dlg.Destroy()
                wx.CallAfter(self.app.go_home)
                return

            progress_bar.SetValue(1000)
            counter_label.SetLabel(f"100.0% — {utilities.human_fmt(total_installer_bytes)} written")
            substatus_label.SetLabel("macOS installer flashed successfully.")
            _append_log("Step 1 complete: macOS installer flashed.")
            _drain_logs()

            # Suppress Spotlight indexing on the newly created installer volume during Steps 2 & 3
            mount_after_flash = utilities.grab_mount_point_from_disk(installer_part)
            if mount_after_flash:
                utilities.suppress_volume_spotlight(mount_after_flash)

            if control_state["cancel_after_step1"]:
                cancelled_by_user = True
                self._msgbox(
                    "Step 1 (flashing the macOS installer) finished, and Steps 2–3 were skipped as requested.",
                    gui_strings.INSTALLER["cancelled_title"],
                    wx.OK | wx.ICON_INFORMATION,
                )
                wx.CallAfter(self.app.go_home)
                return

            # Step 2: Download and copy AutoPkg-Assets / Metallib / KDK with determinate % and ETA
            control_state["phase_step"] = 2
            cancel_btn.SetLabel(gui_strings.NAV["cancel"])
            cancel_btn.Enable(True)

            asset_thread = threading.Thread(
                target=self._install_installer_pkg,
                args=(disk["identifier"], root_disk, asset_state, installer_part),
            )
            asset_thread.start()

            last_stage = ""
            last_detail = ""
            last_substatus = ""

            while asset_thread.is_alive():
                _drain_logs()
                if asset_state["stage"] != last_stage:
                    last_stage = asset_state["stage"]
                    stage_label.SetLabel(f"Step 2 of 3: {last_stage}")

                dl = asset_state["download"]
                control_state["active_download"] = dl
                sub_text = ""

                if dl is not None and dl.total_file_size > 0:
                    _set_pulse(False)
                    pct = max(0.0, min(dl.get_percent(), 100.0))
                    speed = dl.get_speed()
                    eta = utilities.seconds_to_readable_time(dl.get_time_remaining())
                    text = (
                        f"{asset_state['detail']}: {pct:.1f}% — "
                        f"{utilities.human_fmt(dl.downloaded_file_size)} / {utilities.human_fmt(dl.total_file_size)} "
                        f"({utilities.human_fmt(speed)}/s) — ETA: {eta}"
                    )
                    progress_bar.SetValue(max(0, min(int(round(pct * 10)), 1000)))
                elif dl is not None:
                    _set_pulse(True)
                    text = f"{asset_state['detail']}: {utilities.human_fmt(dl.downloaded_file_size)} ({utilities.human_fmt(dl.get_speed())}/s)"
                elif asset_state["copy_label"]:
                    copy_total = asset_state.get("copy_total") or 0
                    copy_done = asset_state.get("copy_done") or 0
                    copy_tracker = asset_state.get("copy_tracker")
                    if copy_total > 0 and copy_tracker is not None:
                        _set_pulse(False)
                        pct = copy_tracker.percent()
                        speed = copy_tracker.speed()
                        eta = copy_tracker.eta_text()
                        text = (
                            f"{asset_state['copy_label']}: {pct:.1f}% — "
                            f"{utilities.human_fmt(copy_done)} / {utilities.human_fmt(copy_total)} "
                            f"({utilities.human_fmt(speed)}/s) — ETA: {eta}"
                        )
                        progress_bar.SetValue(max(0, min(int(round(pct * 10)), 1000)))
                        if copy_tracker.is_stalled():
                            sub_text = "Waiting for USB flash commit..."
                    else:
                        _set_pulse(True)
                        text = f"{asset_state['copy_label']}..."
                else:
                    _set_pulse(True)
                    text = asset_state["detail"] or "Preparing..."

                if text != last_detail:
                    last_detail = text
                    counter_label.SetLabel(text)
                if sub_text != last_substatus:
                    last_substatus = sub_text
                    substatus_label.SetLabel(sub_text)

                wx.Yield()
                asset_thread.join(timeout=0.05)

            control_state["active_download"] = None
            _set_pulse(False)
            _drain_logs()

            if cancel_event.is_set():
                cancelled_by_user = True
                self._msgbox(
                    gui_strings.INSTALLER["cancelled_msg"],
                    gui_strings.INSTALLER["cancelled_title"],
                    wx.OK | wx.ICON_INFORMATION,
                )
                wx.CallAfter(self.app.go_home)
                return

            # Step 3: Validate the installer with live hdiutil -puppetstrings % + ETA + verbose log
            control_state["phase_step"] = 3
            stage_label.SetLabel("Step 3 of 3: Validating Installer Integrity...")
            counter_label.SetLabel("Verifying SharedSupport.dmg: 0.0% — ETA: Calculating...")
            substatus_label.SetLabel("Starting checksum verification...")
            progress_bar.SetRange(1000)
            progress_bar.SetValue(0)
            _append_log("Step 3: Verifying SharedSupport.dmg integrity...")
            _drain_logs()

            step3_tracker = utilities.ProgressTracker(total=100.0, alpha=0.25)
            val_state = {"percent": 0.0, "message": "Starting checksum verification..."}

            def _on_val_progress(pct: float) -> None:
                step3_tracker.update(pct)
                val_state["percent"] = pct

            def _on_val_message(msg: str) -> None:
                val_state["message"] = msg
                _append_log(msg)

            error_holder = {"error": "", "cancelled": False}

            def _run_validation() -> None:
                err = self._validate_installer_pkg(
                    disk["identifier"],
                    installer_partition=installer_part,
                    on_progress=_on_val_progress,
                    on_message=_on_val_message,
                    cancel_event=cancel_event,
                    use_current_thread=True,
                )
                error_holder["error"] = err
                error_holder["cancelled"] = cancel_event.is_set()

            val_thread = threading.Thread(target=_run_validation)
            val_thread.start()

            last_val_counter = ""
            last_val_msg = ""
            while val_thread.is_alive():
                _drain_logs()
                pct = val_state["percent"]
                eta = step3_tracker.eta_text()
                progress_bar.SetValue(max(0, min(int(round(pct * 10)), 1000)))
                val_text = f"Verifying SharedSupport.dmg: {pct:.1f}% — ETA: {eta}"
                if val_text != last_val_counter:
                    last_val_counter = val_text
                    counter_label.SetLabel(val_text)
                if val_state["message"] != last_val_msg:
                    last_val_msg = val_state["message"]
                    substatus_label.SetLabel(last_val_msg)
                wx.Yield()
                val_thread.join(timeout=0.05)

            _drain_logs()

            if error_holder["cancelled"] or cancel_event.is_set():
                cancelled_by_user = True
                self._msgbox(
                    gui_strings.INSTALLER["cancelled_msg"],
                    gui_strings.INSTALLER["cancelled_title"],
                    wx.OK | wx.ICON_INFORMATION,
                )
                wx.CallAfter(self.app.go_home)
                return

            error_message = error_holder["error"]
            if error_message != "":
                progress_bar.SetValue(0)
                self._msgbox(
                    f"Failed to validate installer, cannot continue.\nThis can generally happen due to a faulty USB drive.\n\n{error_message}",
                    "Corrupted Installer!",
                    wx.OK | wx.ICON_ERROR,
                )
                wx.CallAfter(self.app.go_home)
                return

            progress_bar.SetValue(1000)
            counter_label.SetLabel("100.0% — Installer verified")
            substatus_label.SetLabel("SharedSupport.dmg checksum is VALID.")
            cancel_btn.Disable()

            if asset_state["failed"]:
                summary = "\n".join(f"- {name}: {reason}" for name, reason in asset_state["failed"])
                self._msgbox(
                    "The macOS installer was created, however the following autopatching / support asset(s) could not be installed onto the USB drive:\n\n"
                    f"{summary}\n\n"
                    "Autopatching after macOS installation may not work without an active internet connection or manual package installation.",
                    "Autopatching Assets Incomplete",
                    wx.OK | wx.ICON_WARNING,
                )
        finally:
            _set_pulse(False)
            self.app.set_busy(False)
            utilities.enable_sleep_after_running()

        if cancelled_by_user:
            return

        if gui_support.CheckProperties(self.constants).host_can_build() is False:
            self._msgbox(
                "Installer created successfully! To install OpenCore to this USB, change Target Model in Settings.",
                "Successfully created the macOS installer!",
                wx.OK | wx.ICON_INFORMATION,
            )
            wx.CallAfter(self.app.go_home)
            return

        answer = self._msgbox(
            "Installer created successfully! Would you like to continue and build/install OpenCore to this disk?",
            "Successfully created the macOS installer!",
            wx.YES_NO | wx.ICON_QUESTION,
        )
        if answer == wx.YES:
            if self.build_ocpbp_usb:
                self.constants.ocpbp_usb_efi_enforce = True
            wx.CallAfter(self.app.navigate, "build")
        else:
            wx.CallAfter(self.app.go_home)

    def _prepare_resources(self, installer_path: str, disk: str, target_partition: str = None) -> bool:
        script_dir = self.constants.payload_path
        if Path(script_dir).exists() and not os.access(script_dir, os.W_OK):
            script_dir = self.constants.staging_path
            script_dir.mkdir(parents=True, exist_ok=True)
        self._installer_script_path = Path(script_dir) / "Installer.sh"

        def _prep():
            if target_partition:
                self.prepare_result = macos_installer_handler.InstallerCreation().generate_installer_creation_script(
                    script_dir,
                    installer_path,
                    disk,
                    target_partition=target_partition,
                )
            elif self.build_ocpbp_usb:
                size_arg = (self.selected_ocpbp_layout or {}).get("installer_size_arg")
                self.prepare_result = macos_installer_handler.InstallerCreation().generate_installer_creation_script(
                    script_dir,
                    installer_path,
                    disk,
                    ocpbp_enabled=True,
                    installer_partition_size=size_arg,
                )
            else:
                self.prepare_result = macos_installer_handler.InstallerCreation().generate_installer_creation_script(
                    script_dir, installer_path, disk
                )

        thread = threading.Thread(target=_prep)
        thread.start()
        gui_support.wait_for_thread(thread)
        return self.prepare_result

    def _flash_installer(self, on_line=None) -> bool:
        logging.info("Creating macOS installer")
        script_path = getattr(self, "_installer_script_path", None) or self.constants.installer_sh_path
        with open(script_path, "r") as f:
            logging.info(f"installer.sh contents:\n{f.read()}")

        if on_line is not None:
            result = subprocess_wrapper.run_as_root_streaming(["/bin/sh", str(script_path)], on_line=on_line)
        else:
            result = subprocess_wrapper.run_as_root(["/bin/sh", str(script_path)], capture_output=True, text=True)
        output = result.stdout or ""
        error = result.stderr or ""

        if "Install media now available at" not in output:
            logging.info("Failed to create macOS installer")
            self.flash_error = (output, error)
            return False

        logging.info("Successfully created macOS installer")
        return True

    def _resolve_ocpbp_mount_point(self, ocpbp_partition: str) -> str:
        mount_path = utilities.grab_mount_point_from_disk(ocpbp_partition)
        if mount_path and Path(mount_path).exists():
            return mount_path

        mount_res = subprocess.run(
            ["/usr/sbin/diskutil", "mount", ocpbp_partition],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        if mount_res.returncode != 0:
            subprocess_wrapper.log(mount_res)
            return ""

        mount_path = utilities.grab_mount_point_from_disk(ocpbp_partition)
        return mount_path if mount_path and Path(mount_path).exists() else ""

    @staticmethod
    def _log_asset(asset_state: dict, message: str) -> None:
        fn = asset_state.get("log_fn")
        if fn is not None:
            fn(message)

    def _copy_asset_to_usb(
        self,
        src: Path,
        dst: Path,
        label: str,
        asset_state: dict,
    ) -> bool:
        cancel_event = asset_state.get("cancel_event")
        total_size = src.stat().st_size if src.is_file() else 0
        tracker = utilities.ProgressTracker(total=float(total_size), alpha=0.25)
        asset_state["detail"] = ""
        asset_state["copy_done"] = 0
        asset_state["copy_total"] = total_size
        asset_state["copy_tracker"] = tracker
        asset_state["copy_label"] = label
        self._log_asset(asset_state, f"{label} ({utilities.human_fmt(total_size)})...")

        def _on_copy_progress(done: int, total: int) -> None:
            asset_state["copy_done"] = done
            asset_state["copy_total"] = total
            tracker.update(float(done), total=float(total))

        try:
            ok = utilities.copy_file_with_progress(
                src,
                dst,
                unbuffered=True,
                on_progress=_on_copy_progress,
                cancel_event=cancel_event,
            )
            return ok
        finally:
            asset_state["copy_label"] = None
            asset_state["copy_tracker"] = None
            asset_state["copy_done"] = 0
            asset_state["copy_total"] = 0

    def _auto_package_handler(self, download_dir: Path, root_disk: str, asset_state: dict) -> None:
        cancel_event = asset_state.get("cancel_event")
        if cancel_event is not None and cancel_event.is_set():
            return

        asset_state.update(stage="Installing AutoPkg-Assets.pkg...", detail="Resolving download link", download=None, copy_label=None)
        self._log_asset(asset_state, "Resolving AutoPkg-Assets.pkg download URL...")

        prefer_ocpbp = bool(self.build_ocpbp_usb or self._is_ocpbp_ui_enabled())
        link = updates.resolve_autopkg_assets_url(self.constants, prefer_ocpbp=prefer_ocpbp)

        if link is None:
            reason = "Release, nightly, and GitHub API asset URLs are unreachable"
            logging.warning(f"Failed to retrieve AutoPkg-Assets.pkg: {reason}")
            self._log_asset(asset_state, f"Warning: {reason}")
            asset_state["failed"].append(("AutoPkg-Assets.pkg", reason))
            return

        staging_dir = self.constants.staging_path
        staging_dir.mkdir(parents=True, exist_ok=True)
        staged_zip = staging_dir / "AutoPkg-Assets.pkg.zip"
        staged_pkg = staging_dir / "AutoPkg-Assets.pkg"
        staged_ocpbp_pkg = staging_dir / "AutoPkg-Assets-OCPBP.pkg"
        download_target = staged_zip if link.endswith(".zip") else staged_pkg

        self._log_asset(asset_state, f"Downloading AutoPkg-Assets.pkg from {link}")
        autopkg_download = network_handler.DownloadObject(link, download_target)
        asset_state["detail"] = "Downloading AutoPkg-Assets.pkg"
        asset_state["download"] = autopkg_download
        autopkg_download.download(spawn_thread=False)
        asset_state["download"] = None

        if cancel_event is not None and cancel_event.is_set():
            staged_zip.unlink(missing_ok=True)
            staged_pkg.unlink(missing_ok=True)
            return

        if autopkg_download.download_complete is False:
            reason = autopkg_download.error_msg or "Download failed"
            logging.warning(f"Failed to download AutoPkg-Assets.pkg: {reason}")
            self._log_asset(asset_state, f"Failed to download AutoPkg-Assets.pkg: {reason}")
            asset_state["failed"].append(("AutoPkg-Assets.pkg", reason))
            return

        if str(download_target).endswith(".zip"):
            asset_state["detail"] = "Extracting AutoPkg-Assets.pkg..."
            self._log_asset(asset_state, "Extracting AutoPkg-Assets.pkg archive...")
            staged_pkg.unlink(missing_ok=True)
            staged_ocpbp_pkg.unlink(missing_ok=True)
            unzip = subprocess.run(
                ["/usr/bin/ditto", "-V", "-x", "-k", "--sequesterRsrc", "--rsrc", str(staged_zip), str(staging_dir)],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )
            staged_zip.unlink(missing_ok=True)
            if unzip.returncode == 0 and staged_ocpbp_pkg.exists() and not staged_pkg.exists():
                staged_ocpbp_pkg.rename(staged_pkg)
            if unzip.returncode != 0 or not staged_pkg.exists():
                reason = "Failed to extract AutoPkg-Assets archive"
                logging.warning(reason)
                self._log_asset(asset_state, reason)
                asset_state["failed"].append(("AutoPkg-Assets.pkg", reason))
                return

        if not staged_pkg.exists():
            asset_state["failed"].append(("AutoPkg-Assets.pkg", "Downloaded package missing"))
            return

        try:
            copied = self._copy_asset_to_usb(
                staged_pkg,
                Path(download_dir) / "AutoPkg-Assets.pkg",
                "Copying AutoPkg-Assets.pkg",
                asset_state,
            )
            if not copied and not (cancel_event is not None and cancel_event.is_set()):
                asset_state["failed"].append(("AutoPkg-Assets.pkg", "Failed to copy package onto USB installer"))
            elif copied:
                self._log_asset(asset_state, "AutoPkg-Assets.pkg installed onto USB drive.")
        except Exception as e:
            logging.warning(f"Failed to copy AutoPkg-Assets.pkg onto USB installer: {e}")
            asset_state["failed"].append(("AutoPkg-Assets.pkg", "Failed to copy package onto USB installer"))
        finally:
            staged_pkg.unlink(missing_ok=True)

    def _install_installer_pkg(self, disk: str, root_disk: str, asset_state: dict, installer_partition: str = None) -> None:
        logging.info("Installing Root Patcher assets to drive")
        installer_part = installer_partition or (disk + "s2")
        ocpbp_part = disk + "s3"
        cancel_event = asset_state.get("cancel_event")

        try:
            path = utilities.grab_mount_point_from_disk(installer_part)
            sysver_path = Path(path) / "System/Library/CoreServices/SystemVersion.plist" if path else None
            if not path or not sysver_path.exists():
                asset_state["failed"].append(("Autopatching Assets", "Could not locate mounted macOS installer volume"))
                return

            with sysver_path.open("rb") as sysver_file:
                os_version = plistlib.load(sysver_file)
            kernel_version = os_data.os_conversion.os_to_kernel(os_version["ProductVersion"])
            if int(kernel_version) < os_data.os_data.big_sur:
                logging.info("Installer unsupported, requires Big Sur or newer")
                return

            if self.build_ocpbp_usb:
                ocpbp_mount = self._resolve_ocpbp_mount_point(ocpbp_part)
                if not ocpbp_mount:
                    reason = f"Failed to locate OCPBP partition mount point for {ocpbp_part}"
                    logging.error(reason)
                    asset_state["failed"].append(("OCPBP Recovery Volume", reason))
                    return

                ocpbp_dir = Path(ocpbp_mount)
                self._auto_package_handler(ocpbp_dir, root_disk, asset_state)
                if cancel_event is not None and cancel_event.is_set():
                    return

                asset_state.update(
                    stage="Populating OCPBP Recovery volume...",
                    detail="",
                    download=None,
                    copy_base_mb=self._read_disk_mb(root_disk),
                    copy_label="Copying OCPBP runtime and offline payloads",
                    copy_done=0,
                    copy_total=0,
                    copy_tracker=None,
                )
                self._log_asset(asset_state, f"Populating companion OCPBP Recovery volume at {ocpbp_mount}...")
                logging.info(f"Populating companion OCPBP Recovery volume at {ocpbp_mount}")
                target_model = self.constants.custom_model or self.constants.computer.real_model
                macos_installer_handler.InstallerCreation().populate_ocpbp_volume(
                    self.constants,
                    ocpbp_dir,
                    installer_os_version=os_version["ProductVersion"],
                    installer_build=os_version["ProductBuildVersion"],
                    target_model=target_model,
                )
                asset_state["copy_label"] = None

                if cancel_event is not None and cancel_event.is_set():
                    return
                if int(kernel_version) >= os_data.os_data.sequoia:
                    self._chainload_metallib(os_version["ProductBuildVersion"], os_version["ProductVersion"], ocpbp_dir, root_disk, asset_state)
                if cancel_event is not None and cancel_event.is_set():
                    return
                if int(kernel_version) >= os_data.os_data.ventura:
                    self._kdk_chainload(os_version["ProductBuildVersion"], os_version["ProductVersion"], ocpbp_dir, root_disk, asset_state)
                return

            packages_dir = Path(path) / "Library" / "Packages"
            subprocess.run(["/bin/mkdir", "-p", str(packages_dir)])

            self._auto_package_handler(packages_dir, root_disk, asset_state)
            if cancel_event is not None and cancel_event.is_set():
                return
            if int(kernel_version) >= os_data.os_data.sequoia:
                self._chainload_metallib(os_version["ProductBuildVersion"], os_version["ProductVersion"], packages_dir, root_disk, asset_state)
            if cancel_event is not None and cancel_event.is_set():
                return
            if int(kernel_version) >= os_data.os_data.ventura:
                self._kdk_chainload(os_version["ProductBuildVersion"], os_version["ProductVersion"], packages_dir, root_disk, asset_state)
        except Exception as e:
            logging.error(f"Unexpected error installing assets to drive: {e}")
            asset_state["download"] = None
            asset_state["copy_label"] = None
            asset_state["copy_tracker"] = None
            asset_state["failed"].append(("Autopatching Assets", str(e)))

    def _kdk_chainload(self, build: str, version: str, download_dir: Path, root_disk: str, asset_state: dict) -> None:
        cancel_event = asset_state.get("cancel_event")
        if cancel_event is not None and cancel_event.is_set():
            return

        asset_state.update(stage="Installing Kernel Debug Kit...", detail="Checking KDK catalog", download=None, copy_label=None)
        self._log_asset(asset_state, f"Checking Kernel Debug Kit catalog for {version} ({build})...")

        kdk_pkg_path = Path(download_dir) / "KDK.pkg"
        usb_kdk_dmg_path = Path(download_dir) / "KDK.dmg"
        usb_kdk_dmg_path.unlink(missing_ok=True)
        kdk_pkg_path.unlink(missing_ok=True)

        logging.info(f"Initiating KDK download (Build: {build}, Version: {version})")
        kdk_obj = kdk_handler.KernelDebugKitObject(self.constants, build, version, ignore_installed=True)
        if kdk_obj.success is False:
            reason = kdk_obj.error_msg or "Unable to resolve matching KDK"
            logging.info(f"Failed to retrieve KDK: {reason}")
            self._log_asset(asset_state, f"Failed to retrieve KDK: {reason}")
            asset_state["failed"].append(("Kernel Debug Kit (KDK)", reason))
            return

        expected_size = int(getattr(kdk_obj, "kdk_url_expected_size", 0) or 0)
        usb_space = utilities.get_free_space(download_dir)
        if expected_size > 0 and usb_space < expected_size:
            reason = "Not enough free disk space on USB installer for KDK"
            logging.info(reason)
            self._log_asset(asset_state, reason)
            asset_state["failed"].append(("Kernel Debug Kit (KDK)", reason))
            return

        # Prefer staging KDK.dmg on fast local APFS temp storage instead of writing + mounting + reading
        # from the slow USB drive simultaneously.
        staging_dir = self.constants.staging_path
        staging_dir.mkdir(parents=True, exist_ok=True)
        local_space = utilities.get_free_space(staging_dir)
        if local_space >= expected_size + 512_000_000:
            kdk_dmg_path = staging_dir / "KDK.dmg"
            self._log_asset(asset_state, f"Staging KDK.dmg locally on APFS ({kdk_obj.kdk_url_build}) for faster USB copy.")
        elif usb_space >= expected_size * 2:
            kdk_dmg_path = usb_kdk_dmg_path
        else:
            kdk_dmg_path = self.constants.kdk_download_path

        kdk_dmg_path.unlink(missing_ok=True)

        kdk_download_obj = kdk_obj.retrieve_download(override_path=kdk_dmg_path)
        if kdk_download_obj is None:
            reason = kdk_obj.error_msg or "Unable to create KDK download"
            logging.info(f"Failed to retrieve KDK: {reason}")
            asset_state["failed"].append(("Kernel Debug Kit (KDK)", reason))
            return

        asset_state["detail"] = "Downloading KDK.dmg"
        asset_state["download"] = kdk_download_obj
        kdk_download_obj.download(spawn_thread=False)
        asset_state["download"] = None

        if cancel_event is not None and cancel_event.is_set():
            kdk_dmg_path.unlink(missing_ok=True)
            return

        if kdk_download_obj.download_complete is False:
            reason = kdk_download_obj.error_msg or "Download failed"
            logging.info(f"Failed to download KDK: {reason}")
            self._log_asset(asset_state, f"Failed to download KDK: {reason}")
            asset_state["failed"].append(("Kernel Debug Kit (KDK)", reason))
            return

        if not kdk_dmg_path.exists():
            asset_state["failed"].append(("Kernel Debug Kit (KDK)", "Downloaded KDK image missing"))
            return

        try:
            with tempfile.TemporaryDirectory() as mount_point:
                asset_state["detail"] = "Mounting KDK.dmg..."
                self._log_asset(asset_state, "Mounting KDK.dmg...")
                result = subprocess.run(
                    ["/usr/bin/hdiutil", "attach", "-noverify", str(kdk_dmg_path), "-mountpoint", mount_point, "-nobrowse"],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                )
                if result.returncode != 0:
                    subprocess_wrapper.log(result)
                    asset_state["failed"].append(("Kernel Debug Kit (KDK)", "Failed to mount KDK disk image"))
                    return

                copy_ok = False
                try:
                    src_pkg = Path(mount_point) / "KernelDebugKit.pkg"
                    if not src_pkg.is_file():
                        asset_state["failed"].append(("Kernel Debug Kit (KDK)", "KernelDebugKit.pkg missing inside KDK image"))
                        return
                    copy_ok = self._copy_asset_to_usb(
                        src_pkg,
                        kdk_pkg_path,
                        "Copying KernelDebugKit.pkg",
                        asset_state,
                    )
                except Exception as e:
                    logging.error(f"Error copying KernelDebugKit.pkg: {e}")
                    copy_ok = False
                finally:
                    asset_state["detail"] = "Unmounting KDK.dmg..."
                    self._log_asset(asset_state, "Unmounting KDK.dmg...")
                    detach_res = subprocess.run(["/usr/bin/hdiutil", "detach", mount_point], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
                    if detach_res.returncode != 0:
                        detach_res = subprocess.run(["/usr/bin/hdiutil", "detach", mount_point, "-force"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
                        if detach_res.returncode != 0:
                            subprocess_wrapper.log(detach_res)

                if not copy_ok and not (cancel_event is not None and cancel_event.is_set()):
                    asset_state["failed"].append(("Kernel Debug Kit (KDK)", "Failed to copy KernelDebugKit.pkg onto USB installer"))
                elif copy_ok:
                    self._log_asset(asset_state, "KernelDebugKit.pkg copied onto USB drive.")
        finally:
            kdk_dmg_path.unlink(missing_ok=True)

    def _chainload_metallib(self, build: str, version: str, download_dir: Path, root_disk: str, asset_state: dict) -> None:
        cancel_event = asset_state.get("cancel_event")
        if cancel_event is not None and cancel_event.is_set():
            return

        asset_state.update(stage="Installing MetallibSupportPkg...", detail="Checking Metallib catalog", download=None, copy_label=None)
        self._log_asset(asset_state, f"Checking MetallibSupportPkg catalog for {version} ({build})...")

        metallib_pkg_path = Path(download_dir) / "MetallibSupportPkg.pkg"
        metallib_pkg_path.unlink(missing_ok=True)

        logging.info(f"Initiating Metallib download (Build: {build}, Version: {version})")
        metallib_obj = metallib_handler.MetalLibraryObject(self.constants, build, version, ignore_installed=True)
        if metallib_obj.success is False:
            reason = metallib_obj.error_msg or "Unable to resolve matching Metallib"
            logging.info(f"Failed to retrieve Metallib: {reason}")
            self._log_asset(asset_state, f"Failed to retrieve Metallib: {reason}")
            asset_state["failed"].append(("MetallibSupportPkg.pkg", reason))
            return

        if utilities.get_free_space(download_dir) < 100 * 1024 * 1024:
            reason = "Not enough disk space on USB installer to download MetallibSupportPkg"
            logging.info(reason)
            asset_state["failed"].append(("MetallibSupportPkg.pkg", reason))
            return

        staging_dir = self.constants.staging_path
        staging_dir.mkdir(parents=True, exist_ok=True)
        use_local_stage = utilities.get_free_space(staging_dir) >= 256 * 1024 * 1024
        download_target = (staging_dir / "MetallibSupportPkg.pkg") if use_local_stage else metallib_pkg_path
        download_target.unlink(missing_ok=True)

        metallib_download_obj = metallib_obj.retrieve_download(override_path=download_target)
        if metallib_download_obj is None:
            reason = metallib_obj.error_msg or "Unable to create Metallib download"
            logging.info(f"Failed to retrieve Metallib: {reason}")
            asset_state["failed"].append(("MetallibSupportPkg.pkg", reason))
            return

        asset_state["detail"] = "Downloading MetallibSupportPkg.pkg"
        asset_state["download"] = metallib_download_obj
        metallib_download_obj.download(spawn_thread=False)
        asset_state["download"] = None

        if cancel_event is not None and cancel_event.is_set():
            download_target.unlink(missing_ok=True)
            return

        if metallib_download_obj.download_complete is False:
            reason = metallib_download_obj.error_msg or "Download failed"
            logging.info(f"Failed to download Metallib: {reason}")
            asset_state["failed"].append(("MetallibSupportPkg.pkg", reason))
            return

        if not download_target.exists():
            asset_state["failed"].append(("MetallibSupportPkg.pkg", "Downloaded package missing"))
            return

        if use_local_stage:
            try:
                copied = self._copy_asset_to_usb(
                    download_target,
                    metallib_pkg_path,
                    "Copying MetallibSupportPkg.pkg",
                    asset_state,
                )
                if not copied and not (cancel_event is not None and cancel_event.is_set()):
                    asset_state["failed"].append(("MetallibSupportPkg.pkg", "Failed to copy MetallibSupportPkg.pkg onto USB installer"))
                elif copied:
                    self._log_asset(asset_state, "MetallibSupportPkg.pkg installed onto USB drive.")
            except Exception as e:
                logging.error(f"Error copying MetallibSupportPkg.pkg: {e}")
                asset_state["failed"].append(("MetallibSupportPkg.pkg", "Failed to copy MetallibSupportPkg.pkg onto USB installer"))
            finally:
                download_target.unlink(missing_ok=True)
        else:
            self._log_asset(asset_state, "MetallibSupportPkg.pkg installed onto USB drive.")

    def _validate_installer_pkg(
        self,
        disk: str,
        installer_partition: str = None,
        on_progress=None,
        on_message=None,
        cancel_event=None,
        use_current_thread: bool = False,
    ) -> str:
        logging.info("Validating installer pkg")
        error_message = ""
        target_part = installer_partition or (disk + "s2")

        def _integrity_check():
            nonlocal error_message
            mount_point = utilities.grab_mount_point_from_disk(target_part)
            if not mount_point:
                logging.error(f"Failed to resolve mount point for {target_part}")
                error_message = f"Failed to resolve mount point for {target_part}"
                return
            dmg_path = None
            for folder in Path(mount_point).glob("*.app"):
                if folder.is_dir():
                    dmg_path = folder / "Contents" / "SharedSupport" / "SharedSupport.dmg"
                    break

            if dmg_path is None or not Path(dmg_path).exists():
                logging.error(f"Failed to find {dmg_path}")
                error_message = f"Failed to find {dmg_path}"
                return

            returncode, combined_output, cancelled = utilities.hdiutil_verify_with_progress(
                dmg_path,
                on_progress=on_progress,
                on_message=on_message,
                cancel_event=cancel_event,
            )
            if cancelled:
                return
            if returncode != 0:
                if combined_output:
                    logging.error(combined_output)
                    error_message = combined_output
                else:
                    error_message = f"hdiutil verify failed with exit code {returncode}"

        if use_current_thread:
            _integrity_check()
        else:
            thread = threading.Thread(target=_integrity_check)
            thread.start()
            gui_support.wait_for_thread(thread)

        if error_message == "" and not (cancel_event is not None and cancel_event.is_set()):
            logging.info("Installer pkg validated")
        return error_message