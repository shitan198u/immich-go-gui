from PySide6.QtCore import QEvent, QSize, QTimer

from theme import (
    THEME_SYSTEM,
    apply_application_theme,
    clear_icon_cache,
    load_themed_icon,
    normalize_theme_mode,
)


class ThemeMixin:
    def apply_theme(self, mode=None, *, force: bool = False):
        if mode is None:
            mode = getattr(self, "theme_mode", THEME_SYSTEM)
        mode = normalize_theme_mode(mode)
        self.theme_mode = mode
        if hasattr(self, "settings"):
            self.settings.setValue("theme_mode", mode)
        if hasattr(self, "theme_mode_combo"):
            self.theme_mode_combo.blockSignals(True)
            self.theme_mode_combo.setCurrentText(mode)
            self.theme_mode_combo.blockSignals(False)
        resolved = (
            apply_application_theme(mode, force=force)
            if force
            else apply_application_theme(mode)
        )
        prev_theme = getattr(self, "_applied_theme", None)
        prev_mode = getattr(self, "_applied_theme_mode", None)
        if not force and prev_theme == resolved and prev_mode == mode:
            return
        self._applied_theme = resolved
        self._applied_theme_mode = mode
        self.refresh_sidebar_icons(resolved)
        if getattr(self, "_is_monitor_tab_built", lambda: True)():
            self._refresh_monitor_widgets_theme()
        if hasattr(self, "runs_page") and hasattr(self.runs_page, "refresh_theme"):
            self.runs_page.refresh_theme(resolved)
        self.update()

    def _refresh_monitor_widgets_theme(self) -> None:
        if hasattr(self, "activity_feed") and hasattr(
            self.activity_feed, "refresh_theme"
        ):
            self.activity_feed.refresh_theme()
        if hasattr(self, "progress_card") and hasattr(
            self.progress_card, "refresh_theme"
        ):
            self.progress_card.refresh_theme()

    def refresh_sidebar_icons(self, theme: str):
        if not hasattr(self, "btn_config"):
            return
        nav_buttons = [
            self.btn_config,
            self.btn_upload,
            self.btn_archive,
            self.btn_stack,
            self.btn_monitor,
        ]
        if hasattr(self, "btn_runs"):
            nav_buttons.append(self.btn_runs)
        for btn in nav_buttons:
            if hasattr(btn, "icon_name") and btn.icon_name:
                btn.setIcon(load_themed_icon(btn.icon_name, theme))
                btn.setIconSize(QSize(18, 18))
        if hasattr(self, "profile_icon_label"):
            self.profile_icon_label.setPixmap(
                load_themed_icon("user", theme).pixmap(18, 18)
            )
        if hasattr(self, "profile_chevron_label"):
            self.profile_chevron_label.setPixmap(
                load_themed_icon("chevron-down", theme).pixmap(14, 14)
            )
        themed_actions = getattr(self, "_themed_actions", None)
        if themed_actions:
            alive_actions = []
            for action in themed_actions:
                try:
                    icon_name = getattr(action, "icon_name", None)
                    if icon_name:
                        action.setIcon(load_themed_icon(icon_name, theme))
                    alive_actions.append(action)
                except RuntimeError:
                    # Underlying C++ QAction was destroyed with its parent widget.
                    pass
            if len(alive_actions) != len(themed_actions):
                self._themed_actions = alive_actions
        if hasattr(self, "tray_manager") and hasattr(self, "monitor_config"):
            self.tray_manager.update_icon_style(
                getattr(self.monitor_config, "tray_icon_style", "colorful"),
                theme,
            )

    def on_system_theme_changed(self):
        if getattr(self, "theme_mode", THEME_SYSTEM) == THEME_SYSTEM:
            QTimer.singleShot(0, lambda: self.apply_theme(THEME_SYSTEM))

    def _on_screen_changed(self):
        clear_icon_cache()
        resolved = apply_application_theme(self.theme_mode)
        self.refresh_sidebar_icons(resolved)

    def event(self, e):
        if e.type() == QEvent.Type.ThemeChange:
            if getattr(self, "theme_mode", THEME_SYSTEM) == THEME_SYSTEM:
                QTimer.singleShot(0, lambda: self.apply_theme(THEME_SYSTEM))
        return super().event(e)
