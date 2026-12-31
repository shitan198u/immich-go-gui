"""Monitor mixin for ImmichGoGUI — orchestrates folder watching and backup scheduling.

Wires together the file watcher, activity monitor, network awareness,
folder runner, and scheduler into a cohesive backup subsystem.
"""

from __future__ import annotations

import os
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtWidgets import QMessageBox

if TYPE_CHECKING:
    from core.activity_monitor import ActivityMonitor
    from core.folder_runner import RunnerState, UploadResult
    from core.folder_watcher import FolderWatcher
    from core.monitor_config import MonitorConfig
    from core.monitor_state import MonitorState
    from core.network_awareness import NetworkMonitor, NetworkStatus


class MonitorSignals(QObject):
    """Qt signals for the monitor subsystem (thread-safe)."""

    log_entry = Signal(str, str, str)  # folder, message, level
    progress_update = Signal(str, int, int, str, int, int, int)
    # folder, completed, total, current_file, uploaded, skipped, failed
    state_changed = Signal(str)  # idle, running, paused, error, complete
    paused_reason = Signal(str)  # reason for pause
    run_requested = Signal(bool, str)  # full_rescan, trigger
    activity_changed = Signal(bool, str)  # active, reason
    network_status_checked = Signal(object)  # status
    network_status_result = Signal(int, object)  # generation, status
    retry_requested = Signal(int)  # delay_ms


class MonitorMixin:
    """Mixin that adds backup monitoring capability to ImmichGoGUI."""

    def __init__(self) -> None:
        # Called after main window init — override in layout mixin
        pass

    def init_monitor(self) -> None:
        """Initialize the monitoring subsystem."""
        self._monitor_initialized = True
        if getattr(self, "monitor_config", None) is None:
            self.monitor_config = self._load_monitor_config()
        self.monitor_state: MonitorState | None = None
        self._monitor_state_gen = 0
        self._monitor_state_owner: str | None = None
        self._monitor_runner_state: RunnerState | None = None
        parent = self if isinstance(self, QObject) else None
        self._monitor_signals = MonitorSignals(parent)
        self._monitor_shutdown = False
        self._network_check_gen = 0
        self._monitor_thread: threading.Thread | None = None
        self._state_lock = threading.Lock()
        self._auto_pause_reason: str | None = None
        self._network_pause_reason: str | None = None
        self._activity_pause_reason: str | None = None
        self._pending_retry: bool = False

        # Heavy backends (watchdog, network monitor, runner state) are created on demand
        # when monitoring is enabled or a run/watch starts.
        self._watcher: FolderWatcher | None = None
        self._network_monitor: NetworkMonitor | None = None
        self._activity_monitor: ActivityMonitor | None = None

        # Scheduler timer
        self._scheduler_timer = QTimer(self)
        self._scheduler_timer.setInterval(30_000)  # 30 seconds
        self._scheduler_timer.timeout.connect(self._on_scheduler_tick)

        # Network check timer
        self._network_timer = QTimer(self)
        self._network_timer.setInterval(60_000)  # 60 seconds
        self._network_timer.timeout.connect(self._on_network_tick)

        self._retry_timer = QTimer(self)
        self._retry_timer.setSingleShot(True)
        self._retry_timer.timeout.connect(self._on_retry_timer_fired)

        self._monitor_signals.log_entry.connect(self._on_monitor_log)
        self._monitor_signals.progress_update.connect(self._on_progress_update)
        self._monitor_signals.state_changed.connect(self._on_monitor_state_changed)
        self._monitor_signals.paused_reason.connect(self._on_paused_reason)
        self._monitor_signals.activity_changed.connect(self._on_activity_changed)
        self._monitor_signals.network_status_checked.connect(
            self._on_network_status_checked
        )
        self._monitor_signals.network_status_result.connect(
            self._on_network_status_result
        )
        self._monitor_signals.retry_requested.connect(self._schedule_retry)
        # Watchdog invokes its debounce callback on a worker thread.  Route
        # run orchestration back to the GUI thread before it touches Qt
        # widgets or runner state.
        self._monitor_signals.run_requested.connect(self._start_run)

        if getattr(self, "_is_monitor_tab_built", lambda: True)():
            self._connect_monitor_widget_signals()
            if hasattr(self, "watcher_status"):
                self.watcher_status.set_inactive("Monitor disabled")

        # Start monitoring activation after the initial window show when enabled.
        if self.monitor_config.monitor_enabled:
            QTimer.singleShot(0, self._configure_monitor_activation)
        else:
            self._configure_monitor_activation()

    def _connect_monitor_widget_signals(self) -> None:
        if getattr(self, "_monitor_widget_signals_connected", False):
            return
        self._monitor_widget_signals_connected = True
        if hasattr(self, "file_watcher_check"):
            self.file_watcher_check.toggled.connect(self._on_file_watcher_toggled)
        if hasattr(self, "folder_list"):
            self.folder_list.folder_added.connect(self._on_monitor_folder_changed)
            self.folder_list.folder_removed.connect(self._on_monitor_folder_changed)
        if hasattr(self, "schedule_group"):
            self.schedule_group.schedule_changed.connect(self._schedule_monitor_save)
        if hasattr(self, "concurrency_spin"):
            self.concurrency_spin.valueChanged.connect(self._schedule_monitor_save)
        if hasattr(self, "days_back_spin"):
            self.days_back_spin.valueChanged.connect(self._schedule_monitor_save)
        if hasattr(self, "debounce_spin"):
            self.debounce_spin.valueChanged.connect(self._schedule_monitor_save)
        if hasattr(self, "network_policy_combo"):
            self.network_policy_combo.currentIndexChanged.connect(
                self._schedule_monitor_save
            )
        if hasattr(self, "ssid_input"):
            self.ssid_input.textChanged.connect(self._schedule_monitor_save)
        if hasattr(self, "start_minimized_check"):
            self.start_minimized_check.toggled.connect(self._schedule_monitor_save)
        if hasattr(self, "btn_monitor_run"):
            self.btn_monitor_run.clicked.connect(self._on_run_now)
        if hasattr(self, "btn_monitor_full"):
            self.btn_monitor_full.clicked.connect(self._on_full_rescan)
        if hasattr(self, "btn_monitor_pause"):
            self.btn_monitor_pause.clicked.connect(self._on_toggle_pause)
        if hasattr(self, "btn_monitor_cancel"):
            self.btn_monitor_cancel.clicked.connect(self._on_cancel)

    def _schedule_monitor_save(self, *_args) -> None:
        """Debounce monitor settings persistence so rapid edits do not spam disk."""
        if getattr(self, "_is_closing", False) or getattr(
            self, "_monitor_shutdown", False
        ):
            return
        timer = getattr(self, "_monitor_save_debounce", None)
        if timer is None:
            parent = self if isinstance(self, QObject) else None
            timer = QTimer(parent)
            timer.setSingleShot(True)
            timer.setInterval(300)
            timer.timeout.connect(self._flush_monitor_save)
            self._monitor_save_debounce = timer
        timer.start()

    def _flush_monitor_save(self) -> None:
        if getattr(self, "_is_closing", False) or getattr(
            self, "_monitor_shutdown", False
        ):
            return
        if hasattr(self, "_save_monitor_state"):
            self._save_monitor_state()

    def _has_monitor_widget(self, name: str) -> bool:
        """Check whether a lazy Monitor widget exists without materializing the tab."""
        return bool(
            getattr(self, "_is_monitor_tab_built", lambda: True)()
            and hasattr(self, name)
        )

    def _is_monitor_inactive(self) -> bool:
        return bool(
            getattr(self, "_is_closing", False)
            or getattr(self, "_monitor_shutdown", False)
        )

    def _ensure_monitor_backends(self) -> None:
        if getattr(self, "monitor_state", None) is None:
            from core.monitor_state import MonitorStateStore

            owner = self._monitor_profile_name()
            loaded = MonitorStateStore.load(owner)
            lock = getattr(self, "_state_lock", None)
            if lock is not None:
                with lock:
                    self.monitor_state = loaded
                    self._monitor_state_owner = owner
                    self._monitor_state_gen = getattr(self, "_monitor_state_gen", 0) + 1
            else:
                self.monitor_state = loaded
                self._monitor_state_owner = owner
                self._monitor_state_gen = getattr(self, "_monitor_state_gen", 0) + 1
        if getattr(self, "_monitor_runner_state", None) is None:
            from core.folder_runner import RunnerState

            self._monitor_runner_state = RunnerState()
        if getattr(self, "_watcher", None) is None:
            from core.folder_watcher import FolderWatcher

            self._watcher = FolderWatcher(
                self.monitor_config,
                on_batch_ready=self._on_watcher_batch_ready,
            )
        if getattr(self, "_network_monitor", None) is None:
            from core.network_awareness import NetworkMonitor

            self._network_monitor = NetworkMonitor(
                self.monitor_config.network_policy,
                self.monitor_config.allowed_ssids,
                server_url=getattr(getattr(self, "app_config", None), "server_url", ""),
            )

    def _monitor_profile_name(self) -> str:
        """Active profile name used for monitor config/state persistence."""
        app_config = getattr(self, "app_config", None)
        return getattr(app_config, "profile_name", "default")

    def _load_monitor_config(self) -> MonitorConfig:
        """Load monitor config from saved state or defaults."""
        from core.monitor_config import MonitorConfigStore

        return MonitorConfigStore.load(self._monitor_profile_name())

    def _save_monitor_config(self) -> None:
        """Persist monitor config."""
        from core.monitor_config import MonitorConfigStore

        MonitorConfigStore.save(self.monitor_config, self._monitor_profile_name())

    def _start_watcher(self) -> None:
        """Start the file watcher if enabled."""
        if not self.monitor_config.monitor_enabled:
            self._set_watcher_inactive("Monitor disabled")
            return
        if not self.monitor_config.file_watcher_enabled:
            self._set_watcher_inactive("Real-time file watching disabled")
            return
        if not self.monitor_config.folders:
            self._set_watcher_inactive("No folders configured")
            return
        self._ensure_monitor_backends()
        assert self._watcher is not None
        try:
            from core import DEFAULT_FLATPAK_APP_ID, flatpak_app_id, is_flatpak

            self._watcher.start()
            watched_count = getattr(
                self._watcher,
                "watched_count",
                len(self.monitor_config.folders),
            )
            skipped = list(getattr(self._watcher, "skipped_folders", ()))
            if skipped:
                hint = ""
                if is_flatpak():
                    app_id = flatpak_app_id() or DEFAULT_FLATPAK_APP_ID
                    hint = (
                        " (In Flatpak, re-select via Browse or run "
                        f"`flatpak override --user --filesystem=<path>:ro {app_id}`)"
                    )
                self._monitor_signals.log_entry.emit(
                    "",
                    f"Watcher skipped {len(skipped)} inaccessible folder(s): "
                    + ", ".join(skipped)
                    + hint,
                    "warn",
                )
            if self._is_monitor_tab_ui_built() and self._watcher.running:
                self.watcher_status.set_active(watched_count, len(skipped))
            elif self._is_monitor_tab_ui_built():
                self.watcher_status.set_inactive(
                    "Configured folders unavailable"
                    if self.monitor_config.folders
                    else "No folders configured"
                )
        except Exception as e:
            if self._is_monitor_tab_ui_built():
                self.watcher_status.set_error(f"Watcher error: {e}")

    def _is_monitor_tab_ui_built(self) -> bool:
        return getattr(self, "_is_monitor_tab_built", lambda: True)() and hasattr(
            self, "watcher_status"
        )

    def _set_watcher_inactive(self, reason: str) -> None:
        if self._is_monitor_tab_ui_built():
            self.watcher_status.set_inactive(reason)

    def _refresh_watcher_status(self) -> None:
        # Configuration loading runs before init_monitor during startup.
        # Do not attempt to start the watcher until init_monitor has created
        # the watcher and all monitor state.  This method is called from
        # persistence while the window is still being constructed.
        if not hasattr(self, "monitor_config") or not hasattr(self, "_watcher"):
            self._set_watcher_inactive("Monitor disabled")
            return
        self._start_watcher()

    def _on_file_watcher_toggled(self, enabled: bool) -> None:
        self.monitor_config.file_watcher_enabled = enabled
        if hasattr(self, "_save_monitor_state"):
            self._save_monitor_state()
        else:
            self._save_monitor_config()
            self._configure_monitor_activation()

    def _on_monitor_folder_changed(self, *_args) -> None:
        self._sync_folders_from_ui()
        if hasattr(self, "_save_monitor_state"):
            self._save_monitor_state()
        else:
            self._save_monitor_config()
            self._configure_monitor_activation()

    def _start_scheduler(self) -> None:
        """Start the scheduler timer."""
        if self.monitor_config.monitor_enabled:
            self._scheduler_timer.start()

    def _configure_monitor_activation(
        self,
        *,
        restart_watcher: bool = True,
        restart_activity: bool = True,
    ) -> None:
        """Apply monitor config to background services without losing queued events."""
        watcher = getattr(self, "_watcher", None)
        if not self.monitor_config.monitor_enabled:
            self._network_check_gen = getattr(self, "_network_check_gen", 0) + 1
            if hasattr(self, "_activity_monitor") and self._activity_monitor:
                self._activity_monitor.stop()
                self._activity_monitor = None
            if getattr(self, "_activity_pause_reason", None) or getattr(
                self, "_network_pause_reason", None
            ):
                was_network_paused = bool(getattr(self, "_network_pause_reason", None))
                self._activity_pause_reason = None
                self._network_pause_reason = None
                rs = getattr(self, "_monitor_runner_state", None)
                if was_network_paused and rs is not None and rs.get_running():
                    # Keep an active network-paused upload paused once periodic
                    # network checks stop.
                    self._auto_pause_reason = None
                else:
                    self._sync_auto_pause_state()
            self._scheduler_timer.stop()
            self._network_timer.stop()
            if hasattr(self, "_retry_timer"):
                self._retry_timer.stop()
            self._pending_retry = False
            if watcher is not None:
                watcher.stop()
            self._set_watcher_inactive("Monitor disabled")
            return

        from core.activity_monitor import ActivityMonitor

        self._ensure_monitor_backends()
        watcher = getattr(self, "_watcher", None)
        should_restart_watcher = restart_watcher or (
            self.monitor_config.file_watcher_enabled
            and bool(self.monitor_config.folders)
            and (watcher is None or not watcher.running)
        )
        if should_restart_watcher:
            carried_pending: list[str] = []
            if watcher is not None:
                if watcher.running:
                    carried_pending = watcher.flush_pending()
                watcher.stop()
            self._start_watcher()
            if carried_pending and getattr(self, "_watcher", None) is not None:
                self._watcher.requeue_pending(carried_pending)

        self._start_scheduler()
        self._start_network_monitor()

        if restart_activity or not getattr(self, "_activity_monitor", None):
            if hasattr(self, "_activity_monitor") and self._activity_monitor:
                self._activity_monitor.stop()
                self._activity_monitor = None
            if getattr(self, "_activity_pause_reason", None):
                self._activity_pause_reason = None
                self._sync_auto_pause_state()
            self._activity_monitor = ActivityMonitor(
                self.monitor_config.activity,
                on_activity_start=lambda reason: (
                    self._monitor_signals.activity_changed.emit(True, reason)
                ),
                on_activity_end=lambda: self._monitor_signals.activity_changed.emit(
                    False, ""
                ),
            )
            self._activity_monitor.start()

    def set_monitor_enabled(self, enabled: bool) -> None:
        """Enable or disable scheduled/background monitoring."""
        self.monitor_config.monitor_enabled = enabled
        if hasattr(self, "_save_monitor_state"):
            saved = self._save_monitor_state()
            if saved is False:
                if enabled:
                    self.monitor_config.monitor_enabled = False
                    if getattr(
                        self, "_is_monitor_tab_built", lambda: False
                    )() and hasattr(self, "monitor_enabled_check"):
                        self.monitor_enabled_check.blockSignals(True)
                        self.monitor_enabled_check.setChecked(False)
                        self.monitor_enabled_check.blockSignals(False)
                    if hasattr(self, "_sync_tray_minimize"):
                        self._sync_tray_minimize()
                else:
                    self._configure_monitor_activation()
                    QMessageBox.warning(
                        self,
                        "Save Failed",
                        "Monitoring has been stopped for this session, but the "
                        "setting could not be saved and may re-enable after restart.",
                    )
        else:
            self._save_monitor_config()
            self._configure_monitor_activation()

    def _start_network_monitor(self) -> None:
        """Start network monitoring.

        Runs for every policy: even ALWAYS needs offline detection, since
        check_status reports BLOCKED_OFFLINE regardless of policy.
        """
        self._network_timer.start()
        QTimer.singleShot(0, self._on_network_tick)

    # ── Watcher Callback ───────────────────────────────────

    def _on_watcher_batch_ready(self, files: list[str]) -> None:
        """Called when the watcher debounce window fires."""
        if not files or self._is_monitor_inactive():
            return
        signals = getattr(self, "_monitor_signals", None)
        if self._auto_pause_reason and signals is not None:
            try:
                signals.log_entry.emit(
                    "",
                    f"Deferred {len(files)} changed files (paused: {self._auto_pause_reason})",
                    "warn",
                )
            except RuntimeError:
                pass

        # Queue files by folder using a locked snapshot so this worker thread
        # never initializes Qt/monitor backends or races a profile reload.
        from collections import defaultdict

        from core.folder_filters import is_within_folder
        from core.monitor_state import MonitorStateStore

        with self._state_lock:
            state = self.monitor_state
            state_gen = getattr(self, "_monitor_state_gen", 0)
            state_owner = getattr(self, "_monitor_state_owner", None)
            folders = list(self.monitor_config.folders)
            profile = self._monitor_profile_name()

        owner_profile = state_owner if state_owner is not None else profile
        if (
            state is None
            or not folders
            or self._is_monitor_inactive()
            or owner_profile != profile
        ):
            return

        if not self._auto_pause_reason and signals is not None:
            try:
                signals.log_entry.emit(
                    "",
                    f"File watcher detected {len(files)} changed files — queuing upload",
                    "info",
                )
            except RuntimeError:
                pass

        by_folder: defaultdict[str, list[str]] = defaultdict(list)
        for f in files:
            # Find which watched folder this file belongs to (boundary-safe:
            # "photos_backup" must not match a watch on "photos").
            for wf in folders:
                resolved = str(Path(wf).resolve())
                if is_within_folder(resolved, f):
                    by_folder[resolved].append(f)
                    break

        if not by_folder:
            return

        with self._state_lock:
            current_owner = getattr(self, "_monitor_state_owner", None)
            effective_owner = (
                current_owner if current_owner is not None else owner_profile
            )
            if (
                self._is_monitor_inactive()
                or self._monitor_profile_name() != owner_profile
                or effective_owner != owner_profile
                or self.monitor_state is not state
                or getattr(self, "_monitor_state_gen", 0) != state_gen
            ):
                return
            for folder, folder_files in by_folder.items():
                folder_state = state.get_folder_state(folder)
                folder_state.pending_files.extend(folder_files)
            MonitorStateStore.save(state, owner_profile)
            paused_now = bool(self._auto_pause_reason)
            if paused_now:
                self._pending_watcher_run = True

        # The debounce callback runs on threading.Timer's worker thread.
        # Request the run through a Qt signal so _start_run executes on the
        # GUI thread rather than mutating widgets from the watcher thread.
        if (
            not paused_now
            and signals is not None
            and not self._is_monitor_inactive()
            and self._monitor_profile_name() == owner_profile
            and self.monitor_state is state
            and getattr(self, "_monitor_state_gen", 0) == state_gen
        ):
            try:
                signals.run_requested.emit(False, "watcher")
            except RuntimeError:
                pass

    # ── Scheduler ──────────────────────────────────────────

    def _on_scheduler_tick(self) -> None:
        """Check if a scheduled run is due.

        Computes the most recent past occurrence of each schedule and
        compares it against a persisted "last handled" marker so that every
        occurrence fires exactly once, even across restarts.
        """
        self._ensure_monitor_backends()
        assert self._monitor_runner_state is not None
        if self._monitor_runner_state.get_running():
            return
        if self._auto_pause_reason:
            return

        now = datetime.now(UTC)
        cfg = self.monitor_config

        # Weekly = incremental scan
        if cfg.scheduled_weekly_enabled:
            occurrence = self._previous_weekly_time(now)
            if self._is_due("weekly", occurrence):
                self._mark_triggered("weekly", occurrence)
                self._start_run(full_rescan=False, trigger="weekly")

        # Monthly = full rescan
        if cfg.scheduled_monthly_enabled:
            occurrence = self._previous_monthly_time(now)
            if self._is_due("monthly", occurrence):
                self._mark_triggered("monthly", occurrence)
                self._start_run(full_rescan=True, trigger="monthly")

    def _is_due(self, kind: str, occurrence: datetime) -> bool:
        """Return True if this occurrence has not been handled yet."""
        marker = (
            self.monitor_state.last_weekly_handled_utc
            if kind == "weekly"
            else self.monitor_state.last_monthly_handled_utc
        )
        if not marker:
            return True
        try:
            last_handled = datetime.fromisoformat(marker)
            if last_handled.tzinfo is None:
                last_handled = last_handled.replace(tzinfo=UTC)
            return occurrence.astimezone(UTC) > last_handled.astimezone(UTC)
        except (TypeError, ValueError):
            return True

    def _mark_triggered(self, kind: str, occurrence: datetime) -> None:
        """Persist that this occurrence has been handled."""
        from core.monitor_state import MonitorStateStore

        stamp = occurrence.astimezone(UTC).isoformat()
        with self._state_lock:
            if kind == "weekly":
                self.monitor_state.last_weekly_handled_utc = stamp
            else:
                self.monitor_state.last_monthly_handled_utc = stamp
            MonitorStateStore.save(self.monitor_state, self._monitor_profile_name())

    def _previous_weekly_time(self, from_dt: datetime) -> datetime:
        """Most recent past occurrence of the weekly schedule (local time)."""
        cfg = self.monitor_config
        local = from_dt.astimezone()
        days_back = local.weekday() - cfg.weekly_day
        if days_back < 0:
            days_back += 7
        candidate = (local - timedelta(days=days_back)).replace(
            hour=cfg.weekly_hour, minute=cfg.weekly_minute, second=0, microsecond=0
        )
        if candidate > local:
            candidate -= timedelta(days=7)
        return candidate

    def _previous_monthly_time(self, from_dt: datetime) -> datetime:
        """Most recent past occurrence of the monthly schedule (local time)."""
        cfg = self.monitor_config
        local = from_dt.astimezone()
        target_day = max(1, min(cfg.monthly_rescan_day, 28))
        candidate = local.replace(
            day=target_day,
            hour=cfg.monthly_rescan_hour,
            minute=cfg.monthly_rescan_minute,
            second=0,
            microsecond=0,
        )
        if candidate > local:
            if local.month == 1:
                candidate = candidate.replace(year=local.year - 1, month=12)
            else:
                candidate = candidate.replace(month=local.month - 1)
        return candidate

    # ── Network ────────────────────────────────────────────

    def _on_network_tick(self) -> None:
        """Check network status off the GUI thread to avoid UI stalls."""
        if self._is_monitor_inactive():
            return
        self._ensure_monitor_backends()
        network_monitor = getattr(self, "_network_monitor", None)
        signals = getattr(self, "_monitor_signals", None)
        if network_monitor is None or signals is None:
            return
        check_gen = getattr(self, "_network_check_gen", 0)
        nm_gen = getattr(network_monitor, "generation", None)

        def _check_task():
            if self._is_monitor_inactive():
                return
            status = network_monitor.check_status()
            if self._is_monitor_inactive():
                return
            if check_gen != getattr(self, "_network_check_gen", 0):
                return
            if (
                nm_gen is not None
                and getattr(network_monitor, "generation", None) != nm_gen
            ):
                return
            try:
                signals.network_status_result.emit(check_gen, status)
            except RuntimeError:
                pass

        t = threading.Thread(target=_check_task, daemon=True)
        t.start()

    def _on_network_status_result(self, gen: int, status: NetworkStatus) -> None:
        """Process a versioned network check result on the GUI thread."""
        if self._is_monitor_inactive():
            return
        if gen != getattr(self, "_network_check_gen", 0):
            return
        self._on_network_status_checked(status)

    def _sync_auto_pause_state(self) -> None:
        """Keep _auto_pause_reason synchronized across network & activity sources."""
        reason = getattr(self, "_network_pause_reason", None) or getattr(
            self, "_activity_pause_reason", None
        )
        lock = getattr(self, "_state_lock", None)
        if lock is not None:
            with lock:
                self._auto_pause_reason = reason
        else:
            self._auto_pause_reason = reason
        if reason:
            self._pause_uploads(reason)
        else:
            self._resume_uploads()

    def _on_network_status_checked(self, status: NetworkStatus) -> None:
        """Process network status result on the main GUI thread."""
        if self._is_monitor_inactive():
            return
        from core.network_awareness import NetworkStatus

        if status == NetworkStatus.ALLOWED:
            if getattr(self, "_network_pause_reason", None):
                self._network_pause_reason = None
                self._sync_auto_pause_state()
        elif status in (
            NetworkStatus.BLOCKED_METERED,
            NetworkStatus.BLOCKED_SSID,
            NetworkStatus.BLOCKED_OFFLINE,
            NetworkStatus.UNKNOWN,
        ):
            reason = {
                NetworkStatus.BLOCKED_METERED: "Network paused: metered connection",
                NetworkStatus.BLOCKED_SSID: "Network paused: not on allowed SSID",
                NetworkStatus.BLOCKED_OFFLINE: "Network paused: offline",
            }.get(status, "Network paused")
            self._network_pause_reason = reason
            self._sync_auto_pause_state()

    def _on_activity_changed(self, active: bool, reason: str) -> None:
        """Handle activity monitor pause/resume events on the GUI thread."""
        if self._is_monitor_inactive():
            return
        if active:
            self._activity_pause_reason = f"Activity paused: {reason}"
            self._sync_auto_pause_state()
        elif getattr(self, "_activity_pause_reason", None):
            self._activity_pause_reason = None
            self._sync_auto_pause_state()

    # ── Run Controls ───────────────────────────────────────

    def _sync_folders_from_ui(self) -> None:
        """Sync the folder list from the UI widget into monitor_config."""
        if self._has_monitor_widget("folder_list"):
            folders = self.folder_list.get_folders()
            # Pick up a path typed into the input box but not yet "Add"ed so
            # Run Now doesn't falsely report "no folders configured".
            pending = self.folder_list.pending_text()
            if pending and pending not in folders:
                folders.append(pending)
            lock = getattr(self, "_state_lock", None)
            if lock is not None:
                with lock:
                    self.monitor_config.folders = list(folders)
            else:
                self.monitor_config.folders = list(folders)

    def _on_run_now(self) -> None:
        """Manual 'Run Now' button."""
        self._ensure_monitor_backends()
        assert self._monitor_runner_state is not None
        if self._monitor_runner_state.get_running():
            return
        self._sync_folders_from_ui()
        if not self.monitor_config.folders:
            self._monitor_signals.log_entry.emit(
                "", "No folders configured for monitoring", "warn"
            )
            return
        self._start_run(full_rescan=False, trigger="manual")

    def _on_full_rescan(self) -> None:
        """Manual 'Full Rescan' button."""
        self._ensure_monitor_backends()
        assert self._monitor_runner_state is not None
        if self._monitor_runner_state.get_running():
            return
        self._sync_folders_from_ui()
        if not self.monitor_config.folders:
            self._monitor_signals.log_entry.emit(
                "", "No folders configured for monitoring", "warn"
            )
            return
        self._start_run(full_rescan=True, trigger="manual-full")

    def _on_toggle_pause(self) -> None:
        """Toggle pause/resume."""
        runner_state = getattr(self, "_monitor_runner_state", None)
        if runner_state is None or not runner_state.get_running():
            return
        if runner_state.get_paused():
            self._resume_uploads()
        else:
            self._pause_uploads("Manually paused")

    def _on_cancel(self) -> None:
        """Cancel current run."""
        if hasattr(self, "_retry_timer"):
            self._retry_timer.stop()
        self._pending_retry = False
        runner_state = getattr(self, "_monitor_runner_state", None)
        if runner_state is None or not runner_state.get_running():
            return
        runner_state.cancel_event.set()
        runner_state.pause_event.set()  # unblock
        self._monitor_signals.log_entry.emit("", "Cancelling upload run...", "warn")

    @staticmethod
    def _compute_retry_delay_minutes(
        retry_count: int, cfg: MonitorConfig
    ) -> int | None:
        """Return backoff delay in minutes for retry_count, or None if retries exhausted."""
        if cfg.max_retries <= 0 or retry_count <= 0 or retry_count > cfg.max_retries:
            return None
        delays = cfg.retry_delays_minutes or [1, 5, 15, 30]
        idx = min(retry_count - 1, len(delays) - 1)
        return max(1, int(delays[idx]))

    @staticmethod
    def _eligible_retry_folders(
        folders: list[str], state: MonitorState, cfg: MonitorConfig
    ) -> list[tuple[str, int]]:
        """Return failed folders that still have retry budget along with retry_count."""
        if cfg.max_retries <= 0:
            return []
        eligible: list[tuple[str, int]] = []
        for folder in folders:
            fs = state.get_folder_state(folder)
            if fs.last_error and 0 < fs.retry_count <= cfg.max_retries:
                eligible.append((folder, fs.retry_count))
        return eligible

    def _schedule_retry(self, delay_ms: int) -> None:
        if not self.monitor_config.monitor_enabled:
            return
        if hasattr(self, "_retry_timer"):
            self._retry_timer.start(max(1000, delay_ms))

    def _on_retry_timer_fired(self) -> None:
        if not self.monitor_config.monitor_enabled:
            self._pending_retry = False
            return
        if self._auto_pause_reason:
            self._pending_retry = True
            return
        runner_state = getattr(self, "_monitor_runner_state", None)
        if runner_state is not None and runner_state.get_running():
            return
        self._pending_retry = False
        self._start_run(full_rescan=False, trigger="retry")

    def _pause_uploads(self, reason: str) -> None:
        """Pause all upload activity."""
        rs = getattr(self, "_monitor_runner_state", None)
        if rs is not None:
            rs.set_paused(True)
            rs.pause_event.clear()
        signals = getattr(self, "_monitor_signals", None)
        if signals is not None:
            signals.paused_reason.emit(reason)
        if self._has_monitor_widget("btn_monitor_pause"):
            self.btn_monitor_pause.setText("Resume")

    def _resume_uploads(self) -> None:
        """Resume upload activity."""
        rs = getattr(self, "_monitor_runner_state", None)
        if rs is not None:
            rs.set_paused(False)
            rs.pause_event.set()
        if self._has_monitor_widget("btn_monitor_pause"):
            self.btn_monitor_pause.setText("Pause")
        if rs is not None and self._has_monitor_widget("progress_card"):
            if rs.get_running():
                self.progress_card.set_running(
                    rs.get_current_folder(),
                    rs.get_completed_folders(),
                    rs.get_total_folders(),
                )
            else:
                self.progress_card.set_idle()
        if rs is not None:
            dispatch_trigger: str | None = None
            lock = getattr(self, "_state_lock", None)
            if lock is not None:
                with lock:
                    if (
                        not self._auto_pause_reason
                        and self.monitor_config.monitor_enabled
                        and not rs.get_running()
                    ):
                        if getattr(self, "_pending_watcher_run", False):
                            self._pending_watcher_run = False
                            dispatch_trigger = "watcher"
                        elif getattr(self, "_pending_retry", False):
                            self._pending_retry = False
                            dispatch_trigger = "retry"
            elif (
                not self._auto_pause_reason
                and self.monitor_config.monitor_enabled
                and not rs.get_running()
            ):
                if getattr(self, "_pending_watcher_run", False):
                    self._pending_watcher_run = False
                    dispatch_trigger = "watcher"
                elif getattr(self, "_pending_retry", False):
                    self._pending_retry = False
                    dispatch_trigger = "retry"
            if dispatch_trigger is not None:
                self._start_run(full_rescan=False, trigger=dispatch_trigger)

    # ── Run Orchestration ──────────────────────────────────

    def _start_run(self, full_rescan: bool = False, trigger: str = "manual") -> None:
        """Start a batch upload run across all folders."""
        if self._is_monitor_inactive():
            return
        self._ensure_monitor_backends()
        assert self._monitor_runner_state is not None
        if self._monitor_runner_state.get_running():
            return
        if hasattr(self, "_retry_timer"):
            self._retry_timer.stop()
        self._pending_retry = False
        if trigger != "retry":
            self._pending_watcher_run = False

        folders = [f for f in self.monitor_config.folders if os.path.isdir(f)]
        if trigger == "retry":
            with self._state_lock:
                folders = [
                    f
                    for f, _ in self._eligible_retry_folders(
                        folders, self.monitor_state, self.monitor_config
                    )
                ]
        if not folders:
            self._monitor_signals.log_entry.emit(
                "", f"Run not started: no existing watched folders ({trigger})", "warn"
            )
            return

        self._monitor_runner_state.reset()
        self._monitor_runner_state.set_total_folders(len(folders))

        self._monitor_signals.state_changed.emit("running")
        self._monitor_signals.log_entry.emit(
            "",
            f"Run started: trigger={trigger} full_rescan={full_rescan} "
            f"folders={len(folders)}",
            "summary",
        )

        # Progress card
        if self._has_monitor_widget("progress_card"):
            self.progress_card.set_running(
                os.path.basename(folders[0]) or folders[0], 0, len(folders)
            )

        # Enable controls
        if self._has_monitor_widget("btn_monitor_pause"):
            self.btn_monitor_pause.setEnabled(True)
            self.btn_monitor_pause.setText("Pause")
        if self._has_monitor_widget("btn_monitor_cancel"):
            self.btn_monitor_cancel.setEnabled(True)
        if self._has_monitor_widget("btn_monitor_run"):
            self.btn_monitor_run.setEnabled(False)
        if self._has_monitor_widget("btn_monitor_full"):
            self.btn_monitor_full.setEnabled(False)

        # Resolve credentials on the GUI thread — Qt widgets must never be
        # read from the worker thread.
        server_url, api_key = self._resolve_monitor_credentials()

        # Run in thread
        self._monitor_thread = threading.Thread(
            target=self._run_all_folders,
            args=(folders, full_rescan, trigger, server_url, api_key),
            daemon=True,
        )
        self._monitor_thread.start()

    def _resolve_monitor_credentials(self) -> tuple[str, str]:
        """Resolve (server_url, api_key) from the config UI, with stored fallbacks."""
        server_url = ""
        api_key = ""
        config_inputs = self.inputs.get("config", {})
        server_widget = config_inputs.get("server")
        if server_widget and hasattr(server_widget, "text"):
            server_url = server_widget.text().strip()
        api_key_widget = config_inputs.get("api_key")
        if api_key_widget and hasattr(api_key_widget, "text"):
            api_key = api_key_widget.text().strip()
        # Fall back to stored config if UI not available
        if not server_url and hasattr(self, "app_config"):
            server_url = self.app_config.server_url or ""
        if not api_key and hasattr(self, "app_config"):
            from core.config_manager import get_secret_with_fallback

            api_key = get_secret_with_fallback(
                profile_name=self._monitor_profile_name(),
                key="api_key",
                provider=self.app_config.secrets_provider,
            )
        return server_url, api_key

    def _run_all_folders(
        self,
        folders: list[str],
        full_rescan: bool,
        trigger: str,
        server_url: str,
        api_key: str,
    ) -> None:
        """Thread target: upload all folders with parallelism."""
        from concurrent.futures import ThreadPoolExecutor, as_completed

        from core.folder_runner import UploadResult
        from core.monitor_state import MonitorStateStore

        state = self.monitor_state
        cfg = self.monitor_config
        rs = self._monitor_runner_state
        profile = self._monitor_profile_name()

        try:
            with self._state_lock:
                state.last_run_started_utc = datetime.now(UTC).isoformat()
                MonitorStateStore.save(state, profile)

            from core.profile_manager import profile_dir

            if cfg.log_dir:
                log_dir = cfg.log_dir
            else:
                default_log_dir = profile_dir(profile) / "logs"
                try:
                    if not default_log_dir.exists():
                        default_log_dir.mkdir(parents=True, exist_ok=True)
                        if os.name == "posix":
                            try:
                                os.chmod(default_log_dir, 0o700)
                            except OSError:
                                pass
                except OSError as exc:
                    self._safe_monitor_emit(
                        "log_entry",
                        "monitor",
                        f"Could not create monitor log directory {default_log_dir}: "
                        f"{exc}; continuing without file logs.",
                        "warn",
                    )
                log_dir = str(default_log_dir)

            total_uploaded = 0
            total_skipped = 0
            total_failed_folders = 0
            completed = 0

            max_workers = max(1, min(cfg.max_parallel_folders, len(folders)))
            skip_ssl = bool(getattr(self.app_config, "skip_ssl", False))
            client_timeout = int(getattr(self.app_config, "client_timeout_minutes", 60))

            with ThreadPoolExecutor(max_workers=max_workers) as executor:
                futures = {}
                for folder in folders:
                    future = executor.submit(
                        self._run_single_folder,
                        folder,
                        cfg,
                        server_url,
                        api_key,
                        full_rescan,
                        log_dir,
                        state,
                        rs,
                        skip_ssl,
                        client_timeout,
                    )
                    futures[future] = folder

                for future in as_completed(futures):
                    folder = futures[future]
                    try:
                        result: UploadResult = future.result()
                    except Exception as exc:
                        result = UploadResult(
                            folder=folder, success=False, message=f"Exception: {exc}"
                        )

                    completed += 1
                    rs.set_completed_folders(completed)

                    with self._state_lock:
                        if result.success:
                            folder_state = state.get_folder_state(folder)
                            folder_state.last_success_utc = datetime.now(
                                UTC
                            ).isoformat()
                            folder_state.retry_count = 0
                            folder_state.last_error = None
                            folder_state.pending_files.clear()
                            total_uploaded += result.files_uploaded
                            total_skipped += result.files_skipped
                        else:
                            total_failed_folders += 1
                            folder_state = state.get_folder_state(folder)
                            folder_state.retry_count += 1
                            folder_state.last_error = result.message

                        MonitorStateStore.save(state, profile)

                    # Aggregate for the UI progress card / tray status.
                    rs.set_aggregate_counters(
                        total_uploaded,
                        total_skipped,
                        total_failed_folders,
                        total_failed_folders,
                    )

                    self._safe_monitor_emit(
                        "progress_update",
                        os.path.basename(folder) or folder,
                        completed,
                        len(folders),
                        rs.get_current_file(),
                        result.files_uploaded,
                        result.files_skipped,
                        result.files_errored,
                    )

                    self._safe_monitor_emit(
                        "log_entry",
                        os.path.basename(folder) or folder,
                        f"Folder complete: {result.message} "
                        f"({result.duration_seconds:.1f}s)",
                        "success" if result.success else "error",
                    )

                    # Check cancel
                    if rs.cancel_event.is_set():
                        for pending in futures:
                            pending.cancel()
                        break

            # Complete
            with self._state_lock:
                state.last_run_finished_utc = datetime.now(UTC).isoformat()
                if rs.cancel_event.is_set() and completed < len(folders):
                    state.last_run_result = "cancelled"
                elif total_failed_folders == 0:
                    state.last_run_result = "success"
                elif completed > total_failed_folders:
                    state.last_run_result = "partial"
                else:
                    state.last_run_result = "failure"
                MonitorStateStore.save(state, profile)

            self._safe_monitor_emit("state_changed", "complete")
            self._safe_monitor_emit(
                "log_entry",
                "",
                f"Run complete: {total_uploaded} uploaded, {total_skipped} skipped, "
                f"{total_failed_folders} folders failed",
                "summary",
            )
            if (
                total_failed_folders > 0
                and not rs.cancel_event.is_set()
                and cfg.monitor_enabled
            ):
                with self._state_lock:
                    eligible = self._eligible_retry_folders(folders, state, cfg)
                max_failed_retry = max((rc for _, rc in eligible), default=0)
                delay_min = self._compute_retry_delay_minutes(max_failed_retry, cfg)
                if delay_min is not None:
                    self._safe_monitor_emit(
                        "log_entry",
                        "",
                        f"Scheduling retry {max_failed_retry}/{cfg.max_retries} in {delay_min} min",
                        "warn",
                    )
                    self._safe_monitor_emit("retry_requested", delay_min * 60 * 1000)
        except Exception as exc:
            # Never leave rs.running stuck True: any worker-thread failure
            # must release the run lock so future runs can start.
            self._safe_monitor_emit("log_entry", "", f"Run aborted: {exc}", "error")
            self._safe_monitor_emit("state_changed", "complete")
        finally:
            rs.set_running(False)
            rs.set_current_file("")
            rs.set_current_folder("")
            should_dispatch_watcher = False
            lock = getattr(self, "_state_lock", None)
            if lock is not None:
                with lock:
                    current_owner = getattr(self, "_monitor_state_owner", None)
                    profile = self._monitor_profile_name()
                    should_dispatch_watcher = (
                        bool(getattr(self, "_pending_watcher_run", False))
                        and cfg.monitor_enabled
                        and not rs.cancel_event.is_set()
                        and not self._auto_pause_reason
                        and not self._is_monitor_inactive()
                        and (current_owner is None or current_owner == profile)
                    )
            else:
                current_owner = getattr(self, "_monitor_state_owner", None)
                profile = self._monitor_profile_name()
                should_dispatch_watcher = (
                    bool(getattr(self, "_pending_watcher_run", False))
                    and cfg.monitor_enabled
                    and not rs.cancel_event.is_set()
                    and not self._auto_pause_reason
                    and not self._is_monitor_inactive()
                    and (current_owner is None or current_owner == profile)
                )
            if should_dispatch_watcher:
                self._safe_monitor_emit("run_requested", False, "watcher")

    def _safe_monitor_emit(self, signal_name: str, *args) -> None:
        """Emit a monitor signal, ignoring RuntimeError after Qt teardown."""
        signals = getattr(self, "_monitor_signals", None)
        if signals is None:
            return
        sig = getattr(signals, signal_name, None)
        if sig is None:
            return
        try:
            sig.emit(*args)
        except RuntimeError:
            pass

    def _run_single_folder(
        self,
        folder: str,
        cfg: MonitorConfig,
        server_url: str,
        api_key: str,
        full_rescan: bool,
        log_dir: str,
        state: MonitorState,
        rs: RunnerState,
        skip_ssl: bool = False,
        client_timeout_minutes: int = 60,
    ) -> UploadResult:
        """Run upload for a single folder."""
        from core.folder_runner import (
            UploadResult,
            count_pending_files,
            run_folder_upload,
        )

        if rs.cancel_event.is_set():
            result = UploadResult()
            result.success = False
            result.message = "Cancelled"
            return result

        with self._state_lock:
            folder_state = state.get_folder_state(folder)

        if full_rescan:
            since = datetime.min.replace(tzinfo=UTC)
        elif folder_state.last_success_utc:
            try:
                since = datetime.fromisoformat(folder_state.last_success_utc)
            except (ValueError, TypeError):
                since = datetime.now(UTC) - timedelta(days=cfg.days_back)
        else:
            since = datetime.now(UTC) - timedelta(days=cfg.days_back)

        # Count pending files for duplicate awareness
        filter_rules = cfg.get_folder_filter(folder)
        pending_count = count_pending_files(folder, since, filter_rules)
        self._safe_monitor_emit(
            "log_entry",
            os.path.basename(folder) or folder,
            f"Pre-scan: ~{pending_count} files since {since.strftime('%Y-%m-%d')}",
            "info",
        )

        # Monitor options are execution configuration, independent of global UI mode.
        advanced_state = cfg.advanced_state

        return run_folder_upload(
            folder=folder,
            config=cfg,
            server_url=server_url,
            api_key=api_key,
            since_utc=since,
            log_dir=log_dir,
            state=rs,
            on_log=lambda fk, msg: self._safe_monitor_emit(
                "log_entry", fk, msg, "info"
            ),
            advanced_state=advanced_state,
            skip_ssl=skip_ssl,
            client_timeout_minutes=client_timeout_minutes,
        )

    # ── Signal Handlers ────────────────────────────────────

    def _on_monitor_log(self, folder: str, message: str, level: str = "info") -> None:
        """Handle a log entry from the monitor."""
        if self._is_monitor_inactive():
            return
        if self._has_monitor_widget("activity_feed"):
            self.activity_feed.add_entry(folder, message, level)

    def _on_progress_update(
        self,
        folder: str,
        completed: int,
        total: int,
        current_file: str,
        uploaded: int,
        skipped: int,
        failed: int,
    ) -> None:
        """Handle a progress update."""
        if self._is_monitor_inactive():
            return
        self._monitor_runner_state.set_current_folder(folder)
        self._monitor_runner_state.set_current_file(current_file)
        if self._has_monitor_widget("progress_card"):
            self.progress_card.set_running(
                folder,
                completed,
                total,
                uploaded=uploaded,
                skipped=skipped,
                failed=failed,
            )

    def _on_monitor_state_changed(self, new_state: str) -> None:
        """Handle state changes from the monitor."""
        if self._is_monitor_inactive():
            return
        if new_state == "idle":
            if self._has_monitor_widget("progress_card"):
                self.progress_card.set_idle()
        elif new_state == "running":
            if hasattr(self, "tray_manager"):
                self.tray_manager.set_status("Running…")
        elif new_state == "paused":
            if hasattr(self, "tray_manager"):
                self.tray_manager.set_status("Paused")
        elif new_state == "complete":
            rs = self._monitor_runner_state
            uploaded, skipped, _errored, failed = rs.get_aggregate_counters()
            if self._has_monitor_widget("progress_card"):
                # Always reset the card away from "Running" on completion,
                # including after a cancel.
                if uploaded or failed or skipped:
                    self.progress_card.set_complete(uploaded, failed)
                else:
                    self.progress_card.set_idle()
            # Reset controls
            if self._has_monitor_widget("btn_monitor_run"):
                self.btn_monitor_run.setEnabled(True)
            if self._has_monitor_widget("btn_monitor_full"):
                self.btn_monitor_full.setEnabled(True)
            if self._has_monitor_widget("btn_monitor_pause"):
                self.btn_monitor_pause.setEnabled(False)
                self.btn_monitor_pause.setText("Pause")
            if self._has_monitor_widget("btn_monitor_cancel"):
                self.btn_monitor_cancel.setEnabled(False)
            if hasattr(self, "tray_manager"):
                self.tray_manager.set_status("Idle")

    def _sync_monitor_run_controls(self) -> None:
        """Sync lazy Monitor tab buttons and progress card with active runner state."""
        rs = getattr(self, "_monitor_runner_state", None)
        running = bool(rs is not None and rs.get_running())
        paused = bool(running and rs.get_paused())
        if self._has_monitor_widget("btn_monitor_run"):
            self.btn_monitor_run.setEnabled(not running)
        if self._has_monitor_widget("btn_monitor_full"):
            self.btn_monitor_full.setEnabled(not running)
        if self._has_monitor_widget("btn_monitor_pause"):
            self.btn_monitor_pause.setEnabled(running)
            self.btn_monitor_pause.setText("Resume" if paused else "Pause")
        if self._has_monitor_widget("btn_monitor_cancel"):
            self.btn_monitor_cancel.setEnabled(running)
        if self._has_monitor_widget("progress_card") and running and rs is not None:
            if paused:
                reason = getattr(self, "_auto_pause_reason", None) or "Manually paused"
                self.progress_card.set_paused(reason)
            else:
                uploaded, skipped, _errored, failed = rs.get_aggregate_counters()
                self.progress_card.set_running(
                    rs.get_current_folder(),
                    rs.get_completed_folders(),
                    rs.get_total_folders(),
                    uploaded=uploaded,
                    skipped=skipped,
                    failed=failed,
                )

    def _on_paused_reason(self, reason: str) -> None:
        """Handle auto-pause reason."""
        if self._is_monitor_inactive():
            return
        if self._has_monitor_widget("progress_card"):
            self.progress_card.set_paused(reason)

    # ── Shutdown ───────────────────────────────────────────

    def shutdown_monitor(self) -> None:
        """Clean shutdown of the monitor subsystem."""
        save_timer = getattr(self, "_monitor_save_debounce", None)
        if save_timer is not None and save_timer.isActive():
            save_timer.stop()
            if hasattr(self, "_save_monitor_state"):
                self._save_monitor_state(reactivate=False)
        self._monitor_shutdown = True
        signals = getattr(self, "_monitor_signals", None)
        if (
            not getattr(self, "_monitor_signals_disconnected", False)
            and signals is not None
        ):
            self._monitor_signals_disconnected = True
            for sig in (
                signals.log_entry,
                signals.progress_update,
                signals.state_changed,
                signals.paused_reason,
                signals.activity_changed,
                signals.network_status_checked,
                signals.network_status_result,
                signals.retry_requested,
                signals.run_requested,
            ):
                try:
                    sig.disconnect()
                except (RuntimeError, TypeError):
                    pass
        if getattr(self, "_monitor_runner_state", None) is not None:
            self._monitor_runner_state.cancel_event.set()
            self._monitor_runner_state.pause_event.set()
        self._scheduler_timer.stop()
        self._network_timer.stop()
        if hasattr(self, "_retry_timer"):
            self._retry_timer.stop()
        self._pending_retry = False
        if getattr(self, "_watcher", None) is not None:
            self._watcher.stop()
        if hasattr(self, "_activity_monitor") and self._activity_monitor:
            self._activity_monitor.stop()
            self._activity_monitor = None
        if self._monitor_thread and self._monitor_thread.is_alive():
            self._monitor_thread.join(timeout=10)
        if hasattr(self, "tray_manager"):
            self.tray_manager.shutdown()
        if getattr(self, "monitor_state", None) is not None:
            from core.monitor_state import MonitorStateStore

            with self._state_lock:
                MonitorStateStore.save(self.monitor_state, self._monitor_profile_name())
