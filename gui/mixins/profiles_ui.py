from PySide6.QtWidgets import QInputDialog, QMessageBox

from core.profile_manager import (
    ProfileRenamePartialError,
    active_profile_name,
    create_profile,
    delete_profile,
    duplicate_profile,
    list_profiles,
    rename_profile,
    set_active_profile_name,
    validate_profile_name,
)


class ProfilesUIMixin:
    def _session_profile_name(self) -> str:
        """Return the profile that supplied this window's loaded configuration."""
        cfg = getattr(self, "app_config", None)
        loaded = getattr(cfg, "profile_name", "") if cfg is not None else ""
        if isinstance(loaded, str) and loaded.strip():
            return loaded.strip()
        return active_profile_name()

    def update_window_title(self):
        active = self._session_profile_name()
        self.setWindowTitle(f"Immich Go GUI — {active}")
        if hasattr(self, "profile_name_label"):
            self.profile_name_label.setText(active)
        if hasattr(self, "btn_profile_pill"):
            self.btn_profile_pill.setAccessibleName(f"Profile: {active}")

    def _prompt_profile_switch_saves(self) -> bool:
        """Return True to continue switching, False to cancel."""
        reply = self._prompt_save_pending_configuration("switching profile")
        if reply is None:
            return True
        if reply == QMessageBox.StandardButton.Cancel:
            return False
        if reply == QMessageBox.StandardButton.Save:
            return self._save_pending_configuration(show_popup=False)
        return True

    def _block_if_active_run(self, action_desc: str) -> bool:
        """Show an info dialog and return True if an active run blocks action_desc."""
        if hasattr(self, "has_active_manual_run") and self.has_active_manual_run():
            QMessageBox.information(
                self,
                "Run Active",
                f"Wait for or cancel the active run before {action_desc}.",
            )
            return True
        runner_state = getattr(self, "_monitor_runner_state", None)
        if runner_state is not None and runner_state.get_running():
            QMessageBox.information(
                self,
                "Monitor Upload Active",
                f"Wait for or cancel the active monitor upload before {action_desc}.",
            )
            return True
        return False

    def switch_profile(self, target_name: str):
        active = self._session_profile_name()
        if target_name == active:
            return

        if self._block_if_active_run("switching profiles"):
            if hasattr(self, "update_profiles_menu"):
                self.update_profiles_menu()
            return

        if self.has_unsaved_server_details() or self.has_unsaved_changes():
            if not self._prompt_profile_switch_saves():
                self.update_profiles_menu()
                return

        try:
            if hasattr(self, "_invalidate_pending_confirmation"):
                self._invalidate_pending_confirmation()
            # Flush pending debounced monitor edits into the outgoing profile
            # BEFORE changing the active profile or loading target widgets.
            save_timer = getattr(self, "_monitor_save_debounce", None)
            if save_timer is not None and save_timer.isActive():
                save_timer.stop()
                if (
                    hasattr(self, "_save_monitor_state")
                    and self._save_monitor_state(reactivate=False) is False
                ):
                    QMessageBox.warning(
                        self,
                        "Monitor Settings Not Saved",
                        "Could not save pending Monitor settings for the current profile.\n\n"
                        "Profile switch was cancelled so your changes are not lost.",
                    )
                    if hasattr(self, "update_profiles_menu"):
                        self.update_profiles_menu()
                    return
            set_active_profile_name(target_name)
            self.load_configuration()
            self.update_profiles_menu()
            self.update_window_title()
            if hasattr(self, "runs_page") and hasattr(
                self.runs_page, "on_profile_changed"
            ):
                self.runs_page.on_profile_changed(target_name)
            if hasattr(self, "update_status"):
                self.update_status()
        except Exception as e:
            QMessageBox.critical(self, "Error Switching Profile", str(e))

    def on_new_profile_clicked(self):
        if self._block_if_active_run("creating and switching profiles"):
            return
        name, ok = QInputDialog.getText(self, "New Profile", "Enter profile name:")
        if ok and name.strip():
            clean_n = name.strip()
            existing = [p.name for p in list_profiles()]
            valid, err = validate_profile_name(clean_n, existing)
            if not valid:
                QMessageBox.warning(
                    self, "Invalid Name", err or "Invalid profile name."
                )
                return
            try:
                create_profile(clean_n)
                self.switch_profile(clean_n)
            except Exception as e:
                QMessageBox.critical(self, "Error Creating Profile", str(e))

    def on_duplicate_profile_clicked(self):
        if self._block_if_active_run("duplicating and switching profiles"):
            return
        active = self._session_profile_name()
        name, ok = QInputDialog.getText(
            self, "Duplicate Profile", f"Enter name for duplicate of '{active}':"
        )
        if ok and name.strip():
            clean_n = name.strip()
            existing = [p.name for p in list_profiles()]
            valid, err = validate_profile_name(clean_n, existing)
            if not valid:
                QMessageBox.warning(
                    self, "Invalid Name", err or "Invalid profile name."
                )
                return
            try:
                duplicate_profile(active, clean_n)
                self.switch_profile(clean_n)
            except Exception as e:
                QMessageBox.critical(self, "Error Duplicating Profile", str(e))

    def on_rename_profile_clicked(self):
        active = self._session_profile_name()
        if active == "default":
            QMessageBox.warning(
                self, "Cannot Rename", "The 'default' profile cannot be renamed."
            )
            return

        if self._block_if_active_run("renaming this profile"):
            return

        name, ok = QInputDialog.getText(
            self,
            "Rename Profile",
            f"Enter new name for profile '{active}':",
            text=active,
        )
        if ok and name.strip() and name.strip() != active:
            clean_n = name.strip()
            existing = [p.name for p in list_profiles() if p.name != active]
            valid, err = validate_profile_name(clean_n, existing)
            if not valid:
                QMessageBox.warning(
                    self, "Invalid Name", err or "Invalid profile name."
                )
                return
            try:
                rename_profile(active, clean_n)
                self._apply_renamed_profile_to_gui(active, clean_n)
            except ProfileRenamePartialError as e:
                self._apply_renamed_profile_to_gui(active, e.retained_name)
                QMessageBox.warning(self, "Rename Partially Completed", str(e))
            except Exception as e:
                QMessageBox.critical(self, "Error Renaming Profile", str(e))

    def _apply_renamed_profile_to_gui(self, active: str, new_name: str) -> None:
        if hasattr(self, "app_config") and self.app_config is not None:
            self.app_config.profile_name = new_name
        if getattr(self, "_monitor_state_owner", None) == active:
            state_lock = getattr(self, "_state_lock", None)
            if state_lock is not None:
                with state_lock:
                    if getattr(self, "_monitor_state_owner", None) == active:
                        self._monitor_state_owner = new_name
            else:
                self._monitor_state_owner = new_name
        if hasattr(self, "_invalidate_pending_confirmation"):
            self._invalidate_pending_confirmation()
        if hasattr(self, "lbl_secrets_path_hint"):
            from core.config_manager import default_secrets_path

            secrets_path_str = str(default_secrets_path(new_name))
            self.lbl_secrets_path_hint.setText(
                f"Local secrets path: {secrets_path_str}"
            )
            self.lbl_secrets_path_hint.setToolTip(secrets_path_str)
        self.update_profiles_menu()
        self.update_window_title()
        if hasattr(self, "runs_page") and hasattr(self.runs_page, "on_profile_changed"):
            self.runs_page.on_profile_changed(new_name)

    def on_delete_profile_clicked(self):
        active = self._session_profile_name()
        if active == "default":
            QMessageBox.warning(
                self, "Cannot Delete", "The 'default' profile cannot be deleted."
            )
            return

        if self._block_if_active_run("deleting this profile"):
            return

        reply = QMessageBox.question(
            self,
            "Delete Profile",
            f"Are you sure you want to permanently delete profile '{active}' and all its saved settings?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            try:
                delete_profile(active)
                self.load_configuration()
                self.update_profiles_menu()
                self.update_window_title()
                if hasattr(self, "runs_page") and hasattr(
                    self.runs_page, "on_profile_changed"
                ):
                    self.runs_page.on_profile_changed(self._session_profile_name())
                if hasattr(self, "update_status"):
                    self.update_status()
            except Exception as e:
                QMessageBox.critical(self, "Error Deleting Profile", str(e))
