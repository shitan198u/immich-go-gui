"""System tray icon for the Monitor subsystem.

Provides a QSystemTrayIcon with status-aware icons, context menu,
balloon notifications, and minimize-to-tray behavior.
"""

from pathlib import Path

from PySide6.QtGui import QAction, QIcon
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon
from shiboken6 import isValid

TRAY_ICON_STYLE_OPTIONS = [
    ("Colorful (Default)", "colorful"),
    ("Monochrome - Auto (System)", "monochrome-system"),
    ("Monochrome - Light Taskbar", "monochrome-light"),
    ("Monochrome - Dark Taskbar", "monochrome-dark"),
]


class TrayManager:
    """Manages the system tray icon and its context menu."""

    def __init__(self, window, app_icon_path: str = "", fallback_icon_path: str = ""):
        self._window = window
        self._app_icon_path = app_icon_path
        self._fallback_icon_path = fallback_icon_path
        self._icon_style = "colorful"
        self._is_shutdown = False
        self._app_icon = self._resolve_icon(app_icon_path, fallback_icon_path)
        self._applied_tray_icon_key: tuple[str, str | None] | None = (
            ("colorful", None)
            if self._app_icon is not None and not self._app_icon.isNull()
            else None
        )

        self.tray_available = bool(
            QSystemTrayIcon.isSystemTrayAvailable()
            and self._app_icon is not None
            and not self._app_icon.isNull()
        )

        self._tray = QSystemTrayIcon(window)
        if self._app_icon:
            self._tray.setIcon(self._app_icon)

        self._tray.setToolTip("Immich-Go GUI — Idle")

        # Context menu
        self._menu = QMenu()
        self._status_action = QAction("Status: Idle")
        self._status_action.setEnabled(False)
        self._menu.addAction(self._status_action)
        self._menu.addSeparator()

        self._open_action = QAction("Open Immich-Go GUI")
        self._open_action.triggered.connect(self._show_window)
        self._menu.addAction(self._open_action)

        self._menu.addSeparator()

        # Tray Icon Style Submenu
        self._style_menu = QMenu("Tray Icon Style", self._menu)
        from PySide6.QtGui import QActionGroup

        self._style_group = QActionGroup(self._style_menu)
        self._style_group.setExclusive(True)

        styles = [
            ("Colorful (Default)", "colorful"),
            ("Monochrome - Auto (System)", "monochrome-system"),
            ("Monochrome - Light Taskbar", "monochrome-light"),
            ("Monochrome - Dark Taskbar", "monochrome-dark"),
        ]

        self._style_actions: dict[str, QAction] = {}
        for label, style_key in styles:
            action = QAction(label, self._style_menu)
            action.setCheckable(True)
            if style_key == "colorful":
                action.setChecked(True)
            action.setData(style_key)
            action.triggered.connect(
                lambda _, k=style_key: self._on_menu_style_triggered(k)
            )
            self._style_group.addAction(action)
            self._style_menu.addAction(action)
            self._style_actions[style_key] = action

        self._menu.addMenu(self._style_menu)

        self._menu.addSeparator()
        self._quit_action = QAction("Quit")
        self._quit_action.triggered.connect(self._quit_app)
        self._menu.addAction(self._quit_action)

        self._tray.setContextMenu(self._menu)
        self._tray.activated.connect(self._on_tray_activated)

        # A QSystemTrayIcon without an icon is invisible on Windows, and on
        # platforms without a system tray show() is pointless.  Only show
        # when the tray is actually available and an icon was resolved.
        if self.tray_available:
            self._tray.show()

    def _on_menu_style_triggered(self, style_key: str) -> None:
        """Handle selection of tray icon style directly from the tray right-click menu."""
        self.update_icon_style(style_key)
        if hasattr(self._window, "monitor_config"):
            self._window.monitor_config.tray_icon_style = style_key
        if getattr(self._window, "_is_monitor_tab_built", lambda: False)() and hasattr(
            self._window, "tray_icon_style_combo"
        ):
            combo = self._window.tray_icon_style_combo
            combo.blockSignals(True)
            idx = combo.findData(style_key)
            if idx >= 0:
                combo.setCurrentIndex(idx)
            combo.blockSignals(False)
        if hasattr(self._window, "_save_monitor_state"):
            self._window._save_monitor_state()

    def _refresh_tray_availability(self) -> None:
        self.tray_available = bool(
            QSystemTrayIcon.isSystemTrayAvailable()
            and self._app_icon is not None
            and not self._app_icon.isNull()
        )

    def update_icon_style(
        self, style: str = "colorful", active_theme: str | None = None
    ) -> None:
        """Update tray icon to colorful or themed monochrome mode."""
        self._icon_style = style
        if getattr(self, "_is_shutdown", False) or not isValid(self._tray):
            return
        style_actions = getattr(self, "_style_actions", {})
        action = style_actions.get(style)
        if action is not None and isValid(action):
            action.setChecked(True)
        if style == "colorful":
            key: tuple[str, str | None] = ("colorful", None)
            if getattr(self, "_applied_tray_icon_key", None) == key:
                self._refresh_tray_availability()
                return
            icon = self._resolve_icon(self._app_icon_path, self._fallback_icon_path)
        else:
            from theme import detect_system_theme, load_themed_icon

            if style == "monochrome-light":
                theme = "light"
            elif style == "monochrome-dark":
                theme = "dark"
            else:
                theme = (
                    active_theme
                    if active_theme in ("light", "dark")
                    else detect_system_theme()
                )
            key = (style, theme)
            if getattr(self, "_applied_tray_icon_key", None) == key:
                self._refresh_tray_availability()
                return
            icon = load_themed_icon("app-monochrome", theme)
            if not icon or icon.isNull():
                icon = self._resolve_icon(self._app_icon_path, self._fallback_icon_path)

        self._applied_tray_icon_key = key
        if icon and not icon.isNull():
            self._app_icon = icon
            self._tray.setIcon(icon)

        self._refresh_tray_availability()

    @staticmethod
    def _resolve_icon(app_icon_path: str, fallback_icon_path: str) -> QIcon | None:
        """Resolve the tray icon, falling back so it is never icon-less."""
        for candidate in (app_icon_path, fallback_icon_path):
            if candidate and Path(candidate).is_file():
                return QIcon(candidate)
        app_icon = QApplication.windowIcon()
        if app_icon and not app_icon.isNull():
            return app_icon
        return None

    def set_status(self, text: str) -> None:
        """Update tray tooltip and status menu item."""
        if getattr(self, "_is_shutdown", False) or not isValid(self._tray):
            return
        if isValid(self._status_action):
            self._status_action.setText(f"Status: {text}")
        self._tray.setToolTip(f"Immich-Go GUI — {text}")

    def set_minimize_to_tray(self, enabled: bool) -> None:
        """Enable or disable minimize-to-tray behavior."""
        self._minimize_to_tray = bool(enabled and self.tray_available)

    def notify(
        self,
        title: str,
        message: str,
        *,
        warning: bool = False,
        duration_ms: int = 4000,
    ) -> bool:
        """Show a system tray balloon notification when the tray is active."""
        if (
            getattr(self, "_is_shutdown", False)
            or not getattr(self, "tray_available", False)
            or not isValid(self._tray)
        ):
            return False
        icon = (
            QSystemTrayIcon.MessageIcon.Warning
            if warning
            else QSystemTrayIcon.MessageIcon.Information
        )
        self._tray.showMessage(title, message, icon, duration_ms)
        return True

    def handle_close(self, event) -> bool:
        """Handle window close event. Returns True if handled (i.e., hidden to tray)."""
        if self._minimize_to_tray:
            self._window.hide()
            self.notify(
                "Immich-Go GUI",
                "Minimized to tray. Right-click the tray icon to quit.",
                duration_ms=3000,
            )
            event.ignore()
            return True
        return False

    def _show_window(self) -> None:
        """Show and raise the main window."""
        self._window.show()
        self._window.raise_()
        self._window.activateWindow()

    def _quit_app(self) -> None:
        """Quit the application."""
        # Force close flag to skip confirmation
        self._window._force_close = True
        self._window._quit_on_deferred_close = True
        try:
            closed = self._window.close()
        finally:
            self._window._force_close = False
        if closed:
            self._window._quit_on_deferred_close = False
            app = QApplication.instance()
            if app is not None:
                app.quit()

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        """Handle tray icon click/double-click."""
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            self._show_window()

    def shutdown(self) -> None:
        """Clean up the tray icon."""
        self._is_shutdown = True
        if hasattr(self, "_style_actions"):
            self._style_actions.clear()
        if isValid(self._tray):
            self._tray.hide()
            menu = self._tray.contextMenu()
            if menu is not None:
                self._tray.setContextMenu(None)
                if isValid(menu):
                    menu.deleteLater()
