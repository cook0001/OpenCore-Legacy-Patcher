"""
gui_update.py: In-window UI for updating OpenCore Legacy Patcher
"""

import wx
import sys
import time
import shutil
import logging
import threading
import subprocess
import urllib.parse

from pathlib import Path
from typing import Optional

from .. import constants
from ..wx_gui import gui_support
from ..support import network_handler, updates, subprocess_wrapper, utilities


class UpdatePanel(wx.Panel):
    """
    In-window updater panel using DownloadPanel + IndeterminateProgressPanel
    """

    def __init__(self, parent: wx.Window, app, global_constants: constants.Constants, url: str = "", version_label: str = "") -> None:
        super().__init__(parent)
        logging.info("Initializing Update Panel")
        self.app = app
        self.constants = global_constants
        self.update_staging_dir = self.constants.staging_path / "update_staging"
        self.downloaded_file_path: Optional[Path] = None
        self.pkg_download_path: Optional[Path] = None
        self._step_notice: Optional[tuple] = None
        self.url = url
        self.version_label = str(version_label) if version_label else ""
        self.active_step: wx.Panel = None

        self.sizer = wx.BoxSizer(wx.VERTICAL)
        self.SetSizer(self.sizer)

    def _set_step(self, panel: wx.Panel) -> None:
        if self.active_step is not None:
            self.sizer.Detach(self.active_step)
            self.active_step.Destroy()
        self.active_step = panel
        self.sizer.Add(panel, 1, wx.EXPAND)
        self.Layout()

    def _prepare_staging_dir(self) -> Path:
        if self.update_staging_dir.exists():
            shutil.rmtree(self.update_staging_dir, ignore_errors=True)
        self.update_staging_dir.mkdir(parents=True, exist_ok=True)
        return self.update_staging_dir

    def _resolve_download_filename(self, url: str) -> str:
        name = Path(urllib.parse.urlparse(url).path).name
        if name.endswith(".pkg") or name.endswith(".pkg.zip"):
            return name
        return "OpenCore-Patcher.pkg.zip" if url.endswith(".zip") else "OpenCore-Patcher.pkg"

    def _resolve_extracted_pkg(self, staging_dir: Path) -> Optional[Path]:
        preferred_names = (
            ("OpenCore-Patcher-OCPBP.pkg", "OpenCore-Patcher.pkg")
            if getattr(self.constants, "ocpbp_bundled_build", False)
            else ("OpenCore-Patcher.pkg", "OpenCore-Patcher-OCPBP.pkg")
        )

        for target_name in preferred_names:
            direct = staging_dir / target_name
            if direct.is_file():
                return direct
            nested = sorted(
                p for p in staging_dir.rglob(target_name)
                if p.is_file() and "__MACOSX" not in p.parts
            )
            if nested:
                return min(nested, key=lambda p: len(p.parts))

        fallback = sorted(
            p for p in staging_dir.rglob("*.pkg")
            if p.is_file() and "__MACOSX" not in p.parts
        )
        if fallback:
            return min(fallback, key=lambda p: len(p.parts))
        return None

    def start(self) -> None:
        if not self.url or not self.version_label:
            info = updates.CheckBinaryUpdates(self.constants).check_binary_updates(force=True)
            if info:
                self.version_label = str(info["Version"])
                self.url = info["Link"]
            else:
                wx.MessageBox("Failed to retrieve update information.", "Critical Error", wx.OK | wx.ICON_ERROR, parent=self.app)
                self.app.go_home()
                return

        logging.info(f"Update URL: {self.url} ({self.version_label})")

        should_return_home = False
        self.app.set_busy(True, "updating application")
        try:
            self._prepare_staging_dir()
            file_name = self._resolve_download_filename(self.url)
            self.downloaded_file_path = self.update_staging_dir / file_name

            prog = gui_support.IndeterminateProgressPanel(
                self,
                self.constants,
                "Updating OpenCore Legacy Patcher",
                message="Preparing download...",
            )
            self._set_step(prog)

            download_obj = network_handler.DownloadObject(self.url, self.downloaded_file_path)

            if not self.app.show_download(
                download_obj,
                f"OpenCore Patcher {self.version_label}",
                download_icon=str(self.constants.app_icon_path),
            ):
                logging.info("Update download did not complete")
                should_return_home = True
                return

            prog = gui_support.IndeterminateProgressPanel(
                self,
                self.constants,
                f"Updating to {self.version_label}",
                message="Extracting update...",
            )
            self._set_step(prog)
            wx.Yield()

            self._step_notice = None
            if not self._run_bg(self._extract_update):
                prog.stop()
                if self._step_notice:
                    title, message, style = self._step_notice
                    wx.MessageBox(message, title, style, parent=self.app)
                should_return_home = True
                return

            prog.set_message("Installing update...")
            self._step_notice = None
            inst_tracker = utilities.ProgressTracker(total=100.0)
            inst_state = {"percent": -1.0, "phase": "Installing update...", "ok": False}

            def _on_inst_line(line: str) -> None:
                pct, phase = utilities.parse_installer_progress_line(line)
                if pct is not None:
                    inst_tracker.update(pct)
                    inst_state["percent"] = pct
                if phase:
                    inst_state["phase"] = phase

            def _install_worker() -> None:
                inst_state["ok"] = self._install_update(on_line=_on_inst_line)

            inst_thread = threading.Thread(target=_install_worker)
            inst_thread.start()
            last_phase = ""
            last_pct_bucket = -1
            while inst_thread.is_alive():
                if inst_state["phase"] != last_phase:
                    last_phase = inst_state["phase"]
                    prog.set_message(last_phase)
                cur_pct = inst_state["percent"]
                if cur_pct >= 0.0:
                    bucket = int(round(cur_pct * 10))
                    if bucket != last_pct_bucket:
                        last_pct_bucket = bucket
                        prog.set_progress(cur_pct, eta_text=inst_tracker.eta_text())
                wx.Yield()
                inst_thread.join(timeout=self.constants.thread_sleep_interval)

            if not inst_state["ok"]:
                prog.stop()
                if self._step_notice:
                    title, message, style = self._step_notice
                    wx.MessageBox(message, title, style, parent=self.app)
                should_return_home = True
                return

            prog.stop()
            self._show_complete()
        finally:
            self.app.set_busy(False)
            if should_return_home:
                self.app.go_home()

    def _run_bg(self, fn) -> bool:
        ok = True

        def _wrap():
            nonlocal ok
            ok = fn()

        thread = threading.Thread(target=_wrap)
        thread.start()
        gui_support.wait_for_thread(thread)
        return ok

    def _extract_update(self) -> bool:
        if not self.downloaded_file_path or not self.downloaded_file_path.name.endswith(".zip"):
            self.pkg_download_path = self.downloaded_file_path
            if self.pkg_download_path is None or not self.pkg_download_path.is_file():
                self._step_notice = ("Critical Error!", "Downloaded update package is missing.", wx.OK | wx.ICON_ERROR)
                return False
            return True

        logging.info("Extracting nightly update")
        result = subprocess.run(
            ["/usr/bin/ditto", "-xk", str(self.downloaded_file_path), str(self.update_staging_dir)],
            capture_output=True,
        )
        if result.returncode != 0:
            logging.error("Failed to extract update.")
            subprocess_wrapper.log(result)
            err = result.stderr.decode("utf-8", errors="replace")
            self._step_notice = ("Critical Error!", f"Failed to extract update. Error: {err}", wx.OK | wx.ICON_ERROR)
            return False

        self.pkg_download_path = self._resolve_extracted_pkg(self.update_staging_dir)
        if self.pkg_download_path is None:
            logging.error("No installer package found in extracted update archive.")
            self._step_notice = ("Critical Error!", "No installer package was found inside the downloaded archive.", wx.OK | wx.ICON_ERROR)
            return False
        return True

    def _install_update(self, on_line=None) -> bool:
        if self.pkg_download_path is None or not self.pkg_download_path.is_file():
            self._step_notice = ("Critical Error!", "Update installer package is missing.", wx.OK | wx.ICON_ERROR)
            return False

        logging.info(f"Installing update: {self.pkg_download_path}")
        if on_line is not None:
            result = subprocess_wrapper.run_as_root_streaming(
                ["/usr/sbin/installer", "-verboseR", "-pkg", str(self.pkg_download_path), "-target", "/"],
                on_line=on_line,
            )
        else:
            result = subprocess_wrapper.run_as_root(
                ["/usr/sbin/installer", "-pkg", str(self.pkg_download_path), "-target", "/"],
                capture_output=True,
            )
        raw_stderr = result.stderr or ""
        stderr_text = raw_stderr.decode("utf-8", errors="replace") if isinstance(raw_stderr, bytes) else str(raw_stderr)
        if result.returncode != 0:
            if "User cancelled" in stderr_text:
                logging.info("User cancelled update")
                self._step_notice = ("Update Cancelled", "User cancelled update", wx.OK | wx.ICON_INFORMATION)
            else:
                logging.critical("Failed to install update.")
                subprocess_wrapper.log(result)
                subprocess.run(["/usr/bin/open", str(self.pkg_download_path)])
                self._step_notice = (
                    "Critical Error!",
                    f"Failed to install update. Please install {self.pkg_download_path.name} manually or download from GitHub.",
                    wx.OK | wx.ICON_ERROR,
                )
            return False
        return True

    def _show_complete(self) -> None:
        done = wx.Panel(self)
        outer = wx.BoxSizer(wx.VERTICAL)
        outer.Add(gui_support.PageHeader(done, "Update Complete!"), 0, wx.EXPAND)
        outer.AddStretchSpacer(1)

        lbl = wx.StaticText(done, label=f"{self.version_label} installed to:\n/Library/Application Support/Dortania", style=wx.ALIGN_CENTER_HORIZONTAL)
        lbl.SetFont(gui_support.font_factory(14, wx.FONTWEIGHT_BOLD))
        outer.Add(lbl, 0, wx.ALIGN_CENTER_HORIZONTAL | wx.BOTTOM, 14)

        launch_lbl = wx.StaticText(done, label="Launching update shortly...", style=wx.ALIGN_CENTER_HORIZONTAL)
        launch_lbl.SetFont(gui_support.font_factory(13, wx.FONTWEIGHT_NORMAL))
        outer.Add(launch_lbl, 0, wx.ALIGN_CENTER_HORIZONTAL)
        outer.AddStretchSpacer(2)

        done.SetSizer(outer)
        self._set_step(done)

        thread = threading.Thread(target=self._launch_update)
        thread.start()
        gui_support.wait_for_thread(thread)

        for timer in range(5, 0, -1):
            launch_lbl.SetLabel(f"Closing old process in {timer} seconds")
            done.Layout()
            wx.Yield()
            time.sleep(1)

        sys.exit(0)

    def _launch_update(self) -> None:
        logging.info("Launching update: '/Library/Application Support/Dortania/OpenCore-Patcher.app'")
        subprocess.Popen(["/Library/Application Support/Dortania/OpenCore-Patcher.app/Contents/MacOS/OpenCore-Patcher", "--update_installed"])
