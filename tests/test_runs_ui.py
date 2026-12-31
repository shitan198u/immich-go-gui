"""GUI tests for TerminalCanvas, RunsPage, and close-while-running lifecycle."""

from __future__ import annotations

from pathlib import Path

import alacritty_pty
from PySide6.QtCore import Qt
from PySide6.QtGui import QCloseEvent, QKeyEvent
from PySide6.QtWidgets import QMessageBox

from core.models import CommandPlan, RunRecord, RunStatus
from core.run_engine import RunController
from core.run_history import save_run_log, upsert_run_record
from gui.widgets.terminal_canvas import TerminalCanvas


def test_terminal_canvas_renders_and_translates_keys(qapp) -> None:
    canvas = TerminalCanvas()
    canvas.resize(600, 300)
    session = alacritty_pty.PtySession.new_virtual(cols=70, rows=15, scrollback=200)
    session.feed_bytes(b"\x1b[38;2;79;179;164mHello Canvas\x1b[0m\r\nSecond Line")
    canvas.attach_session(session, interactive=True)
    canvas.show()
    qapp.processEvents()

    matches = canvas.search("Hello")
    assert len(matches) == 1
    pixmap = canvas.grab()
    assert not pixmap.isNull()

    # Verify key translation for special keys and Ctrl+C
    ev_up = QKeyEvent(
        QKeyEvent.Type.KeyPress, Qt.Key.Key_Up, Qt.KeyboardModifier.NoModifier
    )
    assert canvas._translate_key_event(ev_up, app_cursor=False) == b"\x1b[A"
    assert canvas._translate_key_event(ev_up, app_cursor=True) == b"\x1bOA"

    ev_ctrl_c = QKeyEvent(
        QKeyEvent.Type.KeyPress, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier
    )
    assert canvas._translate_key_event(ev_ctrl_c, app_cursor=False) == b"\x03"

    canvas.refresh_theme("light")
    canvas.detach_session()
    canvas.close()


def test_runs_page_displays_history_and_completion_banner(gui, qapp) -> None:
    log_path = save_run_log(
        "hist_1", "Uploaded 4 files cleanly", profile_name=gui.app_config.profile_name
    )
    rec = RunRecord(
        run_id="hist_1",
        profile_name=gui.app_config.profile_name,
        tab_key="upload-folder",
        dry_run=True,
        status=RunStatus.SUCCEEDED,
        display_command="immich-go upload from-folder --dry-run /photos",
        started_at="2026-01-01T12:00:00+00:00",
        finished_at="2026-01-01T12:00:05+00:00",
        duration_seconds=5.0,
        exit_code=0,
        log_path=str(log_path),
    )
    upsert_run_record(rec)
    gui.runs_page.refresh_history(select_run_id="hist_1")
    gui.runs_page.show_record(rec)
    qapp.processEvents()

    assert not gui.runs_page.completion_banner.isHidden()
    assert "Dry run — No changes were made." in gui.runs_page.lbl_banner_sub.text()

    gui.runs_page.btn_find_toggle.setChecked(True)
    gui.runs_page.find_input.setText("Uploaded")
    qapp.processEvents()
    assert gui.runs_page.lbl_find_count.text() == "1 / 1"


def test_close_event_prompts_on_active_manual_run(gui, monkeypatch) -> None:
    cancelled_calls: list[bool] = []
    monkeypatch.setattr(gui, "has_active_manual_run", lambda: True)
    monkeypatch.setattr(
        gui, "_cancel_active_manual_run", lambda: cancelled_calls.append(True)
    )
    monkeypatch.setattr(gui, "has_unsaved_changes", lambda: False)
    monkeypatch.setattr(gui, "has_unsaved_server_details", lambda: False)
    monkeypatch.setattr(gui.tray_manager, "tray_available", True)

    # 1. User clicks "Don't Quit" -> event ignored, not cancelled
    def fake_exec_stay(box):
        for btn in box.buttons():
            if "Don't Quit" in btn.text():
                box._clicked = btn
        return 0

    monkeypatch.setattr(QMessageBox, "exec", fake_exec_stay)
    monkeypatch.setattr(
        QMessageBox, "clickedButton", lambda box: getattr(box, "_clicked", None)
    )
    ev1 = QCloseEvent()
    gui.closeEvent(ev1)
    assert not ev1.isAccepted()
    assert not cancelled_calls

    # 2. User clicks "Keep in Tray" -> hides window, keeps run alive
    def fake_exec_tray(box):
        for btn in box.buttons():
            if "Keep in Tray" in btn.text():
                box._clicked = btn
        return 0

    monkeypatch.setattr(QMessageBox, "exec", fake_exec_tray)
    ev2 = QCloseEvent()
    gui.closeEvent(ev2)
    assert not ev2.isAccepted()
    assert not gui.isVisible()
    assert not cancelled_calls

    # 3. User clicks "Cancel Run & Quit" -> cancels run and accepts close
    def fake_exec_cancel(box):
        for btn in box.buttons():
            if "Cancel Run" in btn.text():
                box._clicked = btn
        return 0

    monkeypatch.setattr(QMessageBox, "exec", fake_exec_cancel)
    ev3 = QCloseEvent()
    gui.closeEvent(ev3)
    assert ev3.isAccepted()
    assert cancelled_calls == [True]


def test_close_event_declined_restart_clears_pending(gui, monkeypatch) -> None:
    monkeypatch.setattr(gui, "has_active_manual_run", lambda: True)
    monkeypatch.setattr(gui, "_cancel_active_manual_run", lambda: True)
    monkeypatch.setattr(gui, "has_unsaved_changes", lambda: False)
    monkeypatch.setattr(gui, "has_unsaved_server_details", lambda: False)
    monkeypatch.setattr(gui.tray_manager, "tray_available", True)
    monkeypatch.setattr(gui, "_pending_restart_command", ["/tmp/new.AppImage"])

    def fake_exec_stay(box):
        for btn in box.buttons():
            if "Don't Quit" in btn.text():
                box._clicked = btn
        return 0

    monkeypatch.setattr(QMessageBox, "exec", fake_exec_stay)
    monkeypatch.setattr(
        QMessageBox, "clickedButton", lambda box: getattr(box, "_clicked", None)
    )
    ev1 = QCloseEvent()
    gui.closeEvent(ev1)
    assert not ev1.isAccepted()
    assert gui._pending_restart_command is None

    monkeypatch.setattr(gui, "_pending_restart_command", ["/tmp/new.AppImage"])

    def fake_exec_tray(box):
        for btn in box.buttons():
            if "Keep in Tray" in btn.text():
                box._clicked = btn
        return 0

    monkeypatch.setattr(QMessageBox, "exec", fake_exec_tray)
    ev2 = QCloseEvent()
    gui.closeEvent(ev2)
    assert not ev2.isAccepted()
    assert gui._pending_restart_command is None


def test_close_event_deferred_cancel_preserves_pending_restart(
    gui, monkeypatch
) -> None:
    monkeypatch.setattr(gui, "has_active_manual_run", lambda: True)
    monkeypatch.setattr(gui, "_cancel_active_manual_run", lambda: False)
    monkeypatch.setattr(gui, "has_unsaved_changes", lambda: False)
    monkeypatch.setattr(gui, "has_unsaved_server_details", lambda: False)
    monkeypatch.setattr(gui.tray_manager, "tray_available", True)
    monkeypatch.setattr(gui, "_pending_restart_command", ["/tmp/new.AppImage"])
    monkeypatch.setattr(gui, "_pending_close_after_cancel", False)
    monkeypatch.setattr(gui, "_quit_on_deferred_close", False)

    # "Cancel Run & Quit", then "Wait & Close When Saved" on the pending box.
    def fake_exec(box):
        for btn in box.buttons():
            if "Cancel Run" in btn.text() or "Wait" in btn.text():
                box._clicked = btn
        return 0

    monkeypatch.setattr(QMessageBox, "exec", fake_exec)
    monkeypatch.setattr(
        QMessageBox, "clickedButton", lambda box: getattr(box, "_clicked", None)
    )
    event = QCloseEvent()
    gui.closeEvent(event)
    assert not event.isAccepted()
    assert gui._pending_close_after_cancel is True
    assert gui._pending_restart_command == ["/tmp/new.AppImage"]

    # Simulate the earlier decline: no pending restart remains, so the
    # deferred finish must not launch anything.
    monkeypatch.setattr(gui, "_pending_restart_command", None)
    monkeypatch.setattr(gui, "_pending_close_after_cancel", True)
    monkeypatch.setattr(gui, "close", lambda: True)
    sentinel = []
    monkeypatch.setattr(
        gui, "_launch_pending_restart", lambda: sentinel.append("launched")
    )
    monkeypatch.setattr(gui, "_set_runs_nav_live", lambda *_: None)
    monkeypatch.setattr(gui, "update_status", lambda: None)
    rec = RunRecord(
        run_id="deferred_1",
        profile_name=gui.app_config.profile_name,
        tab_key="upload-folder",
        dry_run=True,
        status=RunStatus.SUCCEEDED,
        display_command="immich-go upload from-folder --dry-run /photos",
        started_at="2026-01-01T12:00:00+00:00",
        finished_at="2026-01-01T12:00:05+00:00",
        duration_seconds=5.0,
        exit_code=0,
        log_path="",
    )
    gui._on_manual_run_finished(rec)
    assert sentinel == []
    assert gui._pending_close_after_cancel is False


def test_execution_launches_in_runs_page_and_resets_on_finish(
    gui, tmp_path, qapp, monkeypatch
) -> None:
    fake_bin = tmp_path / "immich-go"
    fake_bin.write_text("#!/bin/sh\necho RUN_OK\n", encoding="utf-8")
    fake_bin.chmod(0o755)

    class _FakeSession:
        def set_theme_colors(self, *_a):
            pass

        def resize(self, *_a):
            pass

        def revision(self):
            return 1

        def snapshot(self):
            return alacritty_pty.PtySession.new_virtual(80, 20, 100).snapshot()

        def poll_exit(self):
            return 0

        def is_running(self):
            return False

        def process_id(self):
            return None

        def export_plain_text(self, _inc=True):
            return "RUN_OK"

        def viewport_plain_text(self):
            return "RUN_OK"

        def search_text(self, _query):
            return []

    monkeypatch.setattr(
        "core.run_engine._default_session_factory", lambda **_kw: _FakeSession()
    )

    plan = CommandPlan(
        argv=["--dry-run", "stack"],
        env={"IMMICH_GO_API_KEY": "secret"},
        display_argv=[str(fake_bin), "--dry-run", "stack"],
        tab_key="stack",
        dry_run=True,
        binary_path=str(fake_bin),
    )
    gui.run_command(plan)
    assert gui.stacked_widget.currentIndex() == 5
    gui.runs_page._on_poll_controller()
    qapp.processEvents()
    assert gui.has_active_manual_run() is False
    assert gui.lbl_running_warning.isHidden() is True
    assert gui.btn_runs.text() == "Runs"


def test_runs_page_has_opaque_styled_background(gui, qapp) -> None:
    assert gui.runs_page.testAttribute(Qt.WidgetAttribute.WA_StyledBackground)
    orig_mode = gui.theme_mode
    prev_tab = gui.stacked_widget.currentIndex()
    try:
        gui.switch_tab(5, "runs", gui.btn_runs)
        for mode in ("Dark", "Light"):
            gui.apply_theme(mode)
            qapp.processEvents()
            img = gui.grab().toImage()
            transparent = sum(
                1
                for y in range(0, img.height(), 4)
                for x in range(0, img.width(), 4)
                if img.pixelColor(x, y).alpha() < 255
            )
            assert transparent == 0
    finally:
        gui.apply_theme(orig_mode)
        gui.stacked_widget.setCurrentIndex(prev_tab)


def test_close_event_defers_cancel_until_save_prompt_accepted(gui, monkeypatch) -> None:
    cancelled_calls: list[bool] = []
    monkeypatch.setattr(gui, "has_active_manual_run", lambda: True)
    monkeypatch.setattr(
        gui, "_cancel_active_manual_run", lambda: cancelled_calls.append(True)
    )
    monkeypatch.setattr(
        gui,
        "_prompt_save_pending_configuration",
        lambda _ctx: QMessageBox.StandardButton.Cancel,
    )

    def fake_exec_cancel(box):
        for btn in box.buttons():
            if "Cancel Run" in btn.text():
                box._clicked = btn
        return 0

    monkeypatch.setattr(QMessageBox, "exec", fake_exec_cancel)
    monkeypatch.setattr(
        QMessageBox, "clickedButton", lambda box: getattr(box, "_clicked", None)
    )
    ev = QCloseEvent()
    gui.closeEvent(ev)
    assert not ev.isAccepted()
    assert cancelled_calls == []


def test_run_again_reuses_plan_only_for_matching_run_id(gui, monkeypatch) -> None:
    replayed: list[CommandPlan] = []
    confirmed: list[bool] = []
    monkeypatch.setattr(gui, "has_active_manual_run", lambda: False)
    monkeypatch.setattr(gui, "run_command", lambda plan: replayed.append(plan))
    monkeypatch.setattr(gui, "show_confirm_dialog", lambda dry: confirmed.append(dry))
    monkeypatch.setattr(gui, "_navigate_to_tab_key", lambda _k: True)

    plan_a = CommandPlan(
        argv=["--dry-run", "stack"],
        env={},
        display_argv=["immich-go", "--dry-run", "stack"],
        tab_key="stack",
        dry_run=True,
        binary_path="./immich-go",
    )
    rec_a = RunRecord(
        run_id="run_a",
        profile_name="default",
        tab_key="stack",
        dry_run=True,
        status=RunStatus.SUCCEEDED,
        display_command="immich-go --dry-run stack",
        started_at="2026-01-01T00:00:00+00:00",
    )
    rec_b = RunRecord(
        run_id="run_b",
        profile_name="default",
        tab_key="stack",
        dry_run=True,
        status=RunStatus.SUCCEEDED,
        display_command="immich-go --dry-run stack",
        started_at="2026-01-01T00:01:00+00:00",
    )

    gui.runs_page._last_plan = plan_a
    gui.runs_page._last_plan_key = ("run_a", "default")

    gui._on_run_again_requested(rec_b)
    assert replayed == []
    assert confirmed == [True]

    gui._on_run_again_requested(rec_a)
    assert replayed == [plan_a]


def test_cancel_active_run_retries_persistence_without_wedging(
    gui, qapp, monkeypatch
) -> None:
    import time

    from core.run_engine import RunController

    session = alacritty_pty.PtySession.new_virtual(cols=80, rows=10, scrollback=100)
    session.feed_bytes(b"Running...\r\n")

    class _CancellableSession:
        def __init__(self) -> None:
            self.running = True

        def __getattr__(self, name: str):
            return getattr(session, name)

        def process_id(self):
            return None

        def terminate(self, _grace_ms: int = 1500) -> None:
            self.running = False

        def is_running(self) -> bool:
            return self.running

        def poll_exit(self) -> int | None:
            return None if self.running else -15

    record = RunRecord(
        run_id="cancel_retry_1",
        profile_name=gui.app_config.profile_name,
        tab_key="stack",
        dry_run=True,
        status=RunStatus.RUNNING,
        display_command="immich-go --dry-run stack",
        started_at="2026-01-01T00:00:00+00:00",
    )
    plan = CommandPlan(
        argv=["--dry-run", "stack"],
        env={},
        display_argv=["immich-go", "--dry-run", "stack"],
        tab_key="stack",
        dry_run=True,
        binary_path="./immich-go",
    )
    ctrl = RunController(
        record=record,
        session=_CancellableSession(),
        secret_values=[],
        monotonic_start=time.monotonic(),
    )

    fail_next = {"flag": True}
    orig_save = save_run_log

    def flaky_save(run_id: str, content: str, profile_name: str | None = None):
        if fail_next["flag"]:
            fail_next["flag"] = False
            raise OSError("disk temporarily busy")
        return orig_save(run_id, content, profile_name=profile_name)

    monkeypatch.setattr("core.run_engine.save_run_log", flaky_save)

    emitted: list[RunRecord] = []
    gui.runs_page.runFinished.connect(emitted.append)
    try:
        gui.runs_page.attach_controller(ctrl, plan)
        assert gui.runs_page._poll_timer.isActive()

        gui.runs_page.cancel_active_run()
        assert gui.runs_page._poll_timer.isActive()
        assert not gui.runs_page.btn_cancel_run.isEnabled()
        assert not gui.runs_page.btn_quit_tui.isEnabled()
        assert gui.runs_page.has_active_run()
        assert emitted == []

        gui.runs_page._on_poll_controller()
        qapp.processEvents()
        assert not gui.runs_page._poll_timer.isActive()
        assert not gui.runs_page.has_active_run()
        assert len(emitted) == 1
        assert emitted[0].status == RunStatus.CANCELLED
        assert emitted[0].run_id == "cancel_retry_1"

        # Repeated poll ticks must not duplicate runFinished emissions
        gui.runs_page._on_poll_controller()
        assert len(emitted) == 1
    finally:
        gui.runs_page.runFinished.disconnect(emitted.append)
        gui.runs_page._poll_timer.stop()
        gui.runs_page._controller = None


def test_profile_switch_reconciles_runs_and_guards_active_run(
    gui, qapp, monkeypatch
) -> None:
    import os

    from core.profile_manager import active_profile_name, create_profile
    from core.run_history import load_run_history

    create_profile("work")
    dead = RunRecord(
        run_id="work_dead",
        profile_name="work",
        tab_key="stack",
        dry_run=True,
        status=RunStatus.RUNNING,
        display_command="immich-go stack",
        started_at="2026-01-01T00:00:00+00:00",
        owner_pid=9999999,
    )
    live = RunRecord(
        run_id="work_live",
        profile_name="work",
        tab_key="stack",
        dry_run=True,
        status=RunStatus.RUNNING,
        display_command="immich-go stack",
        started_at="2026-01-01T00:01:00+00:00",
        owner_pid=os.getpid(),
    )
    upsert_run_record(dead)
    upsert_run_record(live)

    notices: list[str] = []
    monkeypatch.setattr(
        QMessageBox,
        "information",
        lambda _parent, _title, text: notices.append(text),
    )

    # 1. Switching while active run exists is blocked
    monkeypatch.setattr(gui, "has_active_manual_run", lambda: True)
    gui.switch_profile("work")
    assert len(notices) == 1
    assert active_profile_name() == "default"

    # 2. Once run finishes, switching works and reconciles stale records in target profile
    monkeypatch.setattr(gui, "has_active_manual_run", lambda: False)
    monkeypatch.setattr(gui, "has_unsaved_changes", lambda: False)
    monkeypatch.setattr(gui, "has_unsaved_server_details", lambda: False)
    gui.switch_profile("work")
    qapp.processEvents()

    assert active_profile_name() == "work"
    reloaded = {r.run_id: r for r in load_run_history("work")}
    assert reloaded["work_dead"].status == RunStatus.INTERRUPTED
    assert reloaded["work_live"].status == RunStatus.RUNNING
    assert gui.runs_page.history_list.count() == 2


def test_find_refresh_preserves_active_match_and_syncs_on_detach(gui, qapp) -> None:
    session = alacritty_pty.PtySession.new_virtual(cols=80, rows=12, scrollback=100)
    session.feed_bytes(b"target one\r\ntarget two\r\n")
    page = gui.runs_page
    page.terminal_canvas.attach_session(session, interactive=False)
    page._toggle_find_bar(True)
    page.find_input.setText("target")
    qapp.processEvents()
    assert page.lbl_find_count.text() == "1 / 2"

    page._on_find_next()
    assert page.lbl_find_count.text() == "2 / 2"

    # Appending unrelated output preserves active match 2 / 2
    session.feed_bytes(b"more unrelated output\r\n")
    page.terminal_canvas.contentInvalidated.emit()
    qapp.processEvents()
    assert page.lbl_find_count.text() == "2 / 2"

    # Detaching clears both canvas and page Find cache
    page.terminal_canvas.detach_session()
    qapp.processEvents()
    assert page._search_matches == []
    assert page.lbl_find_count.text() == "0 / 0"
    page._toggle_find_bar(False)


def test_on_profile_changed_resets_state_even_when_reconcile_fails(
    gui, monkeypatch
) -> None:
    plan = CommandPlan(
        argv=["--dry-run", "stack"],
        env={},
        display_argv=["immich-go", "--dry-run", "stack"],
        tab_key="stack",
        dry_run=True,
        binary_path="./immich-go",
    )
    page = gui.runs_page
    page._last_plan = plan
    page._last_plan_key = ("old_run", "default")
    page._displayed_record = RunRecord(
        run_id="old_run",
        profile_name="default",
        tab_key="stack",
        dry_run=True,
        status=RunStatus.SUCCEEDED,
        display_command="immich-go stack",
        started_at="2026-01-01T00:00:00+00:00",
    )

    def _boom(_profile: str) -> int:
        raise OSError("disk error")

    monkeypatch.setattr("gui.tabs.runs_tab.reconcile_interrupted_runs", _boom)
    page.on_profile_changed("other")
    assert page._last_plan is None
    assert page._last_plan_key is None
    assert page._displayed_record is None
    assert page.lbl_run_title.text() == "No run selected"


def test_startup_tolerates_reconcile_oserror(
    qapp, _session_config_root, tmp_path, monkeypatch
) -> None:
    from unittest.mock import patch

    from PySide6.QtWidgets import QMessageBox

    from gui import ImmichGoGUI

    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(tmp_path / "config.toml"))
    monkeypatch.setattr(
        "gui.main_window.reconcile_interrupted_runs",
        lambda _p: (_ for _ in ()).throw(OSError("readonly")),
    )
    with (
        patch.object(ImmichGoGUI, "check_binary_version"),
        patch.object(ImmichGoGUI, "_probe_keyring", return_value=True),
        patch.object(ImmichGoGUI, "load_configuration"),
        patch("PySide6.QtWidgets.QMessageBox.warning"),
        patch(
            "PySide6.QtWidgets.QMessageBox.question",
            return_value=QMessageBox.StandardButton.Discard,
        ),
    ):
        win = ImmichGoGUI()
        try:
            assert win.runs_page is not None
        finally:
            win._force_close = True
            win.close()


def test_retained_terminal_becomes_read_only_after_non_cancelled_completion(
    gui, qapp, monkeypatch
) -> None:
    session = alacritty_pty.PtySession.new_virtual(cols=80, rows=12, scrollback=100)
    session.feed_bytes(b"TUI final output\r\n")
    write_calls: list[bytes] = []

    class _RetainedSession:
        def __getattr__(self, name: str):
            return getattr(session, name)

        def write_bytes(self, data: bytes) -> None:
            write_calls.append(data)

        def poll_exit(self) -> int:
            return 0

        def process_id(self) -> None:
            return None

        def terminate(self, _grace_ms: int = 1500) -> None:
            return None

    record = RunRecord(
        run_id="readonly_after_done",
        profile_name="default",
        tab_key="stack",
        dry_run=True,
        status=RunStatus.RUNNING,
        display_command="immich-go stack",
        started_at="2026-01-01T00:00:00+00:00",
    )
    plan = CommandPlan(
        argv=["--dry-run", "stack"],
        env={},
        display_argv=["immich-go", "--dry-run", "stack"],
        tab_key="stack",
        dry_run=True,
        binary_path="./immich-go",
    )
    ctrl = RunController(
        record=record,
        session=_RetainedSession(),
        secret_values=[],
        monotonic_start=0.0,
    )
    page = gui.runs_page
    monkeypatch.setattr(page, "refresh_history", lambda **kwargs: None)
    page.attach_controller(ctrl, plan)
    try:
        assert page.terminal_canvas._interactive is True
        page._on_poll_controller()
        assert ctrl.finished is True
        # Retained grid preserved AND switched read-only with interactive timers stopped
        assert "TUI final output" in session.viewport_plain_text()
        assert page.terminal_canvas._interactive is False
        assert not page.terminal_canvas._poll_timer.isActive()
        assert not page.terminal_canvas._blink_timer.isActive()
        assert page.terminal_canvas.paste_clipboard() is False
        key_ev = QKeyEvent(
            QKeyEvent.Type.KeyPress,
            Qt.Key.Key_A,
            Qt.KeyboardModifier.NoModifier,
            "a",
        )
        page.terminal_canvas.keyPressEvent(key_ev)
        assert write_calls == []
    finally:
        page._controller = None
        page._poll_timer.stop()
        page.terminal_canvas.detach_session()


def test_close_event_and_tray_quit_wait_for_pending_cancel_persistence(
    gui, qapp, monkeypatch
) -> None:
    from PySide6.QtWidgets import QApplication

    fail_flag = {"fail": True}

    def _make_ctrl(run_id: str) -> RunController:
        session = alacritty_pty.PtySession.new_virtual(cols=80, rows=12, scrollback=100)
        session.feed_bytes(b"active line\r\n")

        class _LiveThenDone:
            def __getattr__(self, name: str):
                return getattr(session, name)

            def poll_exit(self) -> int:
                return 130

            def process_id(self) -> None:
                return None

            def terminate(self, _grace_ms: int = 1500) -> None:
                return None

        rec = RunRecord(
            run_id=run_id,
            profile_name="default",
            tab_key="stack",
            dry_run=True,
            status=RunStatus.RUNNING,
            display_command="immich-go stack",
            started_at="2026-01-01T00:00:00+00:00",
        )
        return RunController(
            record=rec,
            session=_LiveThenDone(),
            secret_values=[],
            monotonic_start=0.0,
        )

    def _flaky_save(run_id: str, content: str, profile_name: str | None = None):
        if fail_flag["fail"]:
            raise OSError("transient disk error")
        return Path("/tmp") / f"{run_id}.log"

    monkeypatch.setattr("core.run_engine.save_run_log", _flaky_save)
    monkeypatch.setattr("core.run_engine.upsert_run_record", lambda _rec: None)
    monkeypatch.setattr(
        gui,
        "_prompt_save_pending_configuration",
        lambda _ctx: QMessageBox.StandardButton.Discard,
    )
    monkeypatch.setattr(gui, "_shutdown_monitor_safely", lambda: None)

    page = gui.runs_page
    monkeypatch.setattr(page, "refresh_history", lambda **kwargs: None)
    plan = CommandPlan(
        argv=["--dry-run", "stack"],
        env={},
        display_argv=["immich-go", "--dry-run", "stack"],
        tab_key="stack",
        dry_run=True,
        binary_path="./immich-go",
    )

    orig_force = getattr(gui, "_force_close", False)
    orig_closing = getattr(gui, "_is_closing", False)
    orig_visible = gui.isVisible()
    orig_dont_show = gui.testAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    quit_calls: list[bool] = []
    monkeypatch.setattr(
        QApplication, "quit", staticmethod(lambda: quit_calls.append(True))
    )
    monkeypatch.setattr(
        QMessageBox, "clickedButton", lambda box: getattr(box, "_clicked", None)
    )

    try:
        gui.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)

        # 1. Normal close -> Wait & Close When Saved defers until retry succeeds
        fail_flag["fail"] = True
        gui._force_close = False
        gui._is_closing = False
        gui.show()
        page.attach_controller(_make_ctrl("wait_close"), plan)

        def _fake_exec_wait(box):
            for btn in box.buttons():
                if "Cancel Run" in btn.text() or "Wait" in btn.text():
                    box._clicked = btn
                    break
            return 0

        monkeypatch.setattr(QMessageBox, "exec", _fake_exec_wait)
        ev = QCloseEvent()
        gui.closeEvent(ev)
        assert not ev.isAccepted()
        assert gui._pending_close_after_cancel is True
        assert not gui._is_closing

        fail_flag["fail"] = False
        page._on_poll_controller()
        assert gui._pending_close_after_cancel is False
        assert gui._is_closing is True

        # 2. Normal close -> Force Quit Without Saving accepts immediately
        fail_flag["fail"] = True
        gui._force_close = False
        gui._is_closing = False
        page.attach_controller(_make_ctrl("force_quit"), plan)

        def _fake_exec_force(box):
            for btn in box.buttons():
                if "Cancel Run" in btn.text() or "Force Quit" in btn.text():
                    box._clicked = btn
                    break
            return 0

        monkeypatch.setattr(QMessageBox, "exec", _fake_exec_force)
        ev2 = QCloseEvent()
        gui.closeEvent(ev2)
        assert ev2.isAccepted()
        assert gui._is_closing is True

        # 3. Tray Quit does not call QApplication.quit while persistence is pending
        # Re-open and hide to reset Qt's post-close state (e.g. Cocoa) before calling
        # close() again, mirroring a window hidden in the system tray.
        fail_flag["fail"] = True
        gui._force_close = False
        gui._is_closing = False
        gui.show()
        gui.hide()
        quit_calls.clear()
        page.attach_controller(_make_ctrl("tray_quit"), plan)
        gui.tray_manager._quit_app()
        assert quit_calls == []
        assert gui._pending_close_after_cancel is True

        fail_flag["fail"] = False
        page._on_poll_controller()
        assert quit_calls == [True]
        assert gui._is_closing is True
    finally:
        page._controller = None
        page._poll_timer.stop()
        page.terminal_canvas.detach_session()
        gui._pending_close_after_cancel = False
        gui._quit_on_deferred_close = False
        gui._force_close = orig_force
        gui._is_closing = orig_closing
        if orig_visible:
            gui.show()
        else:
            gui.hide()
        gui.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, orig_dont_show)


def test_tray_manager_notify_handles_available_unavailable_and_shutdown(
    gui, monkeypatch
) -> None:
    from PySide6.QtWidgets import QSystemTrayIcon

    tray = gui.tray_manager
    orig_available = tray.tray_available
    orig_shutdown = tray._is_shutdown
    shown: list[tuple[str, str, object, int]] = []
    monkeypatch.setattr(
        tray._tray,
        "showMessage",
        lambda title, msg, icon, ms: shown.append((title, msg, icon, ms)),
    )
    try:
        tray._is_shutdown = False
        tray.tray_available = True
        assert tray.notify("T1", "Info") is True
        assert tray.notify("T2", "Warn", warning=True, duration_ms=1500) is True
        assert len(shown) == 2
        assert shown[0][2] == QSystemTrayIcon.MessageIcon.Information
        assert shown[1][2] == QSystemTrayIcon.MessageIcon.Warning
        assert shown[1][3] == 1500

        tray.tray_available = False
        assert tray.notify("T3", "Skipped") is False

        tray.tray_available = True
        tray._is_shutdown = True
        assert tray.notify("T4", "Shutdown") is False
        assert len(shown) == 2
    finally:
        tray.tray_available = orig_available
        tray._is_shutdown = orig_shutdown


def test_reusable_plan_for_and_named_section_navigation(gui) -> None:
    page = gui.runs_page
    prev_tab = gui.stacked_widget.currentIndex()
    plan = CommandPlan(
        argv=["--dry-run", "stack"],
        env={},
        display_argv=["immich-go", "--dry-run", "stack"],
        tab_key="stack",
        dry_run=True,
        binary_path="./immich-go",
    )
    matching = RunRecord(
        run_id="r_match",
        profile_name="default",
        tab_key="stack",
        dry_run=True,
        status=RunStatus.SUCCEEDED,
        display_command="immich-go stack",
        started_at="2026-01-01T00:00:00+00:00",
    )
    page._last_plan = plan
    page._last_plan_key = ("r_match", "default")
    try:
        assert page.reusable_plan_for(matching) is plan
        wrong_id = RunRecord(
            run_id="r_other",
            profile_name="default",
            tab_key="stack",
            dry_run=True,
            status=RunStatus.SUCCEEDED,
            display_command="immich-go stack",
            started_at="2026-01-01T00:00:00+00:00",
        )
        assert page.reusable_plan_for(wrong_id) is None

        assert gui.switch_to_section("runs") is True
        assert gui.stacked_widget.currentIndex() == 5
        assert gui.switch_to_section("stack") is True
        assert gui.stacked_widget.currentIndex() == 3
        assert gui.switch_to_section("nonexistent") is False
    finally:
        page._last_plan = None
        page._last_plan_key = None
        gui.stacked_widget.setCurrentIndex(prev_tab)


def test_terminal_canvas_protocol_and_ansi16_match_rust() -> None:
    from PySide6.QtGui import QColor

    from gui.widgets.terminal_canvas import _ANSI_16_HEX, _pty_protocol

    proto = _pty_protocol()
    assert proto.color_kind_indexed == alacritty_pty.COLOR_KIND_INDEXED
    assert proto.color_kind_rgb == alacritty_pty.COLOR_KIND_RGB
    assert proto.named_foreground == alacritty_pty.NAMED_FOREGROUND
    assert proto.named_background == alacritty_pty.NAMED_BACKGROUND
    assert proto.named_cursor == alacritty_pty.NAMED_CURSOR
    assert proto.named_dim_base == alacritty_pty.NAMED_DIM_BASE
    assert proto.named_bright_foreground == alacritty_pty.NAMED_BRIGHT_FOREGROUND
    assert proto.named_dim_foreground == alacritty_pty.NAMED_DIM_FOREGROUND
    assert proto.style_bold == alacritty_pty.STYLE_BOLD
    assert proto.style_dim == alacritty_pty.STYLE_DIM
    assert proto.style_italic == alacritty_pty.STYLE_ITALIC
    assert proto.style_underline == alacritty_pty.STYLE_UNDERLINE
    assert proto.style_double_underline == alacritty_pty.STYLE_DOUBLE_UNDERLINE
    assert proto.style_undercurl == alacritty_pty.STYLE_UNDERCURL
    assert proto.style_strikeout == alacritty_pty.STYLE_STRIKEOUT
    assert proto.style_inverse == alacritty_pty.STYLE_INVERSE
    assert proto.style_hidden == alacritty_pty.STYLE_HIDDEN

    rust_rgb = list(alacritty_pty.ANSI_16_RGB)
    py_rgb = [
        (QColor(h).red(), QColor(h).green(), QColor(h).blue()) for h in _ANSI_16_HEX
    ]
    assert py_rgb == rust_rgb


def test_close_event_vetoes_clear_deferred_close(gui, monkeypatch) -> None:
    monkeypatch.setattr(gui, "has_active_manual_run", lambda: True)
    monkeypatch.setattr(gui.tray_manager, "tray_available", True)
    monkeypatch.setattr(
        QMessageBox, "clickedButton", lambda box: getattr(box, "_clicked", None)
    )

    def _choose(label: str):
        def _exec(box):
            for btn in box.buttons():
                if label in btn.text():
                    box._clicked = btn
                    break
            return 0

        return _exec

    try:
        # 1. Don't Quit clears deferred close
        gui._pending_close_after_cancel = True
        gui._quit_on_deferred_close = True
        monkeypatch.setattr(QMessageBox, "exec", _choose("Don't Quit"))
        ev1 = QCloseEvent()
        gui.closeEvent(ev1)
        assert not ev1.isAccepted()
        assert gui._pending_close_after_cancel is False
        assert gui._quit_on_deferred_close is False

        # 2. Keep in Tray clears deferred close
        gui._pending_close_after_cancel = True
        gui._quit_on_deferred_close = True
        monkeypatch.setattr(QMessageBox, "exec", _choose("Keep in Tray"))
        ev2 = QCloseEvent()
        gui.closeEvent(ev2)
        assert not ev2.isAccepted()
        assert gui._pending_close_after_cancel is False
        assert gui._quit_on_deferred_close is False

        # 3. Configuration save veto (Cancel) clears deferred close
        gui._pending_close_after_cancel = True
        gui._quit_on_deferred_close = True
        monkeypatch.setattr(QMessageBox, "exec", _choose("Cancel Run"))
        monkeypatch.setattr(
            gui,
            "_prompt_save_pending_configuration",
            lambda _ctx: QMessageBox.StandardButton.Cancel,
        )
        ev3 = QCloseEvent()
        gui.closeEvent(ev3)
        assert not ev3.isAccepted()
        assert gui._pending_close_after_cancel is False
        assert gui._quit_on_deferred_close is False
    finally:
        gui._pending_close_after_cancel = False
        gui._quit_on_deferred_close = False


def test_tray_quit_clears_pending_restart_when_deferred(gui, monkeypatch) -> None:
    """A later tray Quit supersedes an earlier pending restart.

    When the forced close defers (run finalization pending), the pending
    restart command must not survive: completion must quit, not relaunch.
    """
    gui.show()
    monkeypatch.setattr(gui, "_pending_restart_command", ["/tmp/new.AppImage"])
    monkeypatch.setattr(gui, "_pending_close_after_cancel", False)
    monkeypatch.setattr(gui, "_quit_on_deferred_close", False)
    monkeypatch.setattr(gui, "_cancel_active_manual_run", lambda: False)
    monkeypatch.setattr(gui, "_force_close", False, raising=False)

    gui.tray_manager._quit_app()
    assert gui._pending_close_after_cancel is True
    assert gui._pending_restart_command is None
    assert gui._quit_on_deferred_close is True


def test_deferred_close_revalidates_configuration(gui, monkeypatch) -> None:
    """Edits made while finalization is pending must not be silently dropped."""
    monkeypatch.setattr(gui, "_pending_close_after_cancel", True)
    monkeypatch.setattr(gui, "_quit_on_deferred_close", True)
    monkeypatch.setattr(gui, "_force_close", True, raising=False)
    monkeypatch.setattr(gui, "_pending_restart_command", ["/tmp/new.AppImage"])
    monkeypatch.setattr(gui, "has_unsaved_changes", lambda: True)
    monkeypatch.setattr(gui, "has_unsaved_server_details", lambda: False)
    monkeypatch.setattr(
        gui,
        "_prompt_save_pending_configuration",
        lambda _ctx: QMessageBox.StandardButton.Save,
    )
    saved = []
    monkeypatch.setattr(
        gui,
        "_save_pending_configuration",
        lambda show_popup=False: (saved.append(True), False)[1],
    )
    close_calls = []
    monkeypatch.setattr(gui, "close", lambda: close_calls.append(True) or True)
    launched = []
    monkeypatch.setattr(gui, "_launch_pending_restart", lambda: launched.append(True))
    rec = RunRecord(
        run_id="deferred_save_1",
        profile_name=gui.app_config.profile_name,
        tab_key="upload-folder",
        dry_run=True,
        status=RunStatus.SUCCEEDED,
        display_command="immich-go upload from-folder --dry-run /photos",
        started_at="2026-01-01T12:00:00+00:00",
        finished_at="2026-01-01T12:00:05+00:00",
        duration_seconds=5.0,
        exit_code=0,
        log_path="",
    )
    gui._on_manual_run_finished(rec)
    assert saved == [True]
    assert launched == []
    assert close_calls == []
    assert gui._pending_close_after_cancel is False
    assert gui._pending_restart_command is None
    assert gui._quit_on_deferred_close is False
    assert gui._force_close is False
    # The aborted close must not fire when a later unrelated run finishes.
    gui._on_manual_run_finished(rec)
    assert close_calls == []
    assert launched == []
    # A subsequent close must follow the normal save prompt instead of force-closing.
    prompts = []
    monkeypatch.setattr(gui, "has_active_manual_run", lambda: False)
    monkeypatch.setattr(
        gui,
        "_prompt_save_pending_configuration",
        lambda _ctx: (prompts.append(_ctx), QMessageBox.StandardButton.Cancel)[1],
    )
    from PySide6.QtGui import QCloseEvent

    ev = QCloseEvent()
    gui.closeEvent(ev)
    assert not ev.isAccepted()
    assert prompts == ["closing"]


def test_deferred_close_respects_discard_choice(gui, monkeypatch) -> None:
    """Explicit Discard during closeEvent must not be overridden on finalization."""
    snapshot = (gui._collect_persisted_state(), gui._collect_server_snapshot())
    monkeypatch.setattr(gui, "_pending_close_after_cancel", True)
    monkeypatch.setattr(gui, "_discard_config_on_deferred_close", True)
    monkeypatch.setattr(gui, "_discarded_config_snapshot", snapshot)
    monkeypatch.setattr(gui, "_quit_on_deferred_close", True)
    monkeypatch.setattr(gui, "_pending_restart_command", ["/tmp/new.AppImage"])
    monkeypatch.setattr(gui, "has_unsaved_changes", lambda: True)
    monkeypatch.setattr(gui, "has_unsaved_server_details", lambda: False)
    saved = []
    monkeypatch.setattr(
        gui,
        "_save_pending_configuration",
        lambda show_popup=False: (saved.append(True), True)[1],
    )
    close_calls = []
    monkeypatch.setattr(gui, "close", lambda: close_calls.append(True) or True)
    launched = []
    monkeypatch.setattr(gui, "_launch_pending_restart", lambda: launched.append(True))
    rec = RunRecord(
        run_id="deferred_discard_1",
        profile_name=gui.app_config.profile_name,
        tab_key="upload-folder",
        dry_run=True,
        status=RunStatus.SUCCEEDED,
        display_command="immich-go upload from-folder --dry-run /photos",
        started_at="2026-01-01T12:00:00+00:00",
        finished_at="2026-01-01T12:00:05+00:00",
        duration_seconds=5.0,
        exit_code=0,
        log_path="",
    )
    gui._on_manual_run_finished(rec)
    assert saved == []
    assert close_calls == [True]
    assert launched == [True]
    assert gui._pending_close_after_cancel is False
    assert gui._discard_config_on_deferred_close is False
    assert gui._discarded_config_snapshot is None
    assert gui._quit_on_deferred_close is False


def test_deferred_close_reprompts_when_config_changes_after_discard(
    gui, monkeypatch
) -> None:
    """Edits made after Discard + Wait must trigger a fresh save decision."""
    initial_snapshot = (
        gui._collect_persisted_state(),
        gui._collect_server_snapshot(),
    )
    monkeypatch.setattr(gui, "_pending_close_after_cancel", True)
    monkeypatch.setattr(gui, "_discard_config_on_deferred_close", True)
    monkeypatch.setattr(gui, "_discarded_config_snapshot", initial_snapshot)
    monkeypatch.setattr(gui, "_quit_on_deferred_close", True)
    monkeypatch.setattr(gui, "_force_close", True)
    monkeypatch.setattr(gui, "_pending_restart_command", ["/tmp/new.AppImage"])
    monkeypatch.setattr(gui, "has_unsaved_changes", lambda: True)
    monkeypatch.setattr(gui, "has_unsaved_server_details", lambda: False)
    orig_server = gui.inputs["config"]["server"].text()
    gui.inputs["config"]["server"].setText("http://changed-during-wait:2283")
    prompts = []
    monkeypatch.setattr(
        gui,
        "_prompt_save_pending_configuration",
        lambda _ctx: (prompts.append(_ctx), QMessageBox.StandardButton.Cancel)[1],
    )
    close_calls = []
    monkeypatch.setattr(gui, "close", lambda: close_calls.append(True) or True)
    launched = []
    monkeypatch.setattr(gui, "_launch_pending_restart", lambda: launched.append(True))
    rec = RunRecord(
        run_id="deferred_discard_changed_1",
        profile_name=gui.app_config.profile_name,
        tab_key="upload-folder",
        dry_run=True,
        status=RunStatus.SUCCEEDED,
        display_command="immich-go upload from-folder --dry-run /photos",
        started_at="2026-01-01T12:00:00+00:00",
        finished_at="2026-01-01T12:00:05+00:00",
        duration_seconds=5.0,
        exit_code=0,
        log_path="",
    )
    try:
        gui._on_manual_run_finished(rec)
        assert prompts == ["closing"]
        assert close_calls == []
        assert launched == []
        assert gui._pending_close_after_cancel is False
        assert gui._discard_config_on_deferred_close is False
        assert gui._discarded_config_snapshot is None
        assert gui._pending_restart_command is None
        assert gui._quit_on_deferred_close is False
        assert gui._force_close is False
    finally:
        gui.inputs["config"]["server"].setText(orig_server)


def test_close_event_sets_discard_flag_for_deferred_close(gui, monkeypatch) -> None:
    """Discard + Wait in closeEvent marks the deferred close to skip auto-save."""
    from PySide6.QtGui import QCloseEvent

    orig_force = getattr(gui, "_force_close", False)
    try:
        gui._force_close = False
        gui._pending_close_after_cancel = False
        gui._discard_config_on_deferred_close = False
        gui._discarded_config_snapshot = None
        monkeypatch.setattr(gui, "has_active_manual_run", lambda: True)
        monkeypatch.setattr(gui, "_cancel_active_manual_run", lambda: False)
        monkeypatch.setattr(
            gui,
            "_prompt_save_pending_configuration",
            lambda _ctx: QMessageBox.StandardButton.Discard,
        )
        monkeypatch.setattr(
            QMessageBox, "clickedButton", lambda box: getattr(box, "_clicked", None)
        )

        def _fake_exec(box):
            for btn in box.buttons():
                if "Wait" in btn.text() or "Cancel Run" in btn.text():
                    box._clicked = btn
                    break
            return 0

        monkeypatch.setattr(QMessageBox, "exec", _fake_exec)
        ev = QCloseEvent()
        gui.closeEvent(ev)
        assert not ev.isAccepted()
        assert gui._pending_close_after_cancel is True
        assert gui._discard_config_on_deferred_close is True
        assert gui._discarded_config_snapshot == (
            gui._collect_persisted_state(),
            gui._collect_server_snapshot(),
        )
    finally:
        gui._force_close = orig_force
        gui._pending_close_after_cancel = False
        gui._discard_config_on_deferred_close = False
        gui._discarded_config_snapshot = None


def test_close_wait_dialog_accepts_when_run_finished_during_exec(
    gui, monkeypatch
) -> None:
    from types import SimpleNamespace

    from PySide6.QtGui import QCloseEvent
    from PySide6.QtWidgets import QMessageBox

    from core.models import CommandPlan, RunRecord, RunStatus
    from core.run_engine import RunController

    page = gui.runs_page
    fail_flag = {"fail": True}

    class _DoneSession:
        def process_id(self) -> None:
            return None

        def revision(self) -> int:
            return 1

        def snapshot(self) -> object:
            return SimpleNamespace(alt_screen=False, cols=80, rows=24, cells=[])

        def viewport_plain_text(self) -> str:
            return "done\n"

        def poll_exit(self) -> int:
            return 0

        def export_plain_text(self, _include_history: bool = True) -> str:
            return "done\n"

        def terminate(self, _grace_ms: int = 1500) -> None:
            return None

        def resize(self, _cols: int, _rows: int) -> None:
            return None

        def set_theme_colors(self, _fg, _bg, _cursor) -> None:
            return None

    def _save(run_id: str, _content: str, profile_name: str | None = None):
        if fail_flag["fail"]:
            raise OSError("transient disk error")
        return Path("/tmp") / f"{run_id}.log"

    monkeypatch.setattr("core.run_engine.save_run_log", _save)
    monkeypatch.setattr("core.run_engine.upsert_run_record", lambda _rec: None)
    monkeypatch.setattr(page, "refresh_history", lambda **kwargs: None)
    monkeypatch.setattr(gui, "_shutdown_monitor_safely", lambda: None)
    monkeypatch.setattr(
        gui,
        "_prompt_save_pending_configuration",
        lambda _ctx: QMessageBox.StandardButton.Discard,
    )
    monkeypatch.setattr(
        QMessageBox, "clickedButton", lambda box: getattr(box, "_clicked", None)
    )

    plan = CommandPlan(
        tab_key="stack",
        binary_path="./immich-go",
        argv=["--dry-run", "stack"],
        display_argv=["immich-go", "--dry-run", "stack"],
        env={},
        dry_run=True,
    )
    ctrl = RunController(
        record=RunRecord(
            run_id="wait_race",
            profile_name="default",
            tab_key="stack",
            dry_run=True,
            status=RunStatus.RUNNING,
            display_command="immich-go stack",
            started_at="2026-01-01T00:00:00+00:00",
        ),
        session=_DoneSession(),
        secret_values=[],
        monotonic_start=0.0,
    )

    orig_force = getattr(gui, "_force_close", False)
    orig_closing = getattr(gui, "_is_closing", False)
    try:
        gui._force_close = False
        gui._is_closing = False
        gui._pending_close_after_cancel = False
        page.attach_controller(ctrl, plan)

        def _fake_exec(box):
            # Check button labels rather than windowTitle() since macOS QMessageBox
            # clears window titles under the native Cocoa style.
            if any("Wait" in btn.text() for btn in box.buttons()):
                # Simulate retry poll succeeding while modal Wait dialog is open.
                fail_flag["fail"] = False
                page._on_poll_controller()
                for btn in box.buttons():
                    if "Wait" in btn.text():
                        box._clicked = btn
                        break
            else:
                for btn in box.buttons():
                    if "Cancel Run" in btn.text():
                        box._clicked = btn
                        break
            return 0

        monkeypatch.setattr(QMessageBox, "exec", _fake_exec)
        ev = QCloseEvent()
        gui.closeEvent(ev)
        assert ev.isAccepted()
        assert gui._pending_close_after_cancel is False
        assert gui._is_closing is True
    finally:
        page._controller = None
        page._poll_timer.stop()
        page.terminal_canvas.detach_session()
        gui._pending_close_after_cancel = False
        gui._quit_on_deferred_close = False
        gui._force_close = orig_force
        gui._is_closing = orig_closing


def test_force_close_cancels_active_appimage_update(gui, monkeypatch) -> None:
    """Tray Quit / forced close must signal an active AppImage update to cancel."""
    import threading

    from PySide6.QtGui import QCloseEvent

    cancel_event = threading.Event()
    orig_force = getattr(gui, "_force_close", False)
    orig_closing = getattr(gui, "_is_closing", False)
    monkeypatch.setattr(gui, "_appimage_update_cancel", cancel_event, raising=False)
    monkeypatch.setattr(gui, "_cancel_active_manual_run", lambda: True)
    monkeypatch.setattr(gui, "_shutdown_monitor_safely", lambda: None)
    try:
        gui._force_close = True
        ev = QCloseEvent()
        gui.closeEvent(ev)
        assert ev.isAccepted()
        assert cancel_event.is_set()
    finally:
        gui._force_close = orig_force
        gui._is_closing = orig_closing


def test_runs_page_blocks_opening_log_outside_profile_runs_dir(
    gui, tmp_path, monkeypatch
) -> None:
    from PySide6.QtGui import QDesktopServices

    outside = tmp_path / "outside.log"
    outside.write_text("not in runs dir", encoding="utf-8")
    rec = RunRecord(
        run_id="escape_1",
        profile_name=gui.app_config.profile_name,
        tab_key="upload-folder",
        dry_run=True,
        status=RunStatus.SUCCEEDED,
        display_command="immich-go upload",
        started_at="2026-01-01T12:00:00+00:00",
        finished_at="2026-01-01T12:00:01+00:00",
        log_path=str(outside),
    )
    opened: list[object] = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(url))

    gui.runs_page.show_record(rec)
    assert gui.runs_page.btn_open_log.isEnabled() is False
    gui.runs_page._on_open_log()
    assert opened == []
