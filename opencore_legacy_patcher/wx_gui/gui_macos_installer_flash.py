"""
gui_macos_installer_flash.py: In-window macOS Installer Flash Panel
"""

import wx
import logging
import plistlib
import tempfile
import threading
import subprocess
import webbrowser

from pathlib import Path

from .. import constants
from ..datasets import model_array, os_data
from ..volume import generate_copy_arguments
from ..wx_gui import gui_support, gui_strings
from ..support import (
    macos_installer_handler,
    utilities,
    network_handler,
    kdk_handler,
    metallib_handler,
    subprocess_wrapper,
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

    def on_select(self, installer: dict, skip_fusion_warning: bool = False) -> None:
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
        rescan_btn.Bind(wx.EVT_BUTTON, lambda event: self.on_select(installer, skip_fusion_warning=True))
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
                fallback = wx.MessageBox(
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
                wx.MessageBox(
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

        answer = wx.MessageBox(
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
        outer.AddStretchSpacer(1)

        note1 = wx.StaticText(step, label="Creating macOS installers can take 30min+ on slower USB drives.", style=wx.ALIGN_CENTER_HORIZONTAL)
        note1.SetFont(gui_support.font_factory(12, wx.FONTWEIGHT_NORMAL))
        note1.SetForegroundColour(wx.Colour(128, 128, 128))
        outer.Add(note1, 0, wx.ALIGN_CENTER_HORIZONTAL | wx.BOTTOM, 18)

        stage_label = wx.StaticText(step, label="Step 1 of 3: Flashing macOS Installer...", size=(540, -1), style=wx.ALIGN_CENTER_HORIZONTAL | wx.ST_NO_AUTORESIZE)
        stage_label.SetFont(gui_support.font_factory(14, wx.FONTWEIGHT_BOLD))
        outer.Add(stage_label, 0, wx.ALIGN_CENTER_HORIZONTAL | wx.BOTTOM, 8)

        counter_label = wx.StaticText(step, label="Installer Written: 0.00 MB", size=(540, -1), style=wx.ALIGN_CENTER_HORIZONTAL | wx.ST_NO_AUTORESIZE)
        counter_label.SetFont(gui_support.font_factory(13, wx.FONTWEIGHT_NORMAL))
        outer.Add(counter_label, 0, wx.ALIGN_CENTER_HORIZONTAL | wx.BOTTOM, 12)

        progress_bar = wx.Gauge(step, range=100, size=(380, 24))
        outer.Add(progress_bar, 0, wx.ALIGN_CENTER_HORIZONTAL)
        outer.AddStretchSpacer(2)

        step.SetSizer(outer)
        self._set_step(step)

        self.app.set_busy(True, "creating macOS installer")
        utilities.disable_sleep_while_running()
        try:
            if self._prepare_resources(installer["Path"], disk["identifier"], target_partition=target_partition_node) is False:
                logging.error("Failed to prepare resources, cannot continue.")
                wx.MessageBox("Failed to prepare resources, cannot continue.", "Error", wx.OK | wx.ICON_ERROR)
                self.app.go_home()
                return

            progress_bar_animation = None

            # Step 1: Flash macOS installer only (separate from AutoPkg/KDK/Metallib bytes)
            estimated_installer_size = 16000
            progress_bar.SetRange(estimated_installer_size)

            root_disk = disk["identifier"].removeprefix("/dev/")
            installer_part = target_partition_node or (disk["identifier"] + "s2")
            initial_bytes_written = self._read_disk_mb(root_disk)
            self.result = False
            self.flash_error = None

            def _flash():
                logging.info(f"Flashing {installer['Path']} to {installer_part}")
                self.result = self._flash_installer()

            thread = threading.Thread(target=_flash)
            thread.start()

            while thread.is_alive():
                bytes_written = max(0.0, self._read_disk_mb(root_disk, initial_bytes_written) - initial_bytes_written)
                counter_label.SetLabel(f"Installer Written: {bytes_written:.2f} MB")
                progress_bar.SetValue(min(int(bytes_written), estimated_installer_size))

                wx.Yield()
                thread.join(timeout=self.constants.thread_sleep_interval)

            if self.result is False:
                logging.error("Failed to flash installer, cannot continue.")
                if self.flash_error:
                    output, error = self.flash_error
                    wx.MessageDialog(self.app, f"Failed to create macOS installer\n\nOutput: {output}\n\nError: {error}", "Error", wx.OK | wx.ICON_ERROR).ShowModal()
                self.app.go_home()
                return

            # Step 2: Download and copy AutoPkg-Assets / Metallib / KDK with separate progress & counters
            asset_state = {
                "stage": "Preparing Autopatching Assets...",
                "detail": "",
                "download": None,
                "copy_label": None,
                "copy_base_mb": 0.0,
                "failed": [],
            }

            asset_thread = threading.Thread(
                target=self._install_installer_pkg,
                args=(disk["identifier"], root_disk, asset_state, installer_part),
            )
            asset_thread.start()

            pulsing = False
            last_stage = ""
            last_detail = ""

            def _set_pulse(enable: bool) -> None:
                nonlocal pulsing, progress_bar_animation
                if enable and not pulsing:
                    progress_bar.SetRange(100)
                    progress_bar_animation = gui_support.GaugePulseCallback(self.constants, progress_bar)
                    progress_bar_animation.start_pulse()
                    pulsing = True
                elif not enable and pulsing:
                    progress_bar_animation.stop_pulse()
                    progress_bar.SetRange(100)
                    pulsing = False

            while asset_thread.is_alive():
                if asset_state["stage"] != last_stage:
                    last_stage = asset_state["stage"]
                    stage_label.SetLabel(f"Step 2 of 3: {last_stage}")

                dl = asset_state["download"]
                if dl is not None and dl.total_file_size > 0:
                    _set_pulse(False)
                    pct = min(int(dl.downloaded_file_size / dl.total_file_size * 100), 100)
                    text = f"{asset_state['detail']}: {utilities.human_fmt(dl.downloaded_file_size)} / {utilities.human_fmt(dl.total_file_size)} ({pct}%)"
                    progress_bar.SetValue(pct)
                elif dl is not None:
                    _set_pulse(True)
                    text = f"{asset_state['detail']}: {utilities.human_fmt(dl.downloaded_file_size)}"
                elif asset_state["copy_label"]:
                    _set_pulse(True)
                    asset_mb = max(0.0, self._read_disk_mb(root_disk, asset_state["copy_base_mb"]) - asset_state["copy_base_mb"])
                    text = f"{asset_state['copy_label']}: {asset_mb:.2f} MB written"
                else:
                    _set_pulse(True)
                    text = asset_state["detail"] or "Preparing..."

                if text != last_detail:
                    last_detail = text
                    counter_label.SetLabel(text)

                wx.Yield()
                asset_thread.join(timeout=self.constants.thread_sleep_interval)

            _set_pulse(False)

            # Step 3: Validate the installer
            stage_label.SetLabel("Step 3 of 3: Validating Installer Integrity...")
            counter_label.SetLabel("Verifying SharedSupport.dmg...")
            progress_bar.SetRange(100)
            progress_bar_animation = gui_support.GaugePulseCallback(self.constants, progress_bar)
            progress_bar_animation.start_pulse()

            error_message = self._validate_installer_pkg(disk["identifier"], installer_partition=installer_part)
            progress_bar_animation.stop_pulse()

            if error_message != "":
                progress_bar.SetValue(0)
                wx.MessageBox(
                    f"Failed to validate installer, cannot continue.\nThis can generally happen due to a faulty USB drive.\n\n{error_message}",
                    "Corrupted Installer!",
                    wx.OK | wx.ICON_ERROR,
                )
                self.app.go_home()
                return

            progress_bar.SetValue(100)

            if asset_state["failed"]:
                summary = "\n".join(f"- {name}: {reason}" for name, reason in asset_state["failed"])
                wx.MessageBox(
                    "The macOS installer was created, however the following autopatching / support asset(s) could not be installed onto the USB drive:\n\n"
                    f"{summary}\n\n"
                    "Autopatching after macOS installation may not work without an active internet connection or manual package installation.",
                    "Autopatching Assets Incomplete",
                    wx.OK | wx.ICON_WARNING,
                )
        finally:
            self.app.set_busy(False)
            utilities.enable_sleep_after_running()

        if gui_support.CheckProperties(self.constants).host_can_build() is False:
            wx.MessageBox(
                "Installer created successfully! To install OpenCore to this USB, change Target Model in Settings.",
                "Successfully created the macOS installer!",
                wx.OK | wx.ICON_INFORMATION,
            )
            self.app.go_home()
            return

        answer = wx.MessageBox(
            "Installer created successfully! Would you like to continue and build/install OpenCore to this disk?",
            "Successfully created the macOS installer!",
            wx.YES_NO | wx.ICON_QUESTION,
        )
        if answer == wx.YES:
            if self.build_ocpbp_usb:
                self.constants.ocpbp_usb_efi_enforce = True
            self.app.navigate("build")
        else:
            self.app.go_home()

    def _prepare_resources(self, installer_path: str, disk: str, target_partition: str = None) -> bool:
        def _prep():
            if target_partition:
                self.prepare_result = macos_installer_handler.InstallerCreation().generate_installer_creation_script(
                    self.constants.payload_path,
                    installer_path,
                    disk,
                    target_partition=target_partition,
                )
            elif self.build_ocpbp_usb:
                size_arg = (self.selected_ocpbp_layout or {}).get("installer_size_arg")
                self.prepare_result = macos_installer_handler.InstallerCreation().generate_installer_creation_script(
                    self.constants.payload_path,
                    installer_path,
                    disk,
                    ocpbp_enabled=True,
                    installer_partition_size=size_arg,
                )
            else:
                self.prepare_result = macos_installer_handler.InstallerCreation().generate_installer_creation_script(
                    self.constants.payload_path, installer_path, disk
                )

        thread = threading.Thread(target=_prep)
        thread.start()
        gui_support.wait_for_thread(thread)
        return self.prepare_result

    def _flash_installer(self) -> bool:
        logging.info("Creating macOS installer")
        with open(self.constants.installer_sh_path, "r") as f:
            logging.info(f"installer.sh contents:\n{f.read()}")

        result = subprocess_wrapper.run_as_root(["/bin/sh", self.constants.installer_sh_path], capture_output=True, text=True)
        output = result.stdout
        error = result.stderr if result.stderr else ""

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

    def _auto_package_handler(self, download_dir: Path, root_disk: str, asset_state: dict) -> None:
        asset_state.update(stage="Installing AutoPkg-Assets.pkg...", detail="Checking download link", download=None, copy_label=None)

        if self.build_ocpbp_usb or self._is_ocpbp_ui_enabled():
            candidate_links = [
                self.constants.installer_pkg_url_ocpbp,
                self.constants.installer_pkg_url,
                self.constants.installer_pkg_url_ocpbp_nightly,
                self.constants.installer_pkg_url_nightly,
            ]
        else:
            candidate_links = [
                self.constants.installer_pkg_url,
                self.constants.installer_pkg_url_nightly,
            ]

        link = None
        for candidate in candidate_links:
            if network_handler.NetworkUtilities(candidate).validate_link():
                link = candidate
                break

        if link is None:
            reason = "Release and nightly asset URLs are unreachable"
            logging.warning(f"Failed to retrieve AutoPkg-Assets.pkg: {reason}")
            asset_state["failed"].append(("AutoPkg-Assets.pkg", reason))
            return

        path = self.constants.installer_pkg_zip_path if link.endswith(".zip") else self.constants.installer_pkg_path

        autopkg_download = network_handler.DownloadObject(link, path)
        asset_state["detail"] = "Downloading AutoPkg-Assets.pkg"
        asset_state["download"] = autopkg_download
        autopkg_download.download(spawn_thread=False)
        utilities.disable_sleep_while_running()
        asset_state["download"] = None

        if autopkg_download.download_complete is False:
            reason = autopkg_download.error_msg or "Download failed"
            logging.warning(f"Failed to download AutoPkg-Assets.pkg: {reason}")
            asset_state["failed"].append(("AutoPkg-Assets.pkg", reason))
            return

        if str(path).endswith(".zip"):
            asset_state["detail"] = "Extracting AutoPkg-Assets.pkg..."
            extract_dir = Path(self.constants.installer_pkg_path).parent
            extract_dir.mkdir(parents=True, exist_ok=True)
            ocpbp_extracted_pkg = extract_dir / "AutoPkg-Assets-OCPBP.pkg"
            if Path(self.constants.installer_pkg_path).exists():
                subprocess.run(["/bin/rm", self.constants.installer_pkg_path])
            if ocpbp_extracted_pkg.exists():
                subprocess.run(["/bin/rm", str(ocpbp_extracted_pkg)])
            unzip = subprocess.run(["/usr/bin/ditto", "-V", "-x", "-k", "--sequesterRsrc", "--rsrc", self.constants.installer_pkg_zip_path, extract_dir])
            if unzip.returncode == 0 and ocpbp_extracted_pkg.exists() and not Path(self.constants.installer_pkg_path).exists():
                ocpbp_extracted_pkg.rename(self.constants.installer_pkg_path)
            if unzip.returncode != 0 or not Path(self.constants.installer_pkg_path).exists():
                reason = "Failed to extract AutoPkg-Assets archive"
                logging.warning(reason)
                asset_state["failed"].append(("AutoPkg-Assets.pkg", reason))
                return

        if not Path(self.constants.installer_pkg_path).exists():
            asset_state["failed"].append(("AutoPkg-Assets.pkg", "Downloaded package missing"))
            return

        asset_state["detail"] = ""
        asset_state["copy_base_mb"] = self._read_disk_mb(root_disk)
        asset_state["copy_label"] = "Copying AutoPkg-Assets.pkg"
        copy_res = subprocess.run(generate_copy_arguments(self.constants.installer_pkg_path, f"{download_dir}/AutoPkg-Assets.pkg"))
        asset_state["copy_label"] = None
        if copy_res.returncode != 0:
            asset_state["failed"].append(("AutoPkg-Assets.pkg", "Failed to copy package onto USB installer"))

    def _install_installer_pkg(self, disk: str, root_disk: str, asset_state: dict, installer_partition: str = None) -> None:
        logging.info("Installing Root Patcher assets to drive")
        installer_part = installer_partition or (disk + "s2")
        ocpbp_part = disk + "s3"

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

                asset_state.update(
                    stage="Populating OCPBP Recovery volume...",
                    detail="",
                    download=None,
                    copy_base_mb=self._read_disk_mb(root_disk),
                    copy_label="Copying OCPBP runtime and offline payloads",
                )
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

                if int(kernel_version) >= os_data.os_data.sequoia:
                    self._chainload_metallib(os_version["ProductBuildVersion"], os_version["ProductVersion"], ocpbp_dir, root_disk, asset_state)
                if int(kernel_version) >= os_data.os_data.ventura:
                    self._kdk_chainload(os_version["ProductBuildVersion"], os_version["ProductVersion"], ocpbp_dir, root_disk, asset_state)
                return

            packages_dir = Path(path) / "Library" / "Packages"
            subprocess.run(["/bin/mkdir", "-p", str(packages_dir)])

            self._auto_package_handler(packages_dir, root_disk, asset_state)
            if int(kernel_version) >= os_data.os_data.sequoia:
                self._chainload_metallib(os_version["ProductBuildVersion"], os_version["ProductVersion"], packages_dir, root_disk, asset_state)
            if int(kernel_version) >= os_data.os_data.ventura:
                self._kdk_chainload(os_version["ProductBuildVersion"], os_version["ProductVersion"], packages_dir, root_disk, asset_state)
        except Exception as e:
            logging.error(f"Unexpected error installing assets to drive: {e}")
            asset_state["download"] = None
            asset_state["copy_label"] = None
            asset_state["failed"].append(("Autopatching Assets", str(e)))

    def _kdk_chainload(self, build: str, version: str, download_dir: Path, root_disk: str, asset_state: dict) -> None:
        asset_state.update(stage="Installing Kernel Debug Kit...", detail="Checking KDK catalog", download=None, copy_label=None)

        kdk_dmg_path = Path(download_dir) / "KDK.dmg"
        kdk_pkg_path = Path(download_dir) / "KDK.pkg"
        kdk_dmg_path.unlink(missing_ok=True)
        kdk_pkg_path.unlink(missing_ok=True)

        logging.info(f"Initiating KDK download (Build: {build}, Version: {version})")
        kdk_obj = kdk_handler.KernelDebugKitObject(self.constants, build, version, ignore_installed=True)
        if kdk_obj.success is False:
            reason = kdk_obj.error_msg or "Unable to resolve matching KDK"
            logging.info(f"Failed to retrieve KDK: {reason}")
            asset_state["failed"].append(("Kernel Debug Kit (KDK)", reason))
            return

        space = utilities.get_free_space(download_dir)
        if space < (kdk_obj.kdk_url_expected_size * 2):
            if space < kdk_obj.kdk_url_expected_size:
                reason = "Not enough free disk space on USB installer for KDK"
                logging.info(reason)
                asset_state["failed"].append(("Kernel Debug Kit (KDK)", reason))
                return
            kdk_dmg_path = self.constants.kdk_download_path

        kdk_download_obj = kdk_obj.retrieve_download(override_path=kdk_dmg_path)
        if kdk_download_obj is None:
            reason = kdk_obj.error_msg or "Unable to create KDK download"
            logging.info(f"Failed to retrieve KDK: {reason}")
            asset_state["failed"].append(("Kernel Debug Kit (KDK)", reason))
            return

        asset_state["detail"] = "Downloading KDK.dmg"
        asset_state["download"] = kdk_download_obj
        kdk_download_obj.download(spawn_thread=False)
        utilities.disable_sleep_while_running()
        asset_state["download"] = None

        if kdk_download_obj.download_complete is False:
            reason = kdk_download_obj.error_msg or "Download failed"
            logging.info(f"Failed to download KDK: {reason}")
            asset_state["failed"].append(("Kernel Debug Kit (KDK)", reason))
            return

        if not kdk_dmg_path.exists():
            asset_state["failed"].append(("Kernel Debug Kit (KDK)", "Downloaded KDK image missing"))
            return

        with tempfile.TemporaryDirectory() as mount_point:
            asset_state["detail"] = "Mounting KDK.dmg..."
            result = subprocess.run(["/usr/bin/hdiutil", "attach", kdk_dmg_path, "-mountpoint", mount_point, "-nobrowse"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            if result.returncode != 0:
                subprocess_wrapper.log(result)
                asset_state["failed"].append(("Kernel Debug Kit (KDK)", "Failed to mount KDK disk image"))
                return

            asset_state["detail"] = ""
            asset_state["copy_base_mb"] = self._read_disk_mb(root_disk)
            asset_state["copy_label"] = "Copying KernelDebugKit.pkg"
            copy_res = subprocess.run(generate_copy_arguments(f"{mount_point}/KernelDebugKit.pkg", kdk_pkg_path))
            asset_state["copy_label"] = None

            asset_state["detail"] = "Unmounting KDK.dmg..."
            result = subprocess.run(["/usr/bin/hdiutil", "detach", mount_point], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            if result.returncode != 0:
                subprocess_wrapper.log(result)

            if copy_res.returncode != 0:
                asset_state["failed"].append(("Kernel Debug Kit (KDK)", "Failed to copy KernelDebugKit.pkg onto USB installer"))

        kdk_dmg_path.unlink(missing_ok=True)

    def _chainload_metallib(self, build: str, version: str, download_dir: Path, root_disk: str, asset_state: dict) -> None:
        asset_state.update(stage="Installing MetallibSupportPkg...", detail="Checking Metallib catalog", download=None, copy_label=None)

        metallib_pkg_path = Path(download_dir) / "MetallibSupportPkg.pkg"
        metallib_pkg_path.unlink(missing_ok=True)

        logging.info(f"Initiating Metallib download (Build: {build}, Version: {version})")
        metallib_obj = metallib_handler.MetalLibraryObject(self.constants, build, version, ignore_installed=True)
        if metallib_obj.success is False:
            reason = metallib_obj.error_msg or "Unable to resolve matching Metallib"
            logging.info(f"Failed to retrieve Metallib: {reason}")
            asset_state["failed"].append(("MetallibSupportPkg.pkg", reason))
            return

        metallib_download_obj = metallib_obj.retrieve_download(override_path=metallib_pkg_path)
        if metallib_download_obj is None:
            reason = metallib_obj.error_msg or "Unable to create Metallib download"
            logging.info(f"Failed to retrieve Metallib: {reason}")
            asset_state["failed"].append(("MetallibSupportPkg.pkg", reason))
            return

        if utilities.get_free_space(download_dir) < 100 * 1024 * 1024:
            reason = "Not enough disk space on USB installer to download MetallibSupportPkg"
            logging.info(reason)
            asset_state["failed"].append(("MetallibSupportPkg.pkg", reason))
            return

        asset_state["detail"] = "Downloading MetallibSupportPkg.pkg"
        asset_state["download"] = metallib_download_obj
        metallib_download_obj.download(spawn_thread=False)
        utilities.disable_sleep_while_running()
        asset_state["download"] = None

        if metallib_download_obj.download_complete is False:
            reason = metallib_download_obj.error_msg or "Download failed"
            logging.info(f"Failed to download Metallib: {reason}")
            asset_state["failed"].append(("MetallibSupportPkg.pkg", reason))
            return

        if not metallib_pkg_path.exists():
            asset_state["failed"].append(("MetallibSupportPkg.pkg", "Downloaded package missing"))

    def _validate_installer_pkg(self, disk: str, installer_partition: str = None) -> str:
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
            result = subprocess.run(["/usr/bin/hdiutil", "verify", dmg_path], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            if result.returncode != 0:
                if result.stdout:
                    logging.error(result.stdout.decode("utf-8"))
                    error_message = "STDOUT: " + result.stdout.decode("utf-8")
                if result.stderr:
                    logging.error(result.stderr.decode("utf-8"))
                    error_message += "\n\nSTDERR: " + result.stderr.decode("utf-8")

        thread = threading.Thread(target=_integrity_check)
        thread.start()
        gui_support.wait_for_thread(thread)

        if error_message == "":
            logging.info("Installer pkg validated")
        return error_message