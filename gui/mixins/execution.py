import os
import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication, QMessageBox

from core import (
    CommandPlan,
    RunController,
    RunRecord,
    RunStatus,
    build_plan_from_state,
    get_binary_path,
    load_binary_metadata,
    resolve_profile_name,
)


class ExecutionMixin:
    def build_plan(self, dry_run: bool) -> CommandPlan:
        tab_key = self._get_active_tab_key()
        if tab_key in ("config", "monitor", "runs"):
            return CommandPlan(errors=["No executable tab selected."], tab_key=tab_key)

        config_state = self._collect_config_state()
        tab_state = self._collect_tab_state(tab_key)
        advanced_state = self._collect_advanced_state(tab_key)

        binary_path = getattr(self, "binary_path", "")
        if not binary_path:
            binary_path = get_binary_path(load_binary_metadata()) or "./immich-go"

        return build_plan_from_state(
            tab_key=tab_key,
            config_state=config_state,
            tab_state=tab_state,
            binary_path=binary_path,
            dry_run=dry_run,
            advanced_state=advanced_state,
        )

    def build_command(self, dry_run: bool) -> list[str]:
        """Backwards-compatible wrapper returning plan.argv."""
        return self.build_plan(dry_run).argv

    def has_active_manual_run(self) -> bool:
        runs_page = getattr(self, "runs_page", None)
        if runs_page is not None and hasattr(runs_page, "has_active_run"):
            return bool(runs_page.has_active_run())
        return False

    def _cancel_active_manual_run(self) -> bool:
        runs_page = getattr(self, "runs_page", None)
        if runs_page is not None and hasattr(runs_page, "cancel_active_run"):
            return bool(runs_page.cancel_active_run())
        return True

    def _set_runs_nav_live(self, active: bool) -> None:
        btn = getattr(self, "btn_runs", None)
        if btn is not None:
            btn.setText("Runs • Live" if active else "Runs")

    def run_command(self, plan: CommandPlan):
        if plan.errors:
            QMessageBox.critical(
                self, "Command Build Errors", "\n".join(f"• {e}" for e in plan.errors)
            )
            return

        if self.has_active_manual_run():
            QMessageBox.warning(
                self,
                "Run Already Active",
                "Another immich-go command is currently running in the Runs tab.",
            )
            return

        profile_name = resolve_profile_name(config=getattr(self, "app_config", None))
        initiating_profile = getattr(plan, "_initiating_profile", None)
        if isinstance(initiating_profile, str) and initiating_profile != profile_name:
            QMessageBox.warning(
                self,
                "Profile Changed",
                f"The active profile changed from '{initiating_profile}' to "
                f"'{profile_name}' before launch.\n\n"
                "Please re-open confirmation to run under the current profile.",
            )
            return

        binary_path = plan.binary_path or getattr(self, "binary_path", "./immich-go")
        try:
            resolved = Path(binary_path).expanduser().resolve()
            if resolved.is_file():
                binary_path = str(resolved)
        except OSError:
            pass

        if not os.path.isfile(binary_path) and not self.update_binary():
            QMessageBox.critical(
                self, "Error", "Immich-Go binary is missing or not executable."
            )
            return

        current_profile = resolve_profile_name(config=getattr(self, "app_config", None))
        if (
            isinstance(initiating_profile, str)
            and initiating_profile != current_profile
        ):
            QMessageBox.warning(
                self,
                "Profile Changed",
                f"The active profile changed from '{initiating_profile}' to "
                f"'{current_profile}' before launch.\n\n"
                "Please re-open confirmation to run under the current profile.",
            )
            return

        if not sys.platform.startswith("win") and not os.access(binary_path, os.X_OK):
            QMessageBox.critical(
                self, "Error", "Immich-Go binary exists but is not executable."
            )
            return

        plan.binary_path = binary_path

        if hasattr(self, "log"):
            self.log.info(
                "Launching in embedded Runs PTY: tab=%s argv=%s env_keys=%s",
                plan.tab_key,
                plan.display_argv,
                sorted(plan.env.keys()),
            )

        runs_page = getattr(self, "runs_page", None)
        cols, rows = (
            runs_page.terminal_canvas.current_grid_size()
            if runs_page is not None and hasattr(runs_page, "terminal_canvas")
            else (100, 30)
        )
        profile_name = (
            initiating_profile
            if isinstance(initiating_profile, str) and initiating_profile
            else current_profile
        )

        try:
            controller = RunController.start(
                plan,
                profile_name=profile_name,
                cols=cols,
                rows=rows,
            )
        except Exception as exc:
            QMessageBox.critical(
                self,
                "Error Launching Command",
                f"Failed to start PTY session:\n\n{exc}",
            )
            self.btn_run.setEnabled(True)
            self.btn_dry_run.setEnabled(True)
            return

        self._set_runs_nav_live(True)
        self.btn_run.setEnabled(False)
        self.btn_dry_run.setEnabled(False)

        if runs_page is not None and hasattr(runs_page, "attach_controller"):
            runs_page.attach_controller(controller, plan)
            if hasattr(self, "switch_to_section"):
                self.switch_to_section("runs")
            elif hasattr(self, "switch_tab") and hasattr(self, "btn_runs"):
                self.switch_tab(5, "runs", self.btn_runs)
        self.update_status()

    def _on_manual_run_finished(self, record: RunRecord) -> None:
        self._set_runs_nav_live(False)
        self.update_status()

        if getattr(self, "_pending_close_after_cancel", False):
            skip_save = bool(getattr(self, "_discard_config_on_deferred_close", False))
            discarded_snapshot = getattr(self, "_discarded_config_snapshot", None)
            self._discard_config_on_deferred_close = False
            self._discarded_config_snapshot = None
            discard_still_applies = False
            if skip_save and discarded_snapshot is not None:
                current_snapshot = (
                    self._collect_persisted_state(),
                    self._collect_server_snapshot(),
                )
                discard_still_applies = current_snapshot == discarded_snapshot
            # Finalization done: re-validate configuration before any forced
            # close, so edits made during the wait are not silently dropped
            # by a successor launch against stale settings — unless the user
            # explicitly chose Discard for this exact configuration state.
            if not discard_still_applies and (
                self.has_unsaved_changes() or self.has_unsaved_server_details()
            ):
                should_save = True
                if skip_save:
                    reply = self._prompt_save_pending_configuration("closing")
                    if reply == QMessageBox.StandardButton.Cancel:
                        self._pending_close_after_cancel = False
                        self._pending_restart_command = None
                        self._quit_on_deferred_close = False
                        self._force_close = False
                        return
                    should_save = reply == QMessageBox.StandardButton.Save
                if should_save and not self._save_pending_configuration(
                    show_popup=False
                ):
                    # Save failed (the save helper already showed the error):
                    # abort the deferred close so stale flags cannot fire
                    # after some later unrelated run finishes.
                    self._pending_close_after_cancel = False
                    self._pending_restart_command = None
                    self._quit_on_deferred_close = False
                    self._force_close = False
                    return
            self._pending_close_after_cancel = False
            quit_app = bool(getattr(self, "_quit_on_deferred_close", False))
            self._quit_on_deferred_close = False
            self._force_close = True
            closed = self.close()
            self._force_close = False
            if closed:
                if getattr(self, "_pending_restart_command", None):
                    self._launch_pending_restart()
                elif quit_app:
                    app = QApplication.instance()
                    if app is not None:
                        app.quit()
            return

        tray = getattr(self, "tray_manager", None)
        if tray is not None and not self.isVisible():
            tray.notify(
                "Immich-Go GUI",
                f"{record.tab_key} run finished ({record.status.value}).",
                warning=record.status != RunStatus.SUCCEEDED,
                duration_ms=4000,
            )

    def _on_run_again_requested(self, record: RunRecord) -> None:
        if self.has_active_manual_run():
            QMessageBox.information(
                self,
                "Run Active",
                "Wait for or cancel the active run before starting another.",
            )
            return

        runs_page = getattr(self, "runs_page", None)
        reusable = (
            runs_page.reusable_plan_for(record)
            if runs_page is not None and hasattr(runs_page, "reusable_plan_for")
            else None
        )
        if reusable is not None:
            self.run_command(reusable)
            return

        if record.tab_key and self._navigate_to_tab_key(record.tab_key):
            self.show_confirm_dialog(bool(record.dry_run))

    def _navigate_to_tab_key(self, tab_key: str) -> bool:
        if tab_key.startswith("upload-") and hasattr(self, "upload_tabs"):
            if hasattr(self, "switch_to_section"):
                self.switch_to_section("upload")
            elif hasattr(self, "switch_tab") and hasattr(self, "btn_upload"):
                self.switch_tab(1, "upload", self.btn_upload)
            for idx in range(self.upload_tabs.count()):
                if self._get_active_tab_key() == tab_key:
                    return True
                self.upload_tabs.setCurrentIndex(idx)
                if self._get_active_tab_key() == tab_key:
                    return True
        elif tab_key.startswith("archive-") and hasattr(self, "archive_tabs"):
            if hasattr(self, "switch_to_section"):
                self.switch_to_section("archive")
            elif hasattr(self, "switch_tab") and hasattr(self, "btn_archive"):
                self.switch_tab(2, "archive", self.btn_archive)
            for idx in range(self.archive_tabs.count()):
                if self._get_active_tab_key() == tab_key:
                    return True
                self.archive_tabs.setCurrentIndex(idx)
                if self._get_active_tab_key() == tab_key:
                    return True
        elif tab_key == "stack":
            if hasattr(self, "switch_to_section"):
                return self.switch_to_section("stack")
            if hasattr(self, "switch_tab") and hasattr(self, "btn_stack"):
                self.switch_tab(3, "stack", self.btn_stack)
                return True
        return False
