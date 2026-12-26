import os
import sys
from pathlib import Path
from typing import ClassVar

from PySide6.QtCore import QSettings, QTimer
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QWidget,
)

from core.binary_manager import BinaryManager
from core.command_builder import build_environment
from core.config_manager import (
    SecretStore,
)
from core.logging_config import setup_logging
from core.models import AppConfig
from core.profile_manager import active_profile_name
from core.run_history import reconcile_interrupted_runs
from gui.browse_dialogs import BrowseDialogsMixin
from gui.mixins.app_update import AppUpdateMixin
from gui.mixins.binary_ui import BinaryUIMixin
from gui.mixins.confirm_dialog import ConfirmDialogMixin
from gui.mixins.connection import ConnectionMixin
from gui.mixins.diagnostics import DiagnosticsMixin
from gui.mixins.execution import ExecutionMixin
from gui.mixins.form_helpers import FormHelpersMixin
from gui.mixins.form_state import FormStateMixin
from gui.mixins.layout import LayoutMixin, _LazyTabDict
from gui.mixins.menu import MenuMixin
from gui.mixins.monitor_mixin import MonitorMixin
from gui.mixins.persistence import PersistenceMixin
from gui.mixins.profiles_ui import ProfilesUIMixin
from gui.mixins.status import StatusMixin
from gui.mixins.theme_mixin import ThemeMixin
from gui.tabs.config_tab import build_config_tab
from gui.tabs.runs_tab import RunsPage
from gui.tray import TrayManager
from theme import (
    THEME_SYSTEM,
    connect_screen_changes,
    connect_system_theme_changes,
    normalize_theme_mode,
)


def create_qsettings() -> QSettings:
    """Create app settings, honoring an INI-path override for isolated harnesses."""
    override = os.environ.get("IMMICH_GO_GUI_SETTINGS_PATH", "").strip()
    if override:
        return QSettings(override, QSettings.Format.IniFormat)
    return QSettings("Shitan198u", "ImmichGoGUI")


def _monitor_widget_property(name: str) -> property:
    """Defer Monitor tab widget creation until first access on ImmichGoGUI."""

    def _get(self):
        if name not in self.__dict__:
            self._ensure_monitor_tab_built()
        return self.__dict__[name]

    def _set(self, value):
        self.__dict__[name] = value

    return property(_get, _set)


def build_windows_startup_command(
    executable: str | None = None,
    is_compiled: bool | None = None,
    app_script: Path | None = None,
) -> str:
    """Return the Windows Run-key command line for source vs. compiled builds."""
    exe = executable or sys.executable
    compiled = (
        is_compiled
        if is_compiled is not None
        else (
            "__compiled__" in globals()
            or hasattr(sys, "__compiled__")
            or getattr(sys, "frozen", False)
        )
    )
    if compiled:
        return f'"{exe}"'
    script = app_script or (Path(__file__).resolve().parent.parent / "app.py")
    return f'"{exe}" "{script}"'


class ImmichGoGUI(
    QMainWindow,
    FormHelpersMixin,
    LayoutMixin,
    MenuMixin,
    ThemeMixin,
    StatusMixin,
    ConfirmDialogMixin,
    ExecutionMixin,
    BinaryUIMixin,
    AppUpdateMixin,
    FormStateMixin,
    PersistenceMixin,
    ProfilesUIMixin,
    ConnectionMixin,
    DiagnosticsMixin,
    BrowseDialogsMixin,
    MonitorMixin,
):
    TAB_KEYS: ClassVar[list[str]] = [
        "config",
        "upload",
        "archive",
        "stack",
        "monitor",
        "runs",
    ]

    _MONITOR_WIDGET_ATTRS = (
        "progress_card",
        "monitor_enabled_check",
        "btn_monitor_run",
        "btn_monitor_full",
        "btn_monitor_pause",
        "btn_monitor_cancel",
        "folder_list",
        "watcher_status",
        "schedule_group",
        "network_policy_combo",
        "ssid_input",
        "concurrency_spin",
        "days_back_spin",
        "debounce_spin",
        "file_watcher_check",
        "minimize_to_tray_check",
        "start_minimized_check",
        "launch_on_startup_check",
        "tray_icon_style_combo",
        "activity_feed",
    )

    for _attr in _MONITOR_WIDGET_ATTRS:
        locals()[_attr] = _monitor_widget_property(_attr)
    del _attr

    def __init__(self):
        super().__init__()
        self.setWindowTitle("Immich Go GUI")
        self.resize(1250, 750)
        self.setMinimumSize(900, 600)

        self._pending_close_after_cancel = False
        self._discard_config_on_deferred_close = False
        self._pending_restart_command = None
        self._quit_on_deferred_close = False
        self.log = setup_logging()
        self.log.info("GUI started, profile=%s", active_profile_name())

        self.binary_manager = BinaryManager()
        self.app_config = AppConfig()
        self.settings = create_qsettings()

        SecretStore.migrate_from_qsettings(self.settings)

        self._status_debounce = QTimer(self)
        self._status_debounce.setSingleShot(True)
        self._status_debounce.setInterval(150)
        self._status_debounce.timeout.connect(self._do_update_status)

        self.theme_mode = normalize_theme_mode(
            self.settings.value("theme_mode", THEME_SYSTEM)
        )

        self.is_advanced = False
        self.adv_rows = _LazyTabDict()

        self.central_widget = QWidget()
        self.setCentralWidget(self.central_widget)
        self.main_layout = QHBoxLayout(self.central_widget)
        self.main_layout.setContentsMargins(0, 0, 0, 0)
        self.main_layout.setSpacing(0)

        self.inputs = _LazyTabDict()
        self.adv_frames = []
        self._field_error_labels: dict[tuple[str, str], QLabel] = {}
        self._tab_signals_connected: set[str] = set()

        self._build_sidebar()
        self._build_content_area()
        self.create_menu_bar()

        self.config_tab = build_config_tab(self)
        self.upload_page = self._build_upload_page()
        self.archive_page = self._build_archive_page()
        self.stack_tab = self._build_stack_page_slot()
        self.monitor_tab = self._build_monitor_page_slot()
        startup_profile = active_profile_name()
        try:
            reconcile_interrupted_runs(startup_profile)
        except OSError as exc:
            self.log.warning(
                "Failed to reconcile interrupted runs for profile %s: %s",
                startup_profile,
                exc,
            )
        self.runs_page = RunsPage(self)
        self.runs_page.runFinished.connect(self._on_manual_run_finished)
        self.runs_page.runAgainRequested.connect(self._on_run_again_requested)

        self.stacked_widget.addWidget(self.config_tab)
        self.stacked_widget.addWidget(self.upload_page)
        self.stacked_widget.addWidget(self.archive_page)
        self.stacked_widget.addWidget(self.stack_tab)
        self.stacked_widget.addWidget(self.monitor_tab)
        self.stacked_widget.addWidget(self.runs_page)

        self.stacked_widget.setCurrentIndex(0)
        self.update_header_crumb("configuration")
        self.footer.setVisible(False)

        if type(self).check_binary_version is not BinaryUIMixin.check_binary_version:
            self.check_binary_version()
        else:
            self.check_binary_version_async()

        has_custom_load = (
            type(self).load_configuration is not PersistenceMixin.load_configuration
        )
        has_custom_probe = (
            type(self)._probe_keyring is not PersistenceMixin._probe_keyring
        )
        if has_custom_load or has_custom_probe:
            self.load_configuration()
        else:
            self.load_configuration(async_secrets=True)

        if hasattr(self, "runs_page"):
            self.runs_page.refresh_history()

        if getattr(self, "_applied_theme", None) is None:
            self.apply_theme(self.theme_mode)
        connect_system_theme_changes(self.on_system_theme_changed)
        connect_screen_changes(self._on_screen_changed)

        if (
            (has_custom_load or has_custom_probe)
            and not self._probe_keyring()
            and self.app_config.secrets_provider == "keyring"
        ):
            if os.environ.get("IMMICH_GO_GUI_HEADLESS"):
                self.log.warning(
                    "OS keyring unavailable in headless mode; secrets will fall back to secrets.toml."
                )
            else:
                QMessageBox.warning(
                    self,
                    "Keyring Unavailable",
                    "The OS keyring is not available on this system.\n\n"
                    "API keys will be stored in plaintext in secrets.toml.\n"
                    "Consider installing a Secret Service provider "
                    "(GNOME Keyring, KWallet) for secure storage.",
                )

        self.stacked_widget.currentChanged.connect(self._on_main_tab_changed)

        for tab_key in self.inputs.materialized_keys():
            self._connect_tab_signals(tab_key)

        self.update_status()

        # Initialize the monitor subsystem
        self.init_monitor()
        icon_root = Path(__file__).resolve().parent.parent
        self.tray_manager = TrayManager(
            self,
            str(icon_root / "immich-go-gui.ico"),
            str(icon_root / "immich-go-gui.png"),
        )
        self.tray_manager.set_minimize_to_tray(
            self.monitor_config.monitor_enabled and self.monitor_config.minimize_to_tray
        )
        self._sync_tray_icon_style()
        self._set_launch_on_startup(bool(self.monitor_config.launch_on_startup))
        if (
            self.monitor_config.monitor_enabled
            and self.monitor_config.start_minimized
            and self.tray_manager.tray_available
        ):
            self.hide()

    def _connect_monitor_tab_signals(self) -> None:
        if getattr(self, "_monitor_signals_connected", False):
            return
        self._monitor_signals_connected = True
        self.monitor_enabled_check.toggled.connect(self._on_monitor_enabled_toggled)
        self.minimize_to_tray_check.toggled.connect(self._on_minimize_to_tray_toggled)
        self.tray_icon_style_combo.currentIndexChanged.connect(
            self._on_tray_icon_style_changed
        )
        self.launch_on_startup_check.toggled.connect(self._on_launch_on_startup_toggled)
        if hasattr(self, "_connect_monitor_widget_signals"):
            self._connect_monitor_widget_signals()

    def _on_launch_on_startup_toggled(self, enabled: bool) -> None:
        ok = self._set_launch_on_startup(enabled)
        if not ok:
            prev_enabled = not enabled
            if hasattr(self, "monitor_config"):
                self.monitor_config.launch_on_startup = prev_enabled
            if getattr(self, "_is_monitor_tab_built", lambda: False)() and hasattr(
                self, "launch_on_startup_check"
            ):
                chk = self.launch_on_startup_check
                chk.blockSignals(True)
                try:
                    chk.setChecked(prev_enabled)
                finally:
                    chk.blockSignals(False)
            detail = getattr(self, "_last_startup_error", "")
            msg = "Could not update Windows startup registration."
            if detail:
                msg += f"\n\n{detail}"
            QMessageBox.warning(self, "Startup Setting Not Changed", msg)
            return
        if hasattr(self, "monitor_config"):
            self.monitor_config.launch_on_startup = enabled
        if self._save_monitor_state() is False:
            # Revert OS registration when persisting the profile fails so
            # registry state and durable config do not silently disagree.
            rolled_back = self._set_launch_on_startup(not enabled)
            if rolled_back:
                if hasattr(self, "monitor_config"):
                    self.monitor_config.launch_on_startup = not enabled
                if getattr(self, "_is_monitor_tab_built", lambda: False)() and hasattr(
                    self, "launch_on_startup_check"
                ):
                    chk = self.launch_on_startup_check
                    chk.blockSignals(True)
                    try:
                        chk.setChecked(not enabled)
                    finally:
                        chk.blockSignals(False)
                QMessageBox.warning(
                    self,
                    "Startup Setting Not Saved",
                    "Could not save the Windows startup preference to the profile.\n\n"
                    "The Windows startup registration has been reverted.",
                )
            else:
                rollback_detail = getattr(self, "_last_startup_error", "")
                msg = (
                    "The Windows startup registration was updated, but saving the "
                    "profile preference failed, and reverting the startup entry also failed."
                )
                if rollback_detail:
                    msg += f"\n\n{rollback_detail}"
                QMessageBox.warning(self, "Startup Setting Out of Sync", msg)

    def _on_monitor_enabled_toggled(self, enabled: bool) -> None:
        self.set_monitor_enabled(enabled)
        self._sync_tray_minimize()

    def _on_minimize_to_tray_toggled(self, enabled: bool) -> None:
        self.monitor_config.minimize_to_tray = enabled
        self._sync_tray_minimize()
        self._save_monitor_state()

    def _on_tray_icon_style_changed(self) -> None:
        if getattr(self, "_is_monitor_tab_built", lambda: True)() and hasattr(
            self, "tray_icon_style_combo"
        ):
            val = self.tray_icon_style_combo.currentData()
            if val:
                self.monitor_config.tray_icon_style = val
        self._save_monitor_state()
        self._sync_tray_icon_style()

    def _sync_tray_icon_style(self) -> None:
        """Update tray icon style to colorful or monochrome."""
        if hasattr(self, "tray_manager") and hasattr(self, "monitor_config"):
            self.tray_manager.update_icon_style(
                getattr(self.monitor_config, "tray_icon_style", "colorful"),
                getattr(self, "theme_mode", None),
            )

    def _sync_tray_minimize(self) -> None:
        """Push the effective minimize-to-tray preference to the tray manager."""
        if not hasattr(self, "tray_manager"):
            return
        minimize = (
            self.minimize_to_tray_check.isChecked()
            if getattr(self, "_is_monitor_tab_built", lambda: True)()
            else bool(self.monitor_config.minimize_to_tray)
        )
        self.tray_manager.set_minimize_to_tray(
            self.monitor_config.monitor_enabled and minimize
        )

    def _shutdown_monitor_safely(self) -> None:
        """Shut down the monitor subsystem, logging (not swallowing) failures."""
        if not hasattr(self, "shutdown_monitor"):
            return
        try:
            self.shutdown_monitor()
        except Exception:
            if hasattr(self, "log"):
                self.log.exception("Monitor subsystem shutdown failed")

    def _set_launch_on_startup(self, enabled: bool) -> bool:
        """Register or remove this application from Windows startup.

        Returns True when OS registration succeeded (or is a no-op off Windows),
        False when updating the registry failed.
        """
        self._last_startup_error = ""
        if sys.platform != "win32":
            return True
        try:
            import winreg

            run_key_path = r"Software\Microsoft\Windows\CurrentVersion\Run"
            command = build_windows_startup_command()
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                run_key_path,
                0,
                winreg.KEY_SET_VALUE,
            ) as run_key:
                if enabled:
                    winreg.SetValueEx(run_key, "ImmichGoGUI", 0, winreg.REG_SZ, command)
                else:
                    try:
                        winreg.DeleteValue(run_key, "ImmichGoGUI")
                    except FileNotFoundError:
                        pass
            return True
        except OSError as exc:
            self._last_startup_error = str(exc)
            if hasattr(self, "log"):
                self.log.warning("Unable to configure Windows startup: %s", exc)
            return False

    def build_environment(self, tab_key: str | None = None) -> dict:
        if tab_key is None:
            tab_key = self._get_active_tab_key()
        server = (
            self.inputs.get("config", {}).get("server").text().strip()
            if self.inputs.get("config", {}).get("server")
            else ""
        )
        api_key = (
            self.inputs.get("config", {}).get("api_key").text().strip()
            if self.inputs.get("config", {}).get("api_key")
            else ""
        )
        from_server = (
            self.inputs.get("upload-immich", {}).get("from-server").text().strip()
            if self.inputs.get("upload-immich", {}).get("from-server")
            else ""
        )
        from_api_key = (
            self.inputs.get("upload-immich", {}).get("from-api-key").text().strip()
            if self.inputs.get("upload-immich", {}).get("from-api-key")
            else ""
        )
        return build_environment(tab_key, server, api_key, from_server, from_api_key)

    def closeEvent(self, event):
        if getattr(self, "_force_close", False):
            self._pending_close_after_cancel = False
            self._discard_config_on_deferred_close = False
            self._discarded_config_snapshot = None
            if self._cancel_active_manual_run() is False:
                # A forced close (tray Quit) defers until the run finishes;
                # the later quit intent supersedes any earlier restart, so
                # the pending restart must not survive the deferral.
                self._pending_restart_command = None
                self._pending_close_after_cancel = True
                event.ignore()
                return
            self._quit_on_deferred_close = False
            self._is_closing = True
            for loop in list(getattr(self, "_active_event_loops", ())):
                if loop.isRunning():
                    loop.quit()
            cancel_event = getattr(self, "_appimage_update_cancel", None)
            if cancel_event is not None:
                cancel_event.set()
            self._shutdown_monitor_safely()
            if hasattr(self, "log"):
                self.log.info("GUI closed")
            event.accept()
            return

        cancel_manual_on_close = False
        if hasattr(self, "has_active_manual_run") and self.has_active_manual_run():
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Icon.Question)
            box.setWindowTitle("Run In Progress")
            box.setText(
                "An immich-go command is currently running inside the Runs view."
            )
            box.setInformativeText(
                "Closing cancels the active command unless you keep the app running in the tray."
            )
            tray = getattr(self, "tray_manager", None)
            btn_tray = None
            if tray is not None and getattr(tray, "tray_available", False):
                btn_tray = box.addButton(
                    "Keep in Tray", QMessageBox.ButtonRole.AcceptRole
                )
            btn_cancel_quit = box.addButton(
                "Cancel Run && Quit", QMessageBox.ButtonRole.DestructiveRole
            )
            btn_stay = box.addButton("Don't Quit", QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(btn_stay)
            box.exec()
            clicked = box.clickedButton()
            if btn_tray is not None and clicked == btn_tray:
                self._pending_close_after_cancel = False
                self._discard_config_on_deferred_close = False
                self._discarded_config_snapshot = None
                self._quit_on_deferred_close = False
                self._pending_restart_command = None
                self.hide()
                tray.notify(
                    "Immich-Go GUI",
                    "Run continues in background. Right-click the tray icon to reopen or quit.",
                    duration_ms=3000,
                )
                event.ignore()
                return
            if clicked != btn_cancel_quit:
                self._pending_close_after_cancel = False
                self._discard_config_on_deferred_close = False
                self._discarded_config_snapshot = None
                self._quit_on_deferred_close = False
                self._pending_restart_command = None
                event.ignore()
                return
            cancel_manual_on_close = True
        elif (
            hasattr(self, "tray_manager")
            and not getattr(self, "_restart_intent", False)
            and self.tray_manager.handle_close(event)
        ):
            self._pending_restart_command = None
            return

        reply = self._prompt_save_pending_configuration("closing")
        if reply == QMessageBox.StandardButton.Cancel:
            self._pending_restart_command = None
            self._pending_close_after_cancel = False
            self._discard_config_on_deferred_close = False
            self._discarded_config_snapshot = None
            self._quit_on_deferred_close = False
            event.ignore()
            return
        if reply == QMessageBox.StandardButton.Save:
            if not self._save_pending_configuration(show_popup=False):
                self._pending_restart_command = None
                self._pending_close_after_cancel = False
                self._discard_config_on_deferred_close = False
                self._discarded_config_snapshot = None
                self._quit_on_deferred_close = False
                event.ignore()
                return

        if cancel_manual_on_close:
            self._pending_close_after_cancel = False
            self._discard_config_on_deferred_close = False
            self._discarded_config_snapshot = None
            if self._cancel_active_manual_run() is False:
                pending_box = QMessageBox(self)
                pending_box.setIcon(QMessageBox.Icon.Warning)
                pending_box.setWindowTitle("Run Finalization Pending")
                pending_box.setText(
                    "The active run was cancelled, but saving its log or history is still pending."
                )
                pending_box.setInformativeText(
                    "Wait to automatically finish closing once persistence succeeds, or force quit now."
                )
                btn_wait = pending_box.addButton(
                    "Wait && Close When Saved", QMessageBox.ButtonRole.AcceptRole
                )
                btn_force = pending_box.addButton(
                    "Force Quit Without Saving", QMessageBox.ButtonRole.DestructiveRole
                )
                pending_box.setDefaultButton(btn_wait)
                pending_box.exec()
                if pending_box.clickedButton() != btn_force:
                    if (
                        hasattr(self, "has_active_manual_run")
                        and self.has_active_manual_run()
                    ):
                        self._pending_close_after_cancel = True
                        self._discard_config_on_deferred_close = (
                            reply == QMessageBox.StandardButton.Discard
                        )
                        self._discarded_config_snapshot = (
                            (
                                self._collect_persisted_state(),
                                self._collect_server_snapshot(),
                            )
                            if reply == QMessageBox.StandardButton.Discard
                            else None
                        )
                        event.ignore()
                        return

        if not getattr(self, "_restart_intent", False):
            self._pending_restart_command = None
        self._pending_close_after_cancel = False
        self._discard_config_on_deferred_close = False
        self._discarded_config_snapshot = None
        self._quit_on_deferred_close = False
        self._is_closing = True
        for loop in list(getattr(self, "_active_event_loops", ())):
            if loop.isRunning():
                loop.quit()
        cancel_event = getattr(self, "_appimage_update_cancel", None)
        if cancel_event is not None:
            cancel_event.set()
        self._shutdown_monitor_safely()
        if hasattr(self, "log"):
            self.log.info("GUI closed")
        event.accept()
