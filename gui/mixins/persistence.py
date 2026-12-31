from pathlib import Path
from typing import cast

from PySide6.QtCore import QObject, QRunnable, QThreadPool, QTimer, Signal
from PySide6.QtWidgets import QMessageBox, QWidget

from core import (
    AppConfig,
    SecretStore,
    default_config_dir,
    default_config_path,
    default_secrets_path,
    get_config_load_warning,
    get_secret_with_fallback,
    load_config,
    save_config,
    save_secret_with_fallback,
    save_server_url,
    set_api_key,
)
from core.config_manager import _get_secret_with_source
from theme import THEME_SYSTEM, normalize_theme_mode


class _StartupSecretsSignals(QObject):
    finished = Signal(int, str, str, str, str, bool)


class _StartupSecretsTask(QRunnable):
    def __init__(
        self,
        gen: int,
        profile_name: str,
        probe_fn,
        signals: _StartupSecretsSignals,
        secrets_path: Path | None = None,
        is_closing_fn=None,
    ) -> None:
        super().__init__()
        self._gen = gen
        self._profile_name = profile_name
        self._probe_fn = probe_fn
        self._signals = signals
        self._secrets_path = secrets_path
        self._is_closing_fn = is_closing_fn

    def _is_closing(self) -> bool:
        return bool(self._is_closing_fn is not None and self._is_closing_fn())

    def run(self) -> None:
        if self._is_closing():
            return
        api_key, api_source = _get_secret_with_source(
            profile_name=self._profile_name,
            key="api_key",
            provider="keyring",
            secrets_path=self._secrets_path,
        )
        if self._is_closing():
            return
        admin_api_key, admin_source = _get_secret_with_source(
            profile_name=self._profile_name,
            key="admin_api_key",
            provider="keyring",
            secrets_path=self._secrets_path,
        )
        if self._is_closing():
            return
        keyring_api_val = api_key if api_source == "keyring" else ""
        has_keyring_entry = (api_source == "keyring") or (admin_source == "keyring")
        keyring_ok = has_keyring_entry or bool(self._probe_fn())
        if self._is_closing():
            return
        try:
            self._signals.finished.emit(
                self._gen,
                self._profile_name,
                api_key,
                admin_api_key,
                keyring_api_val,
                keyring_ok,
            )
        except RuntimeError:
            pass


class PersistenceMixin:
    def _migrate_legacy_qsettings_to_config(self):
        cfg = AppConfig()
        cfg.server_url = self.settings.value("server_url", "")
        cfg.skip_ssl = self.settings.value("skip_ssl", False, type=bool)
        cfg.theme_mode = normalize_theme_mode(
            self.settings.value("theme_mode", THEME_SYSTEM)
        )
        save_config(cfg)
        old_key = self.settings.value("api_key", "")
        if old_key:
            set_api_key(old_key, cfg)
            self.settings.remove("api_key")
            self.settings.sync()

    def load_configuration(self, *, async_secrets: bool = False):
        from core.profile_manager import migrate_single_config_to_default

        migrate_single_config_to_default()
        self.app_config = load_config()

        if not default_config_path().exists():
            legacy_root = default_config_dir() / "config.toml"
            if not legacy_root.exists():
                self._migrate_legacy_qsettings_to_config()
            self.app_config = load_config()

        config_inputs = self.inputs["config"]
        prof_name = getattr(self.app_config, "profile_name", "default")
        provider = self.app_config.secrets_provider
        self._secrets_load_gen = getattr(self, "_secrets_load_gen", 0) + 1
        loaded_keyring_api_key = ""

        if async_secrets and provider == "keyring":
            # Defer OS keyring backend discovery & D-Bus reads off the startup path.
            self._pending_secret_keys = {"api_key", "admin_api_key"}
            if not hasattr(self, "_startup_secrets_signals"):
                self._startup_secrets_signals = _StartupSecretsSignals(self)
                self._startup_secrets_signals.finished.connect(
                    self._on_startup_secrets_loaded
                )
            secrets_path = default_secrets_path(prof_name)
            load_gen = self._secrets_load_gen

            def _dispatch_secrets_task() -> None:
                if getattr(self, "_is_closing", False):
                    return
                if getattr(self, "_secrets_load_gen", 0) != load_gen:
                    return
                QThreadPool.globalInstance().start(
                    _StartupSecretsTask(
                        load_gen,
                        prof_name,
                        self._probe_keyring,
                        self._startup_secrets_signals,
                        secrets_path=secrets_path,
                        is_closing_fn=lambda: getattr(self, "_is_closing", False),
                    )
                )

            QTimer.singleShot(0, _dispatch_secrets_task)
        else:
            self._pending_secret_keys = set()
            secret_widgets = ("server", "api_key", "admin_api_key")
            for key in secret_widgets:
                widget = config_inputs.get(key)
                if widget is not None:
                    widget.blockSignals(True)
            try:
                loaded_api_key, api_source = _get_secret_with_source(
                    profile_name=prof_name,
                    key="api_key",
                    provider=provider,
                )
                if api_source == "keyring":
                    loaded_keyring_api_key = loaded_api_key
                config_inputs["api_key"].setText(loaded_api_key)

                if "admin_api_key" in config_inputs:
                    config_inputs["admin_api_key"].setText(
                        get_secret_with_fallback(
                            profile_name=prof_name,
                            key="admin_api_key",
                            provider=provider,
                        )
                    )
            finally:
                for key in secret_widgets:
                    widget = config_inputs.get(key)
                    if widget is not None:
                        widget.blockSignals(False)

        srv_widget = config_inputs.get("server")
        if srv_widget is not None:
            srv_widget.blockSignals(True)
            try:
                srv_widget.setText(self.app_config.server_url)
            finally:
                srv_widget.blockSignals(False)

        if "skip-ssl" in self.inputs["config"]:
            self.inputs["config"]["skip-ssl"].setChecked(self.app_config.skip_ssl)

        if "client_timeout_minutes" in self.inputs["config"]:
            self.inputs["config"]["client_timeout_minutes"].setValue(
                self.app_config.client_timeout_minutes
            )

        if "secret_provider" in self.inputs["config"]:
            idx = self.inputs["config"]["secret_provider"].findData(
                self.app_config.secrets_provider
            )
            if idx >= 0:
                self.inputs["config"]["secret_provider"].setCurrentIndex(idx)

        if "allow_untested_updates" in self.inputs["config"]:
            self.inputs["config"]["allow_untested_updates"].setChecked(
                self.app_config.allow_untested_updates
            )

        self.theme_mode = normalize_theme_mode(self.app_config.theme_mode)

        if hasattr(self, "_reset_password_visibility"):
            self._reset_password_visibility()
        if hasattr(self, "_reset_conn_test_state"):
            self._reset_conn_test_state()

        self.apply_theme(self.theme_mode)
        self.toggle_advanced(self.app_config.advanced_mode)

        cfg_warning = get_config_load_warning()
        if cfg_warning:
            QMessageBox.warning(cast(QWidget, self), "Configuration Reset", cfg_warning)

        self.update_window_title()
        if hasattr(self, "lbl_secrets_path_hint"):
            secrets_path_str = str(default_secrets_path(prof_name))
            self.lbl_secrets_path_hint.setText(
                f"Local secrets path: {secrets_path_str}"
            )
            self.lbl_secrets_path_hint.setToolTip(secrets_path_str)
        self._update_secret_status(api_val=loaded_keyring_api_key)
        self._mark_configuration_clean()
        self._mark_server_details_clean()

        # Load monitor tab state if available
        self._load_monitor_state()

    def _on_startup_secrets_loaded(
        self,
        gen: int,
        prof_name: str,
        api_key: str,
        admin_api_key: str,
        keyring_api_val: str,
        keyring_ok: bool,
    ) -> None:
        if getattr(self, "_is_closing", False):
            return
        if gen != getattr(self, "_secrets_load_gen", 0):
            return
        if getattr(self.app_config, "profile_name", "default") != prof_name:
            return

        pending_keys = getattr(self, "_pending_secret_keys", set())
        pending_keys.clear()

        config_inputs = self.inputs.get("config", {})
        applied_api = False
        api_widget = config_inputs.get("api_key")
        if (
            api_widget is not None
            and not api_widget.isModified()
            and not api_widget.text()
            and api_key
        ):
            api_widget.blockSignals(True)
            try:
                api_widget.setText(api_key)
                applied_api = True
            finally:
                api_widget.blockSignals(False)

        applied_admin = False
        admin_widget = config_inputs.get("admin_api_key")
        if (
            admin_widget is not None
            and not admin_widget.isModified()
            and not admin_widget.text()
            and admin_api_key
        ):
            admin_widget.blockSignals(True)
            try:
                admin_widget.setText(admin_api_key)
                applied_admin = True
            finally:
                admin_widget.blockSignals(False)

        if applied_api and hasattr(self, "_server_clean_snapshot"):
            self._server_clean_snapshot["api_key"] = api_key
        if applied_admin and hasattr(self, "_config_clean_snapshot"):
            self._config_clean_snapshot["admin_api_key"] = admin_api_key

        if getattr(self, "_api_key_saved_in_gen", None) != gen:
            self._update_secret_status(api_val=keyring_api_val)
        if hasattr(self, "update_status"):
            self.update_status()

        if not keyring_ok and self.app_config.secrets_provider == "keyring":
            self._warn_keyring_unavailable()

    def _collect_server_snapshot(self) -> dict:
        config_inputs = self.inputs.get("config", {})
        return {
            "server_url": config_inputs.get("server").text()
            if config_inputs.get("server")
            else "",
            "api_key": config_inputs.get("api_key").text().strip()
            if config_inputs.get("api_key")
            else "",
        }

    def _collect_persisted_state(self) -> dict:
        """Snapshot of application settings (track B) saved by save_configuration."""
        config_inputs = self.inputs.get("config", {})
        state = {
            "skip_ssl": config_inputs["skip-ssl"].isChecked()
            if config_inputs.get("skip-ssl")
            else False,
            "client_timeout_minutes": config_inputs["client_timeout_minutes"].value()
            if config_inputs.get("client_timeout_minutes")
            else 60,
            "secrets_provider": config_inputs["secret_provider"].currentData()
            if config_inputs.get("secret_provider")
            else "keyring",
            "allow_untested_updates": config_inputs[
                "allow_untested_updates"
            ].isChecked()
            if config_inputs.get("allow_untested_updates")
            else False,
            "theme_mode": self.theme_mode_combo.currentText()
            if hasattr(self, "theme_mode_combo")
            else normalize_theme_mode(self.theme_mode),
            "advanced_mode": bool(getattr(self, "is_advanced", False)),
            "admin_api_key": config_inputs.get("admin_api_key").text().strip()
            if config_inputs.get("admin_api_key")
            else "",
        }
        if state["secrets_provider"] is None:
            state["secrets_provider"] = "keyring"
        return state

    def _mark_configuration_clean(self) -> None:
        self._config_clean_snapshot = self._collect_persisted_state()

    def _mark_server_details_clean(self) -> None:
        self._server_clean_snapshot = self._collect_server_snapshot()

    def has_unsaved_changes(self) -> bool:
        if not hasattr(self, "_config_clean_snapshot"):
            return False
        return self._collect_persisted_state() != self._config_clean_snapshot

    def has_unsaved_server_details(self) -> bool:
        if not hasattr(self, "_server_clean_snapshot"):
            return False
        return self._collect_server_snapshot() != self._server_clean_snapshot

    def _resolve_and_save_secret(
        self,
        *,
        key: str,
        widget,
        prof_name: str,
        read_provider: str,
        write_provider: str,
        error_label: str,
    ):
        """Resolve any deferred startup read for *key*, then save it.

        Returns ``(save_result, restored)`` on success, or ``None`` if saving
        failed (after showing a critical error dialog).
        """
        value = widget.text().strip() if widget is not None else ""
        pending_keys = getattr(self, "_pending_secret_keys", set())
        restored = False
        if (
            widget is not None
            and key in pending_keys
            and not widget.isModified()
            and not value
        ):
            existing, _ = _get_secret_with_source(
                profile_name=prof_name,
                key=key,
                provider=read_provider,
            )
            pending_keys.discard(key)
            if existing:
                value = existing
                widget.blockSignals(True)
                try:
                    widget.setText(existing)
                    restored = True
                finally:
                    widget.blockSignals(False)
        else:
            pending_keys.discard(key)

        try:
            res = save_secret_with_fallback(
                profile_name=prof_name,
                key=key,
                value=value,
                provider=write_provider,
                warn_fn=self._warn_keyring_disabled_plaintext,
            )
        except OSError as exc:
            QMessageBox.critical(
                cast(QWidget, self),
                "Save Failed",
                f"Could not save {error_label}:\n{exc}",
            )
            return None
        return res, restored

    def save_server_details(self, show_popup: bool = True):
        server_url = self.inputs["config"]["server"].text()
        self.app_config.server_url = server_url
        prof_name = getattr(self.app_config, "profile_name", "default")
        cfg_path = default_config_path(prof_name)
        try:
            save_server_url(server_url, path=cfg_path, profile_name=prof_name)
        except OSError as exc:
            QMessageBox.critical(
                cast(QWidget, self),
                "Save Failed",
                f"Could not write configuration to:\n{cfg_path}\n\n{exc}",
            )
            return

        prof_name = getattr(self.app_config, "profile_name", "default")
        saved = self._resolve_and_save_secret(
            key="api_key",
            widget=self.inputs["config"]["api_key"],
            prof_name=prof_name,
            read_provider=self.app_config.secrets_provider,
            write_provider=self.app_config.secrets_provider,
            error_label="API key",
        )
        if saved is None:
            return
        res_api, restored_api = saved

        if show_popup:
            msg = "Server connection saved."
            if res_api.message:
                msg += f"\n\nNote (API Key): {res_api.message}"
            QMessageBox.information(
                cast(QWidget, self),
                "Saved",
                msg,
                QMessageBox.StandardButton.Ok,
            )
        if hasattr(self, "_network_monitor") and hasattr(
            self._network_monitor, "set_server_url"
        ):
            self._network_monitor.set_server_url(server_url)
            if (
                getattr(self, "_monitor_initialized", False)
                and getattr(
                    getattr(self, "monitor_config", None), "monitor_enabled", False
                )
                and not (
                    hasattr(self, "_is_monitor_inactive")
                    and self._is_monitor_inactive()
                )
                and hasattr(self, "_on_network_tick")
            ):
                self._network_check_gen = getattr(self, "_network_check_gen", 0) + 1
                self._on_network_tick()
        self._api_key_saved_in_gen = getattr(self, "_secrets_load_gen", 0)
        self._update_secret_status()
        self._mark_server_details_clean()
        if restored_api and hasattr(self, "update_status"):
            self.update_status()

    def _save_pending_configuration(self, show_popup: bool = False) -> bool:
        """Persist whichever configuration tracks are dirty.

        Returns True only when no track remains dirty afterwards, so a
        caller that is about to close must re-check the result.
        """
        if self.has_unsaved_server_details():
            self.save_server_details(show_popup=show_popup)
            if self.has_unsaved_server_details():
                return False
        if self.has_unsaved_changes():
            self.save_configuration(show_popup=show_popup)
        return not (self.has_unsaved_changes() or self.has_unsaved_server_details())

    def _save_from_menu(self) -> None:
        """File → Save Configuration: persist server details when dirty, then app settings."""
        if self.has_unsaved_server_details():
            self.save_server_details(show_popup=False)
            if self.has_unsaved_server_details():
                return
        self.save_configuration(show_popup=True)

    def save_configuration(self, show_popup: bool = True):
        prof_name = getattr(self.app_config, "profile_name", "default") or "default"
        # Server URL is track A; use the widget when that track is dirty, otherwise
        # keep the on-disk URL so app-settings-only saves cannot wipe credentials.
        server_was_dirty = self.has_unsaved_server_details()
        if server_was_dirty:
            self.app_config.server_url = self.inputs["config"]["server"].text()
        else:
            self.app_config.server_url = load_config(profile_name=prof_name).server_url

        if "skip-ssl" in self.inputs["config"]:
            self.app_config.skip_ssl = self.inputs["config"]["skip-ssl"].isChecked()

        if "client_timeout_minutes" in self.inputs["config"]:
            self.app_config.client_timeout_minutes = self.inputs["config"][
                "client_timeout_minutes"
            ].value()

        prev_provider = self.app_config.secrets_provider
        if "secret_provider" in self.inputs["config"]:
            self.app_config.secrets_provider = self.inputs["config"][
                "secret_provider"
            ].currentData()

        if "allow_untested_updates" in self.inputs["config"]:
            self.app_config.allow_untested_updates = self.inputs["config"][
                "allow_untested_updates"
            ].isChecked()

        if hasattr(self, "theme_mode_combo"):
            self.app_config.theme_mode = self.theme_mode_combo.currentText()

        self.app_config.advanced_mode = bool(getattr(self, "is_advanced", False))

        prof_name = getattr(self.app_config, "profile_name", "default") or "default"
        cfg_path = default_config_path(prof_name)
        try:
            save_config(self.app_config, path=cfg_path, profile_name=prof_name)
        except OSError as exc:
            QMessageBox.critical(
                cast(QWidget, self),
                "Save Failed",
                f"Could not write configuration to:\n{cfg_path}\n\n{exc}",
            )
            return

        prof_name = getattr(self.app_config, "profile_name", "default")
        saved = self._resolve_and_save_secret(
            key="admin_api_key",
            widget=self.inputs["config"].get("admin_api_key"),
            prof_name=prof_name,
            read_provider=prev_provider,
            write_provider=self.app_config.secrets_provider,
            error_label="admin API key",
        )
        if saved is None:
            return
        res_admin, restored_admin = saved

        msg = f"Configuration saved to:\n{cfg_path}"
        if res_admin.message:
            msg += f"\n\nNote (Admin Key): {res_admin.message}"

        if show_popup:
            QMessageBox.information(
                cast(QWidget, self),
                "Saved",
                msg,
                QMessageBox.StandardButton.Ok,
            )
        self._api_key_saved_in_gen = getattr(self, "_secrets_load_gen", 0)
        self._update_secret_status()
        self._mark_configuration_clean()
        if not server_was_dirty:
            self._mark_server_details_clean()
        if restored_admin and hasattr(self, "update_status"):
            self.update_status()

        # Also save monitor tab state
        self._save_monitor_state()

    def _load_monitor_state(self) -> None:
        """Load monitor tab state from saved config into the UI widgets."""
        from core.monitor_config import MonitorConfigStore

        save_timer = getattr(self, "_monitor_save_debounce", None)
        if save_timer is not None and save_timer.isActive():
            save_timer.stop()

        profile = getattr(self.app_config, "profile_name", "default")
        config = MonitorConfigStore.load(profile)
        state_lock = getattr(self, "_state_lock", None)
        if state_lock is not None:
            with state_lock:
                self.monitor_config = config
        else:
            self.monitor_config = config
        self._pending_monitor_config = config

        if getattr(self, "_monitor_initialized", False):
            self._network_check_gen = getattr(self, "_network_check_gen", 0) + 1
            self._network_pause_reason = (
                "Network paused: re-checking policy" if config.monitor_enabled else None
            )
            self._auto_pause_reason = None
            self._pending_retry = False
            if state_lock is not None:
                with state_lock:
                    self._pending_watcher_run = False
            else:
                self._pending_watcher_run = False
            if hasattr(self, "_retry_timer"):
                self._retry_timer.stop()
            watcher = getattr(self, "_watcher", None)
            if watcher is not None:
                watcher.stop()
                watcher.config = config
            if getattr(self, "_network_monitor", None) is not None:
                from core.network_awareness import NetworkMonitor

                self._network_monitor = NetworkMonitor(
                    config.network_policy,
                    config.allowed_ssids,
                    server_url=getattr(self.app_config, "server_url", ""),
                )
            if (
                getattr(self, "monitor_state", None) is not None
                or config.monitor_enabled
            ):
                from core.monitor_state import MonitorStateStore

                loaded_state = MonitorStateStore.load(profile)
                if state_lock is not None:
                    with state_lock:
                        self.monitor_state = loaded_state
                        self._monitor_state_owner = profile
                        self._monitor_state_gen = (
                            getattr(self, "_monitor_state_gen", 0) + 1
                        )
                else:
                    self.monitor_state = loaded_state
                    self._monitor_state_owner = profile
                    self._monitor_state_gen = getattr(self, "_monitor_state_gen", 0) + 1
            else:
                if state_lock is not None:
                    with state_lock:
                        self._monitor_state_owner = profile
                        self._monitor_state_gen = (
                            getattr(self, "_monitor_state_gen", 0) + 1
                        )
                else:
                    self._monitor_state_owner = profile
                    self._monitor_state_gen = getattr(self, "_monitor_state_gen", 0) + 1
            self._configure_monitor_activation()
            if hasattr(self, "_sync_auto_pause_state"):
                self._sync_auto_pause_state()
            from core.monitor_config import MonitorConfig

            self._applied_monitor_config = MonitorConfig.from_dict(config.to_dict())

        if not getattr(self, "_is_monitor_tab_built", lambda: True)():
            saved_adv = config.advanced_state
            self._pending_monitor_advanced_state = (
                dict(saved_adv) if isinstance(saved_adv, dict) else {}
            )
            if hasattr(self, "_sync_tray_minimize"):
                self._sync_tray_minimize()
            if hasattr(self, "_sync_tray_icon_style"):
                self._sync_tray_icon_style()
            if hasattr(self, "_set_launch_on_startup"):
                self._set_launch_on_startup(bool(config.launch_on_startup))
            return

        self._apply_monitor_config_to_widgets(config)

    def _apply_monitor_config_to_widgets(self, config) -> None:
        """Populate Monitor tab widgets from *config*."""
        monitor_data = config.to_dict()
        monitor_inputs = self.inputs.get("monitor", {})

        # Block signals while restoring so handlers never run with a mix of
        # old/new profile values (profile switch would otherwise write stale
        # widgets into the new profile's monitor_config.json).
        blocked = [w for w in monitor_inputs.values() if hasattr(w, "blockSignals")]
        if hasattr(self, "schedule_group"):
            blocked.append(self.schedule_group)
            blocked.extend(self.schedule_group.findChildren(QWidget))
        for widget in blocked:
            widget.blockSignals(True)
        try:
            if (
                "monitor_enabled" in monitor_data
                and "monitor_enabled" in monitor_inputs
            ):
                monitor_inputs["monitor_enabled"].setChecked(
                    monitor_data["monitor_enabled"]
                )
            if (
                "minimize_to_tray" in monitor_data
                and "minimize_to_tray" in monitor_inputs
            ):
                monitor_inputs["minimize_to_tray"].setChecked(
                    monitor_data["minimize_to_tray"]
                )
            if (
                "start_minimized" in monitor_data
                and "start_minimized" in monitor_inputs
            ):
                monitor_inputs["start_minimized"].setChecked(
                    monitor_data["start_minimized"]
                )
            if (
                "launch_on_startup" in monitor_data
                and "launch_on_startup" in monitor_inputs
            ):
                monitor_inputs["launch_on_startup"].setChecked(
                    monitor_data["launch_on_startup"]
                )

            # Restore folder list
            if hasattr(self, "folder_list"):
                self.folder_list.set_folders(monitor_data.get("folders", []))

            # Restore schedule: translate MonitorConfig keys to ScheduleGroup
            # keys at the persistence boundary.
            if hasattr(self, "schedule_group"):
                schedule_values = {
                    "weekly_enabled": monitor_data.get("scheduled_weekly_enabled"),
                    "weekly_day": monitor_data.get("weekly_day"),
                    "weekly_hour": monitor_data.get("weekly_hour"),
                    "weekly_minute": monitor_data.get("weekly_minute"),
                    "monthly_enabled": monitor_data.get("scheduled_monthly_enabled"),
                    "monthly_day": monitor_data.get("monthly_rescan_day"),
                    "monthly_hour": monitor_data.get("monthly_rescan_hour"),
                    "monthly_minute": monitor_data.get("monthly_rescan_minute"),
                }
                self.schedule_group.set_values(
                    {k: v for k, v in schedule_values.items() if v is not None}
                )

            # Restore options
            if "concurrency" in monitor_data and "concurrency" in monitor_inputs:
                monitor_inputs["concurrency"].setValue(monitor_data["concurrency"])
            if "days_back" in monitor_data and "days_back" in monitor_inputs:
                monitor_inputs["days_back"].setValue(monitor_data["days_back"])
            if (
                "watcher_debounce_seconds" in monitor_data
                and "debounce" in monitor_inputs
            ):
                monitor_inputs["debounce"].setValue(
                    monitor_data["watcher_debounce_seconds"]
                )
            if (
                "file_watcher_enabled" in monitor_data
                and "file_watcher_enabled" in monitor_inputs
            ):
                monitor_inputs["file_watcher_enabled"].setChecked(
                    monitor_data["file_watcher_enabled"]
                )

            # Restore network policy by item data, never by display text.
            if "network_policy" in monitor_data and "network_policy" in monitor_inputs:
                idx = monitor_inputs["network_policy"].findData(
                    monitor_data["network_policy"]
                )
                if idx >= 0:
                    monitor_inputs["network_policy"].setCurrentIndex(idx)

            if (
                "tray_icon_style" in monitor_data
                and "tray_icon_style" in monitor_inputs
            ):
                idx = monitor_inputs["tray_icon_style"].findData(
                    monitor_data["tray_icon_style"]
                )
                if idx >= 0:
                    monitor_inputs["tray_icon_style"].setCurrentIndex(idx)

            if "allowed_ssids" in monitor_data and "allowed_ssids" in monitor_inputs:
                ssids = monitor_data["allowed_ssids"]
                if isinstance(ssids, list):
                    ssids = ", ".join(ssids)
                monitor_inputs["allowed_ssids"].setText(ssids)

            saved_adv = monitor_data.get("advanced_state", {})
            adv_container = getattr(self, "adv_rows", {})
            is_mat = getattr(adv_container, "is_materialized", None)
            if is_mat is not None and not is_mat("monitor"):
                self._pending_monitor_advanced_state = (
                    dict(saved_adv) if isinstance(saved_adv, dict) else {}
                )
            else:
                mon_rows = adv_container.get("monitor", {})
                saved_adv_dict = saved_adv if isinstance(saved_adv, dict) else {}
                for key, row in mon_rows.items():
                    if key in saved_adv_dict:
                        row.set_state(saved_adv_dict[key])
                    else:
                        row.set_state({"enabled": False, "value": row.def_.default})
                if hasattr(self, "_refilter_advanced_flags"):
                    self._refilter_advanced_flags("monitor")
                if hasattr(self, "btn_run") and hasattr(self, "update_status"):
                    self.update_status()
        finally:
            for widget in blocked:
                widget.blockSignals(False)

        # Re-apply the intended final state once, with signals unblocked.
        if hasattr(self, "_sync_ssid_visibility"):
            self._sync_ssid_visibility()
        if hasattr(self, "_sync_tray_minimize"):
            self._sync_tray_minimize()
        if hasattr(self, "_sync_tray_icon_style"):
            self._sync_tray_icon_style()
        if hasattr(self, "_set_launch_on_startup") and "launch_on_startup" in (
            monitor_inputs
        ):
            self._set_launch_on_startup(monitor_inputs["launch_on_startup"].isChecked())

        if hasattr(self, "_refresh_watcher_status"):
            self._refresh_watcher_status()

    def _save_monitor_state(self, *, reactivate: bool = True) -> bool:
        """Save monitor tab state from the UI widgets to config.

        Returns True when persistence succeeded (or nothing needed saving),
        False when saving failed.
        """
        if not getattr(self, "_is_monitor_tab_built", lambda: True)():
            cfg = getattr(self, "monitor_config", None)
            if cfg is None:
                return True
            try:
                from core.monitor_config import MonitorConfigStore

                profile = getattr(self.app_config, "profile_name", "default")
                pending = getattr(self, "_pending_monitor_advanced_state", None)
                if isinstance(pending, dict):
                    cfg.advanced_state = dict(pending)
                MonitorConfigStore.save(cfg, profile)
            except (OSError, TypeError, ValueError):
                if hasattr(self, "log"):
                    self.log.exception("Failed to save monitor configuration")
                return False
            return True

        monitor_data = {}

        # Folders
        if hasattr(self, "folder_list"):
            monitor_data["folders"] = self.folder_list.get_folders()

        # Schedule: translate ScheduleGroup keys to MonitorConfig keys at
        # the persistence boundary.
        if hasattr(self, "schedule_group"):
            schedule = self.schedule_group.get_values()
            monitor_data["scheduled_weekly_enabled"] = schedule["weekly_enabled"]
            monitor_data["weekly_day"] = schedule["weekly_day"]
            monitor_data["weekly_hour"] = schedule["weekly_hour"]
            monitor_data["weekly_minute"] = schedule["weekly_minute"]
            monitor_data["scheduled_monthly_enabled"] = schedule["monthly_enabled"]
            monitor_data["monthly_rescan_day"] = schedule["monthly_day"]
            monitor_data["monthly_rescan_hour"] = schedule["monthly_hour"]
            monitor_data["monthly_rescan_minute"] = schedule["monthly_minute"]

        # Options
        monitor_inputs = self.inputs.get("monitor", {})
        if "concurrency" in monitor_inputs:
            monitor_data["concurrency"] = monitor_inputs["concurrency"].value()
        if "days_back" in monitor_inputs:
            monitor_data["days_back"] = monitor_inputs["days_back"].value()
        if "debounce" in monitor_inputs:
            monitor_data["watcher_debounce_seconds"] = monitor_inputs[
                "debounce"
            ].value()
        if "file_watcher_enabled" in monitor_inputs:
            monitor_data["file_watcher_enabled"] = monitor_inputs[
                "file_watcher_enabled"
            ].isChecked()
        if "monitor_enabled" in monitor_inputs:
            monitor_data["monitor_enabled"] = monitor_inputs[
                "monitor_enabled"
            ].isChecked()
        if "minimize_to_tray" in monitor_inputs:
            monitor_data["minimize_to_tray"] = monitor_inputs[
                "minimize_to_tray"
            ].isChecked()
        if "start_minimized" in monitor_inputs:
            monitor_data["start_minimized"] = monitor_inputs[
                "start_minimized"
            ].isChecked()
        if "launch_on_startup" in monitor_inputs:
            monitor_data["launch_on_startup"] = monitor_inputs[
                "launch_on_startup"
            ].isChecked()
        if "tray_icon_style" in monitor_inputs:
            style_val = monitor_inputs["tray_icon_style"].currentData()
            if style_val:
                monitor_data["tray_icon_style"] = style_val

        # Network: read the policy value from item data, never display text.
        if "network_policy" in monitor_inputs:
            policy_value = monitor_inputs["network_policy"].currentData()
            if policy_value:
                monitor_data["network_policy"] = policy_value
        if "allowed_ssids" in monitor_inputs:
            ssids_text = monitor_inputs["allowed_ssids"].text().strip()
            monitor_data["allowed_ssids"] = [
                s.strip() for s in ssids_text.split(",") if s.strip()
            ]

        adv_container = getattr(self, "adv_rows", {})
        is_mat = getattr(adv_container, "is_materialized", None)
        if is_mat is not None and not is_mat("monitor"):
            pending = getattr(self, "_pending_monitor_advanced_state", None)
            if isinstance(pending, dict):
                monitor_data["advanced_state"] = dict(pending)
                if hasattr(self, "monitor_config"):
                    self.monitor_config.advanced_state = dict(pending)
        else:
            advanced_rows = adv_container.get("monitor")
            if advanced_rows is not None:
                advanced_state = {}
                for key, row in advanced_rows.items():
                    state = row.state()
                    if getattr(getattr(row, "def_", None), "secret_env", None):
                        state = {"enabled": False, "value": ""}
                    advanced_state[key] = state
                monitor_data["advanced_state"] = advanced_state
                if hasattr(self, "monitor_config"):
                    self.monitor_config.advanced_state = advanced_state

        # Merge with the active profile so UI-only saves do not erase monitor fields.
        try:
            from core.monitor_config import MonitorConfig, MonitorConfigStore

            profile = getattr(self.app_config, "profile_name", "default")
            existing = MonitorConfigStore.load(profile).to_dict()
            config = MonitorConfig.from_dict({**existing, **monitor_data})
            MonitorConfigStore.save(config, profile)
        except (OSError, TypeError, ValueError):
            if hasattr(self, "log"):
                self.log.exception("Failed to save monitor configuration")
            return False

        # Keep the in-memory config and background services in sync with
        # what was just persisted.  Compare against the last config applied
        # to background services (not self.monitor_config, which UI handlers
        # may have mutated in place before saving).
        if hasattr(self, "monitor_config"):
            prev_cfg = getattr(self, "_applied_monitor_config", None)
            state_lock = getattr(self, "_state_lock", None)
            if state_lock is not None:
                with state_lock:
                    self.monitor_config = config
            else:
                self.monitor_config = config
            if getattr(self, "_watcher", None) is not None:
                self._watcher.config = config

            watcher_changed = prev_cfg is None or (
                prev_cfg.monitor_enabled != config.monitor_enabled
                or prev_cfg.file_watcher_enabled != config.file_watcher_enabled
                or list(prev_cfg.folders) != list(config.folders)
                or prev_cfg.watcher_debounce_seconds != config.watcher_debounce_seconds
                or prev_cfg.folder_filters != config.folder_filters
            )
            activity_changed = prev_cfg is None or (
                prev_cfg.monitor_enabled != config.monitor_enabled
                or prev_cfg.activity != config.activity
            )
            network_changed = prev_cfg is None or (
                prev_cfg.monitor_enabled != config.monitor_enabled
                or prev_cfg.network_policy != config.network_policy
                or set(prev_cfg.allowed_ssids) != set(config.allowed_ssids)
            )

            net_mon = getattr(self, "_network_monitor", None)
            if network_changed:
                self._network_check_gen = getattr(self, "_network_check_gen", 0) + 1
                if net_mon is not None and hasattr(net_mon, "update_policy"):
                    net_mon.update_policy(
                        config.network_policy,
                        config.allowed_ssids,
                        server_url=getattr(self.app_config, "server_url", ""),
                    )
                if reactivate and config.monitor_enabled:
                    # Invalidate any previously cached allow decision immediately
                    # until a fresh check completes against the updated policy.
                    self._network_pause_reason = "Network paused: re-checking policy"
                    if hasattr(self, "_sync_auto_pause_state"):
                        self._sync_auto_pause_state()
                    if hasattr(self, "_on_network_tick"):
                        self._on_network_tick()

            if reactivate and hasattr(self, "_configure_monitor_activation"):
                enabled_changed = (
                    prev_cfg is None
                    or prev_cfg.monitor_enabled != config.monitor_enabled
                )
                if enabled_changed or watcher_changed or activity_changed:
                    self._configure_monitor_activation(
                        restart_watcher=watcher_changed,
                        restart_activity=activity_changed,
                    )
                self._applied_monitor_config = MonitorConfig.from_dict(config.to_dict())
        return True

    def _probe_keyring(self) -> bool:
        """One-time check: can we actually talk to the keyring?"""
        from core.config_manager import _keyring_disabled

        if _keyring_disabled():
            return False
        try:
            import keyring

            keyring.get_password("immich-go-gui-probe", "probe")
            return True
        except Exception:
            return False

    def _warn_keyring_unavailable(self) -> None:
        """Warn when the OS keyring is unavailable and secrets fall back to file."""
        import os

        if os.environ.get("IMMICH_GO_GUI_HEADLESS"):
            self.log.warning(
                "OS keyring unavailable in headless mode; secrets will fall back to secrets.toml."
            )
            return
        QMessageBox.warning(
            cast(QWidget, self),
            "Keyring Unavailable",
            "The OS keyring is not available on this system.\n\n"
            "API keys will be stored in plaintext in secrets.toml.\n"
            "Consider installing a Secret Service provider "
            "(GNOME Keyring, KWallet) for secure storage.",
        )

    def _warn_keyring_disabled_plaintext(self, message: str) -> None:
        """Warn before storing secrets in plaintext while keyring is disabled."""
        import os

        if os.environ.get("IMMICH_GO_GUI_HEADLESS"):
            if hasattr(self, "log"):
                self.log.warning(message)
            return
        QMessageBox.warning(
            cast(QWidget, self),
            "Keyring Disabled",
            message,
        )

    def _secrets_file_has_key(self) -> bool:
        from core.config_manager import load_secrets

        prof = getattr(self.app_config, "profile_name", "default")
        return bool(load_secrets(default_secrets_path(prof)).get("api_key"))

    def _update_secret_status(self, *, api_val: str | None = None):
        """Shows whether secrets are in keyring or file fallback."""
        if not hasattr(self, "lbl_secret_status"):
            return
        prof = getattr(self.app_config, "profile_name", "default")
        provider = self.app_config.secrets_provider
        if api_val is None:
            api_val = (
                SecretStore.get_secret(prof, "api_key") if provider == "keyring" else ""
            )
        if provider == "keyring" and api_val:
            self.lbl_secret_status.setText("Secrets stored in OS keyring")
            self.lbl_secret_status.setStyleSheet("color: #22C55E;")
        elif provider == "config" or (not api_val and self._secrets_file_has_key()):
            self.lbl_secret_status.setText(
                "Secrets stored in plaintext secrets.toml — prefer OS keyring"
            )
            self.lbl_secret_status.setStyleSheet("color: #E5C07B;")
        else:
            self.lbl_secret_status.setText("")

    def _prompt_save_pending_configuration(
        self, context: str
    ) -> QMessageBox.StandardButton | None:
        """Single save prompt when any configuration track is dirty."""
        server_dirty = self.has_unsaved_server_details()
        app_dirty = self.has_unsaved_changes()
        if not server_dirty and not app_dirty:
            return None

        if server_dirty and app_dirty:
            body = (
                f"Server connection and other settings changed. Save before {context}?"
            )
        elif server_dirty:
            body = (
                "Server URL or API key changed. "
                f"Save connection details before {context}?"
            )
        else:
            body = f"Theme, timeout, or other settings changed. Save before {context}?"

        return QMessageBox.question(
            cast(QWidget, self),
            "Save configuration?",
            body,
            QMessageBox.StandardButton.Save
            | QMessageBox.StandardButton.Discard
            | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Save,
        )
