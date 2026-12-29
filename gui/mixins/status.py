from core import (
    SERVER_REQUIRED_TABS,
    SERVERLESS_TABS,
    ValidationResult,
    collect_safety_warnings,
    normalize_server_url,
    validate_state,
    validate_state_light,
)
from core.validation import validate_server_url


def _validate_config_server_url(raw_url: str) -> str | None:
    """Return an inline validation message for a non-empty Config server URL."""
    clean = raw_url.strip()
    if not clean:
        return None
    if (
        "://" not in clean
        and "." not in clean
        and ":" not in clean
        and clean.lower() != "localhost"
    ):
        return (
            "Enter a valid server URL (e.g. http://localhost:2283 or "
            "https://immich.example.com)."
        )
    ok, err = validate_server_url(normalize_server_url(clean))
    return None if ok else (err or "Invalid server URL format")


class StatusMixin:
    def _validate_inputs_impl(self, *, light: bool) -> ValidationResult:
        tab_key = self._get_active_tab_key()
        if tab_key == "config":
            res = ValidationResult()
            config_state = self._collect_config_state()
            err = _validate_config_server_url(str(config_state.get("server", "")))
            if err:
                res.errors.append(err)
                res.field_errors["server"] = err
            return res

        config_state = self._collect_config_state()
        tab_state = self._collect_tab_state(tab_key)
        advanced_state = self._collect_advanced_state(tab_key)

        validator = validate_state_light if light else validate_state
        base = validator(
            tab_key=tab_key,
            config_state=config_state,
            tab_state=tab_state,
        )

        from core.advanced_flags import validate_advanced_state

        adv = validate_advanced_state(tab_key, advanced_state)

        base.errors.extend(adv.errors)
        base.warnings.extend(adv.warnings)
        if light:
            base.warnings.extend(
                collect_safety_warnings(
                    tab_key, config_state, advanced_state, tab_state=tab_state
                )
            )
        return base

    def validate_inputs(self) -> ValidationResult:
        return self._validate_inputs_impl(light=False)

    def validate_inputs_light(self) -> ValidationResult:
        return self._validate_inputs_impl(light=True)

    def _reset_conn_test_state(self):
        self._last_conn_test_ok = None
        self._conn_test_gen = getattr(self, "_conn_test_gen", 0) + 1
        debounce = getattr(self, "_conn_test_debounce", None)
        if debounce is not None:
            debounce.stop()
        self._schedule_status_update()

    def _schedule_status_update(self):
        self._status_debounce.start()

    def update_status(self):
        """Immediate status refresh for programmatic calls (tab switches, run state)."""
        self._do_update_status()

    def _do_update_status(self):
        is_running = bool(
            hasattr(self, "has_active_manual_run") and self.has_active_manual_run()
        )
        validation = self.validate_inputs_light()
        active_tab = self._get_active_tab_key()
        self._apply_field_errors(active_tab, validation.field_errors)

        if hasattr(self, "btn_view_run"):
            self.btn_view_run.setVisible(is_running)

        if is_running:
            self.lbl_running_warning.setVisible(True)
            self.btn_run.setEnabled(False)
            self.btn_dry_run.setEnabled(False)
        else:
            self.lbl_running_warning.setVisible(False)

        last_test = getattr(self, "_last_conn_test_ok", None)
        srv_widget = self.inputs.get("config", {}).get("server")
        api_widget = self.inputs.get("config", {}).get("api_key")
        srv_text = srv_widget.text().strip() if srv_widget else ""
        key_text = api_widget.text().strip() if api_widget else ""

        if active_tab in SERVERLESS_TABS:
            self.status_card.set_server("ok", "Server: Not needed (local)")
        elif last_test is False and active_tab in ("config", *SERVER_REQUIRED_TABS):
            self.status_card.set_server("err", "Server: Connection Failed")
        elif last_test is True:
            self.status_card.set_server("ok", "Server: Connected")
        elif srv_text and key_text:
            self.status_card.set_server("ok", "Server: Configured")
        else:
            self.status_card.set_server("err", "Server: Not Set")

        # Enable/disable footer action buttons and update concise footer readiness chip
        if last_test is False and active_tab in SERVER_REQUIRED_TABS:
            if not is_running:
                self.btn_run.setEnabled(False)
                self.btn_dry_run.setEnabled(False)
            self._set_footer_readiness(
                "Server connection failed", "err", config_tab_index=0
            )
        elif active_tab in ("config", "monitor", "runs"):
            self._set_footer_readiness("", "ok")
        elif validation.errors:
            if not is_running:
                self.btn_run.setEnabled(False)
                self.btn_dry_run.setEnabled(False)
            cfg_idx = (
                0
                if (
                    "server" in validation.field_errors
                    or "api_key" in validation.field_errors
                )
                else None
            )
            self._set_footer_readiness(
                validation.errors[0], "err", config_tab_index=cfg_idx
            )
        elif validation.warnings:
            if not is_running:
                self.btn_run.setEnabled(True)
                self.btn_dry_run.setEnabled(True)
            self._set_footer_readiness(validation.warnings[0], "warn")
        else:
            if not is_running:
                self.btn_run.setEnabled(True)
                self.btn_dry_run.setEnabled(True)
            self._set_footer_readiness("Ready to preview or run", "ok")

        # Update active advanced flags badge in header
        if hasattr(self, "btn_active_adv"):
            adv_state = self._collect_advanced_state(active_tab) or {}
            active_cnt = sum(
                1
                for v in adv_state.values()
                if isinstance(v, dict) and v.get("enabled")
            )
            self.btn_active_adv.setVisible(active_cnt > 0 and active_tab != "config")
            if active_cnt > 0:
                self.btn_active_adv.setText(f"{active_cnt} adv active")

        self._sync_target_server_labels()

    def _sync_target_server_labels(
        self, tabs: tuple[str, ...] = ("archive-immich", "stack")
    ) -> None:
        srv_edit = dict.get(self.inputs, "config", {}).get("server")
        srv = normalize_server_url(srv_edit.text()) if srv_edit else ""
        text = srv if srv else "Not Configured"
        is_mat = getattr(self.inputs, "is_materialized", None)
        for tab_key in tabs:
            if is_mat is not None and not is_mat(tab_key):
                continue
            tab_dict = dict.get(self.inputs, tab_key)
            if isinstance(tab_dict, dict) and "target-server" in tab_dict:
                tab_dict["target-server"].setText(text)

    def _set_footer_readiness(
        self, text: str, tone: str, *, config_tab_index: int | None = None
    ) -> None:
        lbl = getattr(self, "lbl_footer_status", None)
        if lbl is None:
            return
        if (
            getattr(self, "lbl_running_warning", None)
            and self.lbl_running_warning.isVisible()
        ):
            lbl.setVisible(False)
            if hasattr(self, "btn_fix_config"):
                self.btn_fix_config.setVisible(False)
            return
        lbl.setVisible(bool(text))
        lbl.setText(text)
        lbl.setToolTip(text)
        if hasattr(self, "btn_fix_config"):
            if config_tab_index is not None:
                self._footer_config_tab_index = config_tab_index
                self.btn_fix_config.setVisible(True)
            else:
                self.btn_fix_config.setVisible(False)
        if lbl.property("tone") != tone:
            lbl.setProperty("tone", tone)
            style = lbl.style()
            if style is not None:
                style.unpolish(lbl)
                style.polish(lbl)
