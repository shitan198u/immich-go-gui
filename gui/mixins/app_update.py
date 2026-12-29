import logging
import subprocess
import webbrowser

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, Signal
from PySide6.QtWidgets import QMessageBox, QProgressDialog

from core.app_update import (
    clean_gui_release_version,
    get_latest_gui_release,
    is_parseable_semver,
    is_update_available,
)
from core.appimage_detect import (
    appimage_update_capable,
    restore_appimage_ld_library_path,
)
from core.appimage_update import update_appimage
from core.binary_manager import GITHUB_HTML_HOSTS, is_allowed_github_url
from core.version import get_app_version as _gui_version

_log = logging.getLogger(__name__)


class _UpdateCheckSignals(QObject):
    """Signal bridge from the update-check worker thread to the GUI thread."""

    finished = Signal(object)


class _UpdateCheckTask(QRunnable):
    """Fetches the latest GUI release off the GUI thread to avoid freezing the UI."""

    def __init__(self, signals: _UpdateCheckSignals, is_closing_fn=None) -> None:
        super().__init__()
        self._signals = signals
        self._is_closing_fn = is_closing_fn

    def _is_closing(self) -> bool:
        return bool(self._is_closing_fn is not None and self._is_closing_fn())

    def run(self) -> None:
        if self._is_closing():
            return
        release = get_latest_gui_release()
        if self._is_closing():
            return
        try:
            self._signals.finished.emit(release)
        except RuntimeError:
            pass


class _AppImageUpdateSignals(QObject):
    """Signal bridge from the AppImage update worker thread to the GUI thread."""

    finished = Signal(object)
    progress = Signal(int)


class _AppImageUpdateTask(QRunnable):
    """Runs core.appimage_update.update_appimage off the GUI thread."""

    def __init__(
        self,
        signals: _AppImageUpdateSignals,
        release,
        cancel_event,
        is_closing_fn=None,
    ) -> None:
        super().__init__()
        self._signals = signals
        self._release = release
        self._cancel_event = cancel_event
        self._is_closing_fn = is_closing_fn

    def _is_closing(self) -> bool:
        return bool(self._is_closing_fn is not None and self._is_closing_fn())

    def _emit_progress(self, percent: int) -> None:
        if self._is_closing():
            return
        try:
            self._signals.progress.emit(percent)
        except RuntimeError:
            pass

    def run(self) -> None:
        if self._is_closing():
            return
        result = update_appimage(
            self._release,
            progress_cb=self._emit_progress,
            cancel_check=lambda: self._cancel_event.is_set(),
        )
        if self._is_closing():
            return
        try:
            self._signals.finished.emit(result)
        except RuntimeError:
            pass


class AppUpdateMixin:
    _APP_UPDATE_STATUS_DEFAULT = "Check for updates to see status."
    _APP_UPDATE_COLOR_OK = "#22C55E"
    _APP_UPDATE_COLOR_WARN = "#E5C07B"
    _APP_UPDATE_COLOR_ERR = "#EF4444"

    def _init_app_update_ui(self) -> None:
        installed = _gui_version()
        if hasattr(self, "lbl_app_version"):
            self.lbl_app_version.setText(installed)
        if not is_parseable_semver(installed) or installed == "dev":
            self._set_app_update_status("Development build", "default")
        elif appimage_update_capable():
            self._set_app_update_status(
                "AppImage detected — in-place updates available.", "default"
            )
        else:
            self._set_app_update_status(self._APP_UPDATE_STATUS_DEFAULT, "default")

    def _set_app_update_status(self, text: str, state: str) -> None:
        if not hasattr(self, "lbl_app_update_status"):
            return
        self.lbl_app_update_status.setText(text)
        if state == "ok":
            self.lbl_app_update_status.setStyleSheet(
                f"color: {self._APP_UPDATE_COLOR_OK};"
            )
        elif state == "warn":
            self.lbl_app_update_status.setStyleSheet(
                f"color: {self._APP_UPDATE_COLOR_WARN};"
            )
        elif state == "err":
            self.lbl_app_update_status.setStyleSheet(
                f"color: {self._APP_UPDATE_COLOR_ERR};"
            )
        else:
            self.lbl_app_update_status.setStyleSheet("")

    def _ensure_update_check_worker(self) -> None:
        if not hasattr(self, "_update_check_signals"):
            parent = self if isinstance(self, QObject) else None
            signals = _UpdateCheckSignals(parent)
            signals.finished.connect(self._handle_update_check_result)
            self._update_check_signals = signals

    def check_for_application_updates(self) -> None:
        if getattr(self, "_appimage_update_active", False) or getattr(
            self, "_update_check_active", False
        ):
            return
        self._update_check_active = True
        self._ensure_update_check_worker()
        installed = _gui_version()
        is_dev = not is_parseable_semver(installed) or installed == "dev"
        self._pending_update_check = (installed, is_dev)
        if hasattr(self, "btn_check_app_updates"):
            self.btn_check_app_updates.setEnabled(False)
        self._set_app_update_status("Checking for updates…", "default")
        QThreadPool.globalInstance().start(
            _UpdateCheckTask(
                self._update_check_signals,
                is_closing_fn=lambda: getattr(self, "_is_closing", False),
            )
        )

    def _handle_update_check_result(self, release) -> None:
        self._update_check_active = False
        if getattr(self, "_is_closing", False):
            return
        installed, is_dev = getattr(self, "_pending_update_check", ("dev", True))
        if hasattr(self, "btn_check_app_updates"):
            self.btn_check_app_updates.setEnabled(True)
        if release is None:
            self._set_app_update_status("Could not check for updates.", "err")
            QMessageBox.warning(
                self,
                "Update Check Failed",
                "Could not reach GitHub to check for updates.\n"
                "Check your network connection and try again.",
            )
            return

        if is_dev:
            self._set_app_update_status(
                f"Development build — latest release is v{release.version}",
                "default",
            )
            QMessageBox.information(
                self,
                "Development Build",
                f"You are running a development build ({installed}).\n"
                "Version comparison was skipped.\n"
                f"The latest published release is v{release.version}.",
            )
            return

        if is_update_available(installed, release.version):
            self._set_app_update_status(f"Update available: v{release.version}", "warn")
            msg = QMessageBox(self)
            msg.setWindowTitle("Update Available")
            msg.setText(
                f"A newer version is available (v{release.version}).\n"
                f"You are running v{installed}."
            )
            update_btn = None
            if appimage_update_capable():
                update_btn = msg.addButton(
                    "Download & Update", QMessageBox.ButtonRole.ActionRole
                )
            open_btn = msg.addButton(
                "Open Download Page", QMessageBox.ButtonRole.AcceptRole
            )
            msg.addButton(QMessageBox.StandardButton.Close)
            msg.exec()
            if update_btn is not None and msg.clickedButton() == update_btn:
                self._start_appimage_update(release)
            elif msg.clickedButton() == open_btn:
                if is_allowed_github_url(
                    release.html_url, allowed_hosts=GITHUB_HTML_HOSTS
                ):
                    webbrowser.open(release.html_url)
                else:
                    _log.warning(
                        "Refused to open untrusted release URL: %r", release.html_url
                    )
                    QMessageBox.warning(
                        self,
                        "Invalid Download URL",
                        "Refused to open the release page because its URL is not "
                        "an HTTPS link on github.com.",
                    )
            return

        display = clean_display_version(installed)
        self._set_app_update_status(f"Up to date (v{display})", "ok")
        QMessageBox.information(
            self,
            "Update Check",
            f"You are on the latest release (v{display}).",
        )

    def _ensure_appimage_update_worker(self) -> None:
        if not hasattr(self, "_appimage_update_signals"):
            parent = self if isinstance(self, QObject) else None
            signals = _AppImageUpdateSignals(parent)
            signals.finished.connect(self._handle_appimage_update_result)
            signals.progress.connect(self._on_appimage_update_progress)
            self._appimage_update_signals = signals

    def _on_appimage_update_progress(self, percent: int) -> None:
        if getattr(self, "_is_closing", False):
            return
        progress = getattr(self, "_appimage_update_progress", None)
        if progress is not None:
            progress.setValue(percent)

    def _on_appimage_update_progress_close(self, event) -> None:
        """Title-bar close during an update requests cancellation.

        ``QProgressDialog.closeEvent`` emits ``canceled`` and hides the
        dialog, so a title-bar X would otherwise bypass the cancel path
        and leave the worker running with no visible dialog. Keep the
        dialog open (the cancel handler re-shows it) until the worker
        reports back; once inactive, close normally.
        """
        if getattr(self, "_appimage_update_active", False) and not getattr(
            self, "_is_closing", False
        ):
            self._on_appimage_update_cancel_requested()
            event.ignore()
        else:
            event.accept()

    def _on_appimage_update_cancel_requested(self) -> None:
        """Mark cancellation without hiding the dialog until the worker ends.

        ``QProgressDialog.cancel()`` hides the dialog even with
        auto-close off, so re-show it in a "Cancelling…" state; the
        completion handler closes it once the worker reports back.
        """
        cancel_event = getattr(self, "_appimage_update_cancel", None)
        if cancel_event is not None:
            cancel_event.set()
        progress = getattr(self, "_appimage_update_progress", None)
        if progress is not None:
            progress.setLabelText("Cancelling…")
            progress.show()

    def _start_appimage_update(self, release) -> None:
        import threading

        if getattr(self, "_appimage_update_active", False):
            return
        self._appimage_update_active = True
        self._ensure_appimage_update_worker()
        if hasattr(self, "btn_check_app_updates"):
            self.btn_check_app_updates.setEnabled(False)
        self._set_app_update_status("Updating…", "warn")
        cancel_event = threading.Event()
        self._appimage_update_cancel = cancel_event
        progress = QProgressDialog("Downloading update…", "Cancel", 0, 100, self)
        progress.setWindowTitle("Updating AppImage")
        progress.setWindowModality(Qt.WindowModality.ApplicationModal)
        # Progress reports per-download; reaching 100% must not auto-close
        # (or reset) the dialog before the delta subprocess runs.
        progress.setAutoReset(False)
        progress.setAutoClose(False)
        # Keep the dialog visible while cancellation is pending: the
        # handler sets the cancel event and re-shows the dialog with a
        # "Cancelling…" label instead of letting cancel() hide it.
        self._appimage_update_progress = progress
        # Keep both cancellation paths wired: the Cancel button/Escape emit
        # ``canceled`` (and hide the dialog), while a title-bar close is
        # intercepted below so it cannot bypass cancellation entirely.
        progress.canceled.connect(self._on_appimage_update_cancel_requested)
        progress.closeEvent = self._on_appimage_update_progress_close
        progress.setMinimumDuration(0)
        progress.setValue(0)
        QThreadPool.globalInstance().start(
            _AppImageUpdateTask(
                self._appimage_update_signals,
                release,
                cancel_event,
                is_closing_fn=lambda: getattr(self, "_is_closing", False),
            )
        )

    def _handle_appimage_update_result(self, result) -> None:
        if getattr(self, "_is_closing", False):
            self._appimage_update_active = False
            return
        self._appimage_update_active = False
        progress = getattr(self, "_appimage_update_progress", None)
        if progress is not None:
            progress.close()
            progress.deleteLater()
            self._appimage_update_progress = None
        if hasattr(self, "btn_check_app_updates"):
            self.btn_check_app_updates.setEnabled(True)
        if not result.ok:
            if "cancel" in (result.message or "").lower():
                self._set_app_update_status("Update cancelled", "default")
                QMessageBox.information(self, "Update Cancelled", result.message)
                return
            self._set_app_update_status("Update failed — see message", "err")
            QMessageBox.warning(self, "Update Failed", result.message)
            return
        self._set_app_update_status("Update complete", "ok")
        if not result.relaunch_command:
            QMessageBox.information(
                self, "Update Complete", "The AppImage was updated."
            )
            return
        runner_state = getattr(self, "_monitor_runner_state", None)
        monitor_warning = (
            "\n\nNote: an active Monitor upload is running and will be cancelled on restart."
            if runner_state is not None and runner_state.get_running()
            else ""
        )
        answer = QMessageBox.question(
            self,
            "Update Complete",
            f"{result.message}{monitor_warning}\n\nRestart now to use the new version?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self._relaunch_and_quit(result.relaunch_command)

    def _relaunch_and_quit(self, relaunch_command: list[str]) -> None:
        """Shut this instance down, then launch the replacement.

        Closing first (without ``_force_close``) lets ``closeEvent``
        resolve the save prompt and the active-run choices exactly as a
        manual quit would; only if that close is accepted is the
        replacement launched. Setting ``_force_close`` here would skip
        the "Run In Progress" decision and silently cancel a manual
        command. The app is quit only after the close is accepted.

        ``_restart_intent`` bypasses tray-minimize only (the window must
        actually close, not hide). A rejected close caused by a deferred
        run cancellation keeps the command pending; it is launched from
        ``_on_manual_run_finished`` once shutdown completes, and cleared
        if the user declines the close (Don't Quit, Keep in Tray, or a
        failed save).
        """
        self._pending_restart_command = list(relaunch_command)
        self._restart_intent = True
        try:
            closed = self.close()
        finally:
            self._restart_intent = False
        if closed:
            self._launch_pending_restart()

    def _launch_pending_restart(self) -> None:
        """Launch the replacement AppImage after a completed close."""
        command = getattr(self, "_pending_restart_command", None)
        self._pending_restart_command = None
        if not command:
            return
        try:
            subprocess.Popen(
                command,
                env=restore_appimage_ld_library_path(),
                start_new_session=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError as exc:
            QMessageBox.critical(
                self,
                "Update Restart Failed",
                f"The updated AppImage could not be launched ({exc}).\n\n"
                "Start the updated AppImage manually from its folder.",
            )
        finally:
            from PySide6.QtWidgets import QApplication

            app = QApplication.instance()
            if app is not None:
                app.quit()

    def app_update_status_state(self) -> str:
        if not hasattr(self, "lbl_app_update_status"):
            return "default"
        text = self.lbl_app_update_status.text()
        if text.startswith("Up to date") or text == "Update complete":
            return "ok"
        if text.startswith("Update available") or text.startswith("Updating"):
            return "warn"
        if text in ("Could not check for updates.", "Update failed — see message"):
            return "err"
        return "default"


def clean_display_version(version: str) -> str:
    return clean_gui_release_version(version) or version
