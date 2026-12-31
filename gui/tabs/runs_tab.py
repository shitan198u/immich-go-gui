"""Dedicated Runs view embedding TerminalCanvas and per-profile Run History."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from core import (
    CommandPlan,
    RunController,
    RunRecord,
    RunStatus,
    clear_run_history,
    delete_run_record,
    load_run_history,
    read_run_log,
    reconcile_interrupted_runs,
    resolve_profile_name,
)
from core.run_history import is_inside_profile_runs_dir
from gui.widgets import ElidingLabel, TerminalCanvas


def _format_duration(seconds: float) -> str:
    total = max(0, round(seconds))
    mins, secs = divmod(total, 60)
    hours, mins = divmod(mins, 60)
    if hours:
        return f"{hours:d}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


def _format_timestamp(iso_str: str) -> str:
    if not iso_str:
        return ""
    try:
        dt = datetime.fromisoformat(iso_str).astimezone()
        return dt.strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return iso_str


def _status_label(record: RunRecord) -> str:
    if record.status == RunStatus.RUNNING:
        return "Running"
    if record.status == RunStatus.SUCCEEDED:
        return "Succeeded (exit 0)"
    if record.status == RunStatus.CANCELLED:
        return "Cancelled"
    if record.status == RunStatus.INTERRUPTED:
        return "Interrupted"
    code = record.exit_code if record.exit_code is not None else "?"
    return f"Failed (exit {code})"


class RunsPage(QWidget):
    """Top-level Runs view combining live PTY terminal, completion card, and history."""

    runFinished = Signal(object)  # RunRecord
    runAgainRequested = Signal(object)  # RunRecord

    def __init__(self, host: Any = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.host = host
        self.setObjectName("RunsPage")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)

        self._controller: RunController | None = None
        self._last_plan: CommandPlan | None = None
        self._last_plan_key: tuple[str, str] | None = None
        self._last_finalized_run_id: str | None = None
        self._displayed_record: RunRecord | None = None
        self._search_matches: list[tuple[int, int, int]] = []
        self._search_index = -1

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(120)
        self._poll_timer.timeout.connect(self._on_poll_controller)

        self._build_ui()
        self.refresh_history()
        self.refresh_theme()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 16, 24, 16)
        root.setSpacing(12)

        # ── Run Header Bar ───────────────────────────────────
        self.header_card = QFrame()
        self.header_card.setObjectName("Card")
        hdr_lay = QHBoxLayout(self.header_card)
        hdr_lay.setContentsMargins(16, 12, 16, 12)
        hdr_lay.setSpacing(10)

        meta_col = QVBoxLayout()
        meta_col.setContentsMargins(0, 0, 0, 0)
        meta_col.setSpacing(2)

        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(8)
        self.lbl_run_title = QLabel("No run selected")
        self.lbl_run_title.setObjectName("RunTitle")
        self.lbl_run_title.setStyleSheet("font-weight: 600; font-size: 14px;")
        title_row.addWidget(self.lbl_run_title)

        self.lbl_mode_badge = QLabel("")
        self.lbl_mode_badge.setObjectName("ReqBadge")
        self.lbl_mode_badge.setVisible(False)
        title_row.addWidget(self.lbl_mode_badge)

        self.lbl_status_badge = QLabel("Idle")
        self.lbl_status_badge.setObjectName("StatusText")
        title_row.addWidget(self.lbl_status_badge)
        title_row.addStretch()
        meta_col.addLayout(title_row)

        self.lbl_run_meta = ElidingLabel(
            "Launch Preview (Dry Run) or Run Command from Upload, Archive, or Stack.",
            Qt.TextElideMode.ElideRight,
        )
        self.lbl_run_meta.setObjectName("Hint")
        self.lbl_run_meta.setMinimumWidth(0)
        meta_col.addWidget(self.lbl_run_meta)
        hdr_lay.addLayout(meta_col, 1)

        self.lbl_elapsed = QLabel("00:00")
        self.lbl_elapsed.setObjectName("Crumb")
        hdr_lay.addWidget(self.lbl_elapsed)

        self.btn_quit_tui = QPushButton("Close TUI (Enter)")
        self.btn_quit_tui.setToolTip(
            "Send Enter to exit immich-go cleanly once 'Upload completed' appears"
        )
        self.btn_quit_tui.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_quit_tui.setEnabled(False)
        self.btn_quit_tui.clicked.connect(self._on_quit_tui_clicked)
        hdr_lay.addWidget(self.btn_quit_tui)

        self.btn_cancel_run = QPushButton("Cancel Run")
        self.btn_cancel_run.setObjectName("BtnPreview")
        self.btn_cancel_run.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_cancel_run.setEnabled(False)
        self.btn_cancel_run.clicked.connect(self._on_cancel_clicked)
        hdr_lay.addWidget(self.btn_cancel_run)

        self.btn_copy_cmd = QPushButton("Copy Command")
        self.btn_copy_cmd.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_copy_cmd.setEnabled(False)
        self.btn_copy_cmd.clicked.connect(self._on_copy_command)
        hdr_lay.addWidget(self.btn_copy_cmd)

        self.btn_find_toggle = QPushButton("Find")
        self.btn_find_toggle.setCheckable(True)
        self.btn_find_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_find_toggle.toggled.connect(self._toggle_find_bar)
        hdr_lay.addWidget(self.btn_find_toggle)

        self.btn_history_toggle = QPushButton("History")
        self.btn_history_toggle.setCheckable(True)
        self.btn_history_toggle.setChecked(True)
        self.btn_history_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_history_toggle.toggled.connect(self._toggle_history_panel)
        hdr_lay.addWidget(self.btn_history_toggle)

        root.addWidget(self.header_card)

        # ── Inline Find Bar ──────────────────────────────────
        self.find_bar = QFrame()
        self.find_bar.setObjectName("Card")
        self.find_bar.setVisible(False)
        find_lay = QHBoxLayout(self.find_bar)
        find_lay.setContentsMargins(12, 8, 12, 8)
        find_lay.setSpacing(8)

        self.find_input = QLineEdit()
        self.find_input.setPlaceholderText("Find in terminal scrollback or log…")
        self.find_input.textChanged.connect(self._on_find_text_changed)
        self.find_input.returnPressed.connect(self._on_find_next)
        find_lay.addWidget(self.find_input, 1)

        self.lbl_find_count = QLabel("0 / 0")
        self.lbl_find_count.setObjectName("Hint")
        find_lay.addWidget(self.lbl_find_count)

        self.btn_find_prev = QPushButton("Prev")
        self.btn_find_prev.clicked.connect(self._on_find_prev)
        find_lay.addWidget(self.btn_find_prev)

        self.btn_find_next = QPushButton("Next")
        self.btn_find_next.clicked.connect(self._on_find_next)
        find_lay.addWidget(self.btn_find_next)

        self.btn_find_close = QPushButton("Close")
        self.btn_find_close.clicked.connect(
            lambda: self.btn_find_toggle.setChecked(False)
        )
        find_lay.addWidget(self.btn_find_close)
        root.addWidget(self.find_bar)

        # ── Completion Banner ────────────────────────────────
        self.completion_banner = QFrame()
        self.completion_banner.setObjectName("Card")
        self.completion_banner.setVisible(False)
        ban_lay = QHBoxLayout(self.completion_banner)
        ban_lay.setContentsMargins(14, 10, 14, 10)
        ban_lay.setSpacing(10)

        ban_text_col = QVBoxLayout()
        ban_text_col.setContentsMargins(0, 0, 0, 0)
        ban_text_col.setSpacing(2)
        self.lbl_banner_title = QLabel("")
        self.lbl_banner_title.setStyleSheet("font-weight: 600;")
        ban_text_col.addWidget(self.lbl_banner_title)
        self.lbl_banner_sub = QLabel("")
        self.lbl_banner_sub.setObjectName("Hint")
        self.lbl_banner_sub.setWordWrap(True)
        ban_text_col.addWidget(self.lbl_banner_sub)
        ban_lay.addLayout(ban_text_col, 1)

        self.btn_run_again = QPushButton("Run Again")
        self.btn_run_again.setObjectName("BtnRun")
        self.btn_run_again.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_run_again.clicked.connect(self._on_run_again)
        ban_lay.addWidget(self.btn_run_again)

        self.btn_open_log = QPushButton("Open Log")
        self.btn_open_log.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_open_log.clicked.connect(self._on_open_log)
        ban_lay.addWidget(self.btn_open_log)

        self.btn_open_dest = QPushButton("Open Folder")
        self.btn_open_dest.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_open_dest.setVisible(False)
        self.btn_open_dest.clicked.connect(self._on_open_destination)
        ban_lay.addWidget(self.btn_open_dest)

        root.addWidget(self.completion_banner)

        # ── Main Terminal + History Split ────────────────────
        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setChildrenCollapsible(False)

        self.terminal_frame = QFrame()
        self.terminal_frame.setObjectName("TerminalContainer")
        tf_lay = QVBoxLayout(self.terminal_frame)
        tf_lay.setContentsMargins(2, 2, 2, 2)
        tf_lay.setSpacing(0)

        self.terminal_canvas = TerminalCanvas(self.terminal_frame)
        self.terminal_canvas.findRequested.connect(
            lambda: self.btn_find_toggle.setChecked(True)
        )
        self.terminal_canvas.contentInvalidated.connect(
            self._on_terminal_content_changed
        )
        tf_lay.addWidget(self.terminal_canvas)

        self.splitter.addWidget(self.terminal_frame)

        # Right-hand Run History Panel
        self.history_panel = QFrame()
        self.history_panel.setObjectName("Card")
        self.history_panel.setMinimumWidth(220)
        self.history_panel.setMaximumWidth(270)
        hist_lay = QVBoxLayout(self.history_panel)
        hist_lay.setContentsMargins(12, 12, 12, 12)
        hist_lay.setSpacing(8)

        lbl_hist = QLabel("RUN HISTORY")
        lbl_hist.setObjectName("CardTitle")
        hist_lay.addWidget(lbl_hist)

        self.history_list = QListWidget()
        self.history_list.setObjectName("WatchedFolderList")
        self.history_list.setWordWrap(True)
        self.history_list.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.history_list.currentItemChanged.connect(self._on_history_selection_changed)
        hist_lay.addWidget(self.history_list, 1)

        hist_actions = QHBoxLayout()
        hist_actions.setContentsMargins(0, 0, 0, 0)
        hist_actions.setSpacing(8)

        self.btn_delete_run = QPushButton("Delete")
        self.btn_delete_run.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_delete_run.setEnabled(False)
        self.btn_delete_run.clicked.connect(self._on_delete_selected_history)
        hist_actions.addWidget(self.btn_delete_run, 1)

        self.btn_clear_history = QPushButton("Clear")
        self.btn_clear_history.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_clear_history.clicked.connect(self._on_clear_history)
        hist_actions.addWidget(self.btn_clear_history, 1)
        hist_lay.addLayout(hist_actions)

        self.splitter.addWidget(self.history_panel)
        self.splitter.setStretchFactor(0, 4)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setSizes([960, 240])

        root.addWidget(self.splitter, 1)

    def has_active_run(self) -> bool:
        return self._controller is not None and not self._controller.finished

    def active_controller(self) -> RunController | None:
        return self._controller

    def attach_controller(self, controller: RunController, plan: CommandPlan) -> None:
        """Bind a newly started RunController + CommandPlan and show live PTY output."""
        self._controller = controller
        self._last_plan = plan
        self._last_plan_key = (controller.run_id, controller.record.profile_name)
        self._last_finalized_run_id = None
        self._displayed_record = controller.record
        self.completion_banner.setVisible(False)
        self.terminal_canvas.attach_session(controller.session, interactive=True)
        self.terminal_canvas.setFocus()
        self._update_header_for_record(controller.record)
        self.btn_quit_tui.setEnabled(True)
        self.btn_cancel_run.setEnabled(True)
        self.btn_copy_cmd.setEnabled(bool(controller.record.display_command))
        self.refresh_history(
            select_run_id=controller.run_id,
            profile_name=controller.record.profile_name,
        )
        if not self._poll_timer.isActive():
            self._poll_timer.start()

    def _effective_profile_name(self, profile_name: str | None = None) -> str:
        return resolve_profile_name(
            profile_name, getattr(self.host, "app_config", None)
        )

    def reusable_plan_for(self, record: RunRecord) -> CommandPlan | None:
        """Return the cached CommandPlan if it matches *record* cleanly."""
        if (
            isinstance(self._last_plan, CommandPlan)
            and self._last_plan_key == (record.run_id, record.profile_name)
            and self._last_plan.tab_key == record.tab_key
            and bool(self._last_plan.dry_run) == bool(record.dry_run)
        ):
            return self._last_plan
        return None

    def _finalize_finished_run(
        self, ctrl: RunController, finished_record: RunRecord
    ) -> None:
        self._poll_timer.stop()
        self.btn_quit_tui.setEnabled(False)
        self.btn_cancel_run.setEnabled(False)
        if self._last_finalized_run_id == finished_record.run_id:
            return
        self._last_finalized_run_id = finished_record.run_id
        viewing_this = (
            self._displayed_record is None
            or self._displayed_record.run_id == finished_record.run_id
        )
        if viewing_this:
            self._displayed_record = finished_record
            self._update_header_for_record(finished_record)
            self._update_completion_banner(finished_record)
            self.refresh_history(
                select_run_id=finished_record.run_id,
                profile_name=finished_record.profile_name,
            )
            try:
                has_visible_text = bool(ctrl.session.viewport_plain_text().strip())
            except Exception:
                has_visible_text = False
            if ctrl.cancelled or not has_visible_text:
                self.show_record(finished_record)
            else:
                self.terminal_canvas.set_interactive(False)
        else:
            assert self._displayed_record is not None
            self.refresh_history(
                select_run_id=self._displayed_record.run_id,
                profile_name=self._displayed_record.profile_name,
            )
        self.runFinished.emit(finished_record)

    def _on_poll_controller(self) -> None:
        ctrl = self._controller
        if ctrl is None:
            self._poll_timer.stop()
            return

        if self._displayed_record and self._displayed_record.run_id == ctrl.run_id:
            self.lbl_elapsed.setText(_format_duration(ctrl.elapsed_seconds()))

        finished_record = ctrl.poll()
        if finished_record is not None:
            self._finalize_finished_run(ctrl, finished_record)

    def _update_header_for_record(self, record: RunRecord) -> None:
        tab_title = (
            record.tab_key.replace("-", " ").title() if record.tab_key else "Run"
        )
        self.lbl_run_title.setText(tab_title)
        self.lbl_mode_badge.setText("DRY RUN" if record.dry_run else "LIVE")
        self.lbl_mode_badge.setVisible(True)
        self.lbl_status_badge.setText(_status_label(record))
        ts = _format_timestamp(record.started_at)
        meta_text = f"Profile: {record.profile_name}  •  Started: {ts}"
        self.lbl_run_meta.setText(meta_text)
        self.lbl_run_meta.setToolTip(meta_text)
        self.lbl_elapsed.setText(_format_duration(record.duration_seconds))
        self.btn_copy_cmd.setEnabled(bool(record.display_command))

    def _update_completion_banner(self, record: RunRecord) -> None:
        if record.status == RunStatus.RUNNING:
            self.completion_banner.setVisible(False)
            return

        dur = _format_duration(record.duration_seconds)
        title = _status_label(record)
        notes: list[str] = [f"Duration: {dur}"]
        if record.dry_run:
            notes.append("Dry run — No changes were made.")
        self.lbl_banner_title.setText(title)
        self.lbl_banner_sub.setText("  •  ".join(notes))

        can_replay = self.reusable_plan_for(record) is not None
        self.btn_run_again.setVisible(can_replay or self.host is not None)
        log_ok = bool(
            record.log_path
            and Path(record.log_path).is_file()
            and is_inside_profile_runs_dir(Path(record.log_path), record.profile_name)
        )
        self.btn_open_log.setEnabled(log_ok)
        dest_ok = bool(
            record.destination_path and Path(record.destination_path).is_dir()
        )
        self.btn_open_dest.setVisible(dest_ok)
        self.completion_banner.setVisible(True)

    def show_record(self, record: RunRecord) -> None:
        """Display a persisted RunRecord and load its log into the terminal view."""
        if (
            self._controller is not None
            and not self._controller.finished
            and record.run_id == self._controller.run_id
        ):
            self._displayed_record = self._controller.record
            self.completion_banner.setVisible(False)
            self.terminal_canvas.attach_session(
                self._controller.session, interactive=True
            )
            self._update_header_for_record(self._controller.record)
            self.btn_quit_tui.setEnabled(True)
            self.btn_cancel_run.setEnabled(True)
            return

        self._displayed_record = record
        self.btn_quit_tui.setEnabled(False)
        self.btn_cancel_run.setEnabled(False)
        self._update_header_for_record(record)
        self._update_completion_banner(record)
        log_text = read_run_log(record)
        if not log_text and record.display_command:
            log_text = f"$ {record.display_command}\n\n[No saved output for this run.]"
        self.terminal_canvas.show_static_text(log_text)

    def refresh_history(
        self,
        *,
        select_run_id: str | None = None,
        profile_name: str | None = None,
    ) -> None:
        profile = self._effective_profile_name(profile_name)
        records = load_run_history(profile)
        self.history_list.blockSignals(True)
        try:
            self.history_list.clear()
            selected_row = -1
            for idx, rec in enumerate(records):
                mode = "Dry Run" if rec.dry_run else "Live"
                ts = _format_timestamp(rec.started_at)
                label = f"[{rec.status.value.upper()}] {rec.tab_key} ({mode})\n{ts} • {_format_duration(rec.duration_seconds)}"
                item = QListWidgetItem(label)
                item.setData(Qt.ItemDataRole.UserRole, rec)
                self.history_list.addItem(item)
                if select_run_id and rec.run_id == select_run_id:
                    selected_row = idx
            if selected_row >= 0:
                self.history_list.setCurrentRow(selected_row)
                self.btn_delete_run.setEnabled(True)
            else:
                self.btn_delete_run.setEnabled(False)
        finally:
            self.history_list.blockSignals(False)

    def on_profile_changed(self, profile_name: str = "") -> None:
        target_profile = self._effective_profile_name(profile_name)
        try:
            reconcile_interrupted_runs(target_profile)
        except OSError as exc:
            log = getattr(self.host, "log", None)
            if log is not None:
                log.warning(
                    "Failed to reconcile interrupted runs for profile %s: %s",
                    target_profile,
                    exc,
                )
        if not self.has_active_run():
            self._last_plan = None
            self._last_plan_key = None
        self.refresh_history(profile_name=target_profile)
        if not self.has_active_run():
            self._displayed_record = None
            self.completion_banner.setVisible(False)
            self.lbl_run_title.setText("No run selected")
            self.lbl_mode_badge.setVisible(False)
            self.lbl_status_badge.setText("Idle")
            self.lbl_elapsed.setText("00:00")
            self.btn_copy_cmd.setEnabled(False)
            self.terminal_canvas.detach_session()

    def _on_history_selection_changed(
        self, current: QListWidgetItem | None, _previous: QListWidgetItem | None
    ) -> None:
        if current is None:
            self.btn_delete_run.setEnabled(False)
            return
        rec = current.data(Qt.ItemDataRole.UserRole)
        self.btn_delete_run.setEnabled(
            rec is not None
            and (
                not self.has_active_run()
                or (
                    self._controller is not None
                    and rec.run_id != self._controller.run_id
                )
            )
        )
        if isinstance(rec, RunRecord):
            self.show_record(rec)

    def cancel_active_run(self) -> bool:
        ctrl = self._controller
        if ctrl is None or ctrl.finished:
            return True
        finished = ctrl.cancel()
        if finished is None:
            # Persistence failed transiently or child exit is pending; keep
            # polling so _on_poll_controller retries without wedging the UI.
            self.btn_quit_tui.setEnabled(False)
            self.btn_cancel_run.setEnabled(False)
            if not self._poll_timer.isActive():
                self._poll_timer.start()
            return False
        self._finalize_finished_run(ctrl, finished)
        return True

    def _on_quit_tui_clicked(self) -> None:
        ctrl = self._controller
        if ctrl is not None and not ctrl.finished:
            ctrl.write_bytes(b"\r")
            self.terminal_canvas.setFocus()

    def _on_cancel_clicked(self) -> None:
        if not self.has_active_run():
            return
        reply = QMessageBox.question(
            self,
            "Cancel Active Run",
            "Stop the running immich-go process?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self.cancel_active_run()

    def _on_copy_command(self) -> None:
        rec = self._displayed_record
        if rec is None or not rec.display_command:
            return
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(rec.display_command)
            self.btn_copy_cmd.setText("Copied!")
            QTimer.singleShot(1400, lambda: self.btn_copy_cmd.setText("Copy Command"))

    def _toggle_find_bar(self, checked: bool) -> None:
        self.find_bar.setVisible(checked)
        if checked:
            self.find_input.setFocus()
            self.find_input.selectAll()
            self._on_find_text_changed(self.find_input.text())
        else:
            self._search_matches = []
            self._search_index = -1
            self.lbl_find_count.setText("0 / 0")
            self.terminal_canvas.clear_search()

    def _on_terminal_content_changed(self) -> None:
        if self.find_bar.isHidden():
            self._search_matches = []
            self._search_index = -1
            self.lbl_find_count.setText("0 / 0")
            return
        query = self.find_input.text()
        if query:
            self._search_matches = self.terminal_canvas.refresh_search(query)
            self._search_index = self.terminal_canvas.active_search_index()
        else:
            self._search_matches = []
            self._search_index = -1
        self._update_find_count()

    def _on_find_text_changed(self, query: str) -> None:
        self._search_matches = self.terminal_canvas.search(query)
        self._search_index = 0 if self._search_matches else -1
        self._update_find_count()

    def _on_find_next(self) -> None:
        if not self._search_matches:
            return
        self._search_index = (self._search_index + 1) % len(self._search_matches)
        self.terminal_canvas.set_search_matches(
            self._search_matches, self._search_index
        )
        self._update_find_count()

    def _on_find_prev(self) -> None:
        if not self._search_matches:
            return
        self._search_index = (self._search_index - 1) % len(self._search_matches)
        self.terminal_canvas.set_search_matches(
            self._search_matches, self._search_index
        )
        self._update_find_count()

    def _update_find_count(self) -> None:
        total = len(self._search_matches)
        pos = self._search_index + 1 if 0 <= self._search_index < total else 0
        self.lbl_find_count.setText(f"{pos} / {total}")

    def _toggle_history_panel(self, checked: bool) -> None:
        self.history_panel.setVisible(checked)

    def _on_run_again(self) -> None:
        rec = self._displayed_record
        if rec is not None:
            self.runAgainRequested.emit(rec)

    def _on_open_log(self) -> None:
        rec = self._displayed_record
        if rec is None or not rec.log_path:
            return
        path = Path(rec.log_path)
        if path.is_file() and is_inside_profile_runs_dir(path, rec.profile_name):
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def _on_open_destination(self) -> None:
        rec = self._displayed_record
        if rec is None or not rec.destination_path:
            return
        path = Path(rec.destination_path)
        if path.is_dir():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def _on_delete_selected_history(self) -> None:
        item = self.history_list.currentItem()
        if item is None:
            return
        rec = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(rec, RunRecord):
            return
        if (
            self._controller
            and not self._controller.finished
            and rec.run_id == self._controller.run_id
        ):
            return
        delete_run_record(rec.run_id, rec.profile_name)
        self.refresh_history()
        if self._displayed_record and self._displayed_record.run_id == rec.run_id:
            self._displayed_record = None
            self.completion_banner.setVisible(False)
            self.terminal_canvas.detach_session()

    def _on_clear_history(self) -> None:
        if self.has_active_run():
            QMessageBox.information(
                self,
                "Run Active",
                "Wait for or cancel the active run before clearing history.",
            )
            return
        profile = self._effective_profile_name()
        try:
            clear_run_history(profile)
        except OSError as exc:
            QMessageBox.warning(
                self,
                "Clear History Failed",
                f"Could not clear run history:\n\n{exc}",
            )
            return
        self._displayed_record = None
        self.completion_banner.setVisible(False)
        self.terminal_canvas.detach_session()
        self.refresh_history()

    def refresh_theme(self, theme: str | None = None) -> None:
        self.terminal_canvas.refresh_theme(theme)
