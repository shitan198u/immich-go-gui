"""Regression tests for PR C GUI, monitor, and integration bug fixes."""

from __future__ import annotations

import threading
import time
from unittest.mock import MagicMock, patch

from PySide6.QtCore import QObject, QThread, QThreadPool
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QDialog,
    QLabel,
    QMessageBox,
    QPushButton,
)

from core.config_manager import default_secrets_path
from core.models import RunRecord, RunStatus
from core.monitor_config import MonitorConfig, MonitorConfigStore
from core.monitor_state import MonitorState, MonitorStateStore
from core.network import ConnectionTestResult
from core.network_awareness import NetworkStatus
from core.profile_manager import create_profile
from gui.mixins.monitor_mixin import MonitorMixin
from gui.tabs.monitor_tab import FolderListWidget

# ── 1. Folder removal order ───────────────────────────────────────────────────


def test_folder_list_removes_all_selected_before_emitting(qapp):
    widget = FolderListWidget()
    widget._list.setSelectionMode(QAbstractItemView.SelectionMode.MultiSelection)
    widget.set_folders(["/a", "/b", "/c"])
    widget._list.item(0).setSelected(True)
    widget._list.item(2).setSelected(True)

    emitted: list[tuple[str, list[str]]] = []
    widget.folder_removed.connect(
        lambda path: emitted.append((path, widget.get_folders()))
    )

    widget._remove_selected()

    assert [p for p, _ in emitted] == ["/a", "/c"]
    # Every synchronous slot invocation must already see all removed items gone.
    for _path, snapshot in emitted:
        assert snapshot == ["/b"]
    assert widget.get_folders() == ["/b"]


# ── 2. Monitor tab settings persistence ───────────────────────────────────────


def test_monitor_settings_signals_trigger_debounced_save(gui, monkeypatch):
    _ = gui.schedule_group  # materialize monitor tab
    gui._monitor_save_debounce = None

    saved: list[bool] = []
    monkeypatch.setattr(gui, "_save_monitor_state", lambda **_k: saved.append(True))

    def _trigger_and_flush(action):
        saved.clear()
        action()
        timer = gui._monitor_save_debounce
        assert timer is not None and timer.isActive()
        timer.stop()
        gui._flush_monitor_save()
        assert saved == [True]

    def _next_spin(spin):
        return spin.value() + 1 if spin.value() < spin.maximum() else spin.value() - 1

    _trigger_and_flush(
        lambda: gui.concurrency_spin.setValue(_next_spin(gui.concurrency_spin))
    )
    _trigger_and_flush(
        lambda: gui.days_back_spin.setValue(_next_spin(gui.days_back_spin))
    )
    _trigger_and_flush(
        lambda: gui.debounce_spin.setValue(_next_spin(gui.debounce_spin))
    )
    _trigger_and_flush(
        lambda: gui.network_policy_combo.setCurrentIndex(
            (gui.network_policy_combo.currentIndex() + 1)
            % gui.network_policy_combo.count()
        )
    )
    _trigger_and_flush(
        lambda: gui.ssid_input.setText(
            "OfficeWiFi" if gui.ssid_input.text() == "HomeWiFi" else "HomeWiFi"
        )
    )
    _trigger_and_flush(
        lambda: gui.start_minimized_check.setChecked(
            not gui.start_minimized_check.isChecked()
        )
    )
    next_hour = (gui.schedule_group.get_values()["weekly_hour"] + 1) % 24
    _trigger_and_flush(
        lambda: gui.schedule_group.set_values({"weekly_hour": next_hour})
    )

    # Applying config to widgets must keep signals blocked and NOT schedule a save.
    gui._monitor_save_debounce.stop()
    gui._apply_monitor_config_to_widgets(
        MonitorConfig(
            concurrency=_next_spin(gui.concurrency_spin),
            days_back=_next_spin(gui.days_back_spin),
        )
    )
    assert not gui._monitor_save_debounce.isActive()


def test_launch_on_startup_toggle_updates_and_persists(gui, monkeypatch):
    _ = gui.launch_on_startup_check
    saved: list[bool] = []
    applied: list[bool] = []
    monkeypatch.setattr(
        gui, "_set_launch_on_startup", lambda en: (applied.append(en), True)[1]
    )
    monkeypatch.setattr(gui, "_save_monitor_state", lambda **_k: saved.append(True))

    gui.launch_on_startup_check.setChecked(True)
    assert gui.monitor_config.launch_on_startup is True
    assert applied == [True]
    assert saved == [True]


def test_file_watcher_and_folder_handlers_use_save_monitor_state(gui, monkeypatch):
    _ = gui.folder_list
    saved_state: list[bool] = []
    saved_cfg: list[bool] = []
    monkeypatch.setattr(
        gui, "_save_monitor_state", lambda **_k: saved_state.append(True)
    )
    monkeypatch.setattr(gui, "_save_monitor_config", lambda: saved_cfg.append(True))

    gui._on_file_watcher_toggled(False)
    gui._on_monitor_folder_changed()

    assert saved_state == [True, True]
    assert saved_cfg == []


def test_shutdown_monitor_flushes_pending_debounced_save(gui, monkeypatch):
    _ = gui.concurrency_spin
    calls: list[dict] = []
    monkeypatch.setattr(gui, "_save_monitor_state", lambda **kw: calls.append(kw))
    gui._schedule_monitor_save()
    assert gui._monitor_save_debounce.isActive()
    gui.shutdown_monitor()
    assert not gui._monitor_save_debounce.isActive()
    assert calls == [{"reactivate": False}]


# ── 3. Profile switching vs active Monitor upload thread ──────────────────────


def test_block_if_active_run_checks_monitor_runner_state(gui, monkeypatch):
    notices: list[tuple[str, str]] = []
    monkeypatch.setattr(gui, "has_active_manual_run", lambda: False)
    monkeypatch.setattr(
        QMessageBox,
        "information",
        lambda _p, title, text: notices.append((title, text)),
    )

    fake_rs = MagicMock()
    fake_rs.get_running.return_value = True
    gui._monitor_runner_state = fake_rs

    assert gui._block_if_active_run("switching profiles") is True
    assert len(notices) == 1
    assert "Monitor" in notices[0][0]

    fake_rs.get_running.return_value = False
    assert gui._block_if_active_run("switching profiles") is False


# ── 4. Binary download dialog Escape handling & async release lookup ──────────


def test_binary_download_dialog_escape_cancels_and_waits_for_worker(gui, monkeypatch):
    from PySide6.QtCore import QTimer

    cancel_seen = threading.Event()
    release_worker = threading.Event()
    observed_dialogs: list[QDialog] = []

    class _FakeWorker(QThread):
        from PySide6.QtCore import Signal

        progress = Signal(int)
        finished = Signal(bool, str)

        def __init__(self, _mgr, _ver, cancel_fn):
            super().__init__()
            self._cancel_fn = cancel_fn

        def run(self):
            # Poll until cancelled, then wait briefly to prove dialog stays open.
            for _ in range(100):
                if self._cancel_fn():
                    cancel_seen.set()
                    break
                time.sleep(0.01)
            release_worker.wait(timeout=2.0)
            self.finished.emit(False, "Cancelled")

    monkeypatch.setattr("gui.mixins.binary_ui.InstallWorker", _FakeWorker)
    info_mock = MagicMock()
    monkeypatch.setattr("gui.mixins.binary_ui.QMessageBox.information", info_mock)

    orig_exec = QDialog.exec

    def _driven_exec(dlg: QDialog):
        observed_dialogs.append(dlg)

        def _press_escape():
            dlg.reject()
            # While worker is still running, dialog must stay in Cancelling… state.
            labels = [lbl.text() for lbl in dlg.findChildren(QLabel)]
            buttons = dlg.findChildren(QPushButton)
            assert any("Cancelling" in text for text in labels)
            assert buttons and not buttons[0].isEnabled()
            assert cancel_seen.wait(timeout=1.0)
            release_worker.set()

        QTimer.singleShot(30, _press_escape)
        return orig_exec(dlg)

    monkeypatch.setattr(QDialog, "exec", _driven_exec)

    ok = gui.update_binary(version="0.32.0", force_download=True)
    assert ok is False
    assert observed_dialogs
    assert cancel_seen.is_set()
    info_mock.assert_called_once()


def test_update_binary_fetches_latest_release_off_gui_thread(gui, monkeypatch):
    main_tid = threading.get_ident()
    fetch_tids: list[int] = []

    def _fake_latest():
        fetch_tids.append(threading.get_ident())

    monkeypatch.setattr(gui, "get_latest_release_info", _fake_latest)
    monkeypatch.setattr("gui.mixins.binary_ui.QMessageBox.critical", MagicMock())

    assert gui.update_binary(version=None) is False
    assert fetch_tids and fetch_tids[0] != main_tid


# ── 5. Lazy Monitor @property guards ──────────────────────────────────────────


def test_monitor_handlers_and_tray_do_not_eagerly_build_monitor_tab(
    tmp_path, qtbot, monkeypatch
):
    from core.folder_runner import RunnerState
    from gui import ImmichGoGUI

    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(tmp_path / "config.toml"))
    monkeypatch.setenv("IMMICH_GO_GUI_HEADLESS", "1")
    monkeypatch.setattr(ImmichGoGUI, "check_binary_version", lambda self: None)
    monkeypatch.setattr(
        ImmichGoGUI,
        "load_configuration",
        lambda self, **k: self._load_monitor_state(),
    )
    monkeypatch.setattr(ImmichGoGUI, "_probe_keyring", lambda self: True)

    win = ImmichGoGUI()
    qtbot.addWidget(win)
    try:
        assert win._is_monitor_tab_built() is False
        win._monitor_runner_state = RunnerState()
        monkeypatch.setattr(win, "_save_monitor_state", lambda **_k: None)

        win._on_monitor_log("", "hello", "info")
        win._on_progress_update("photos", 1, 2, "a.jpg", 1, 0, 0)
        win._on_monitor_state_changed("idle")
        win._on_monitor_state_changed("complete")
        win._on_paused_reason("paused")
        win._pause_uploads("test")
        win._resume_uploads()
        win._sync_folders_from_ui()
        win.tray_manager._on_menu_style_triggered("monochrome-dark")
        win._on_tray_icon_style_changed()

        assert win._is_monitor_tab_built() is False
    finally:
        win._force_close = True
        win.close()


# ── 6. In-flight worker signals & shutdown guards ─────────────────────────────


def test_worker_signal_bridges_parented_and_guarded_on_close(gui, monkeypatch):
    gui._ensure_update_check_worker()
    gui._ensure_appimage_update_worker()
    gui._ensure_binary_check_signals()
    gui._ensure_conn_signals()

    for attr in (
        "_update_check_signals",
        "_appimage_update_signals",
        "_binary_check_signals",
        "_conn_signals",
        "_monitor_signals",
    ):
        sig_obj = getattr(gui, attr)
        assert isinstance(sig_obj, QObject)
        assert sig_obj.parent() is gui

    # Guard slots when _is_closing is True.
    gui._is_closing = True
    warn_mock = MagicMock()
    monkeypatch.setattr("gui.mixins.app_update.QMessageBox.warning", warn_mock)
    monkeypatch.setattr("gui.mixins.binary_ui.QMessageBox.warning", warn_mock)
    monkeypatch.setattr(gui, "update_status", MagicMock())

    gui._handle_update_check_result(None)
    gui._handle_appimage_update_result(MagicMock(ok=False, message="err"))
    gui._on_binary_updates_fetched("0.32.0", None, "")
    gui._on_auto_conn_finished(1, ConnectionTestResult(ok=True, message="ok"))
    gui._on_network_status_checked(NetworkStatus.BLOCKED_OFFLINE)
    gui._on_network_tick()

    warn_mock.assert_not_called()
    gui.update_status.assert_not_called()


def test_shutdown_monitor_sets_flag_and_disconnects_signals(
    tmp_path, qtbot, monkeypatch
):
    from gui import ImmichGoGUI

    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(tmp_path / "config.toml"))
    monkeypatch.setenv("IMMICH_GO_GUI_HEADLESS", "1")
    monkeypatch.setattr(ImmichGoGUI, "check_binary_version", lambda self: None)
    monkeypatch.setattr(
        ImmichGoGUI,
        "load_configuration",
        lambda self, **k: self._load_monitor_state(),
    )
    monkeypatch.setattr(ImmichGoGUI, "_probe_keyring", lambda self: True)

    win = ImmichGoGUI()
    qtbot.addWidget(win)
    try:
        received: list[str] = []
        win._monitor_signals.log_entry.connect(lambda _f, msg, _l: received.append(msg))
        win.shutdown_monitor()
        assert win._monitor_shutdown is True
        win._monitor_signals.log_entry.emit("", "after-shutdown", "info")
        QApplication.processEvents()
        assert received == []
    finally:
        win._force_close = True
        win.close()


# ── 7. Watchdog timer thread safety ───────────────────────────────────────────


def test_watcher_batch_ready_does_not_init_backends_and_snapshots_folders(
    tmp_path, monkeypatch
):
    folder = tmp_path / "photos"
    folder.mkdir()
    photo = folder / "img.jpg"
    photo.write_bytes(b"data")

    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(tmp_path / "config.toml"))
    saved: list[tuple[MonitorState, str]] = []
    monkeypatch.setattr(
        MonitorStateStore,
        "save",
        staticmethod(lambda st, prof="default": saved.append((st, prof))),
    )

    class _FakeSig:
        def __init__(self):
            self.calls = []

        def emit(self, *args):
            self.calls.append(args)

    class _FakeSignals:
        def __init__(self):
            self.log_entry = _FakeSig()
            self.run_requested = _FakeSig()

    class _Host(MonitorMixin):
        def __init__(self):
            self.monitor_config = MonitorConfig(folders=[str(folder)])
            self.monitor_state = MonitorState()
            self._monitor_signals = _FakeSignals()
            self._state_lock = threading.Lock()
            self._auto_pause_reason = None
            self._monitor_shutdown = False
            self._is_closing = False

        def _ensure_monitor_backends(self):
            raise AssertionError("Must not call _ensure_monitor_backends from timer")

    host = _Host()
    host._on_watcher_batch_ready([str(photo)])

    assert len(saved) == 1
    assert host._monitor_signals.run_requested.calls == [(False, "watcher")]


# ── 8. Stale profile-specific UI / tray state ─────────────────────────────────


def test_profile_load_refreshes_secrets_hint_tray_style_and_secrets_check(
    gui, tmp_path, monkeypatch
):
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(tmp_path / "config.toml"))
    create_profile("work")

    # Put a secret only in "work"'s secrets.toml (not "default").
    work_sec = default_secrets_path("work")
    work_sec.parent.mkdir(parents=True, exist_ok=True)
    work_sec.write_text('api_key = "work-secret"\n', encoding="utf-8")

    tray_syncs: list[str] = []
    monkeypatch.setattr(
        gui,
        "_sync_tray_icon_style",
        lambda: tray_syncs.append(gui.monitor_config.tray_icon_style),
    )

    MonitorConfigStore.save(MonitorConfig(tray_icon_style="monochrome-light"), "work")
    gui._mark_configuration_clean()
    gui._mark_server_details_clean()
    gui.switch_profile("work")

    assert str(default_secrets_path("work")) in gui.lbl_secrets_path_hint.text()
    assert gui._secrets_file_has_key() is True
    assert "monochrome-light" in tray_syncs


# ── 9. confirm_dialog advanced_state & off-thread preflight + connection loop ─


def test_confirm_dialog_passes_advanced_state_off_gui_thread(gui, monkeypatch):
    main_tid = threading.get_ident()
    seen: list[dict] = []

    def _fake_preflight(
        tab_key, config_state, tab_state, timeout=3.0, advanced_state=None
    ):
        seen.append(
            {
                "tid": threading.get_ident(),
                "tab_key": tab_key,
                "advanced_state": advanced_state,
            }
        )
        return ConnectionTestResult(ok=False, message="unreachable")

    monkeypatch.setattr(
        "gui.mixins.confirm_dialog.check_preflight_server_connection",
        _fake_preflight,
    )
    monkeypatch.setattr(gui, "check_binary_ready", lambda: (True, "ready"))
    monkeypatch.setattr(
        "gui.mixins.confirm_dialog.QMessageBox.warning",
        lambda *_a, **_k: QMessageBox.StandardButton.No,
    )

    gui.toggle_advanced(True)
    gui.stacked_widget.setCurrentIndex(1)
    gui.upload_tabs.setCurrentIndex(4)  # upload-immich
    gui.inputs["config"]["server"].setText("https://dest.example")
    gui.inputs["config"]["api_key"].setText("dest-key")
    gui.inputs["upload-immich"]["from-server"].setText("https://src.example")
    gui.inputs["upload-immich"]["from-api-key"].setText("src-key")
    gui.adv_rows["upload-immich"]["from-skip-ssl"].set_state(
        {"enabled": True, "value": True}
    )

    gui.show_confirm_dialog(is_dry_run=True)

    assert len(seen) == 1
    assert seen[0]["tid"] != main_tid
    assert seen[0]["tab_key"] == "upload-immich"
    assert isinstance(seen[0]["advanced_state"], dict)
    assert seen[0]["advanced_state"]["from-skip-ssl"]["enabled"] is True
    assert seen[0]["advanced_state"]["from-skip-ssl"]["value"] is True


def test_close_event_unwinds_active_connection_event_loop(gui, monkeypatch):
    gate = threading.Event()
    monkeypatch.setattr(gui, "has_unsaved_changes", lambda: False)
    monkeypatch.setattr(gui, "has_unsaved_server_details", lambda: False)
    monkeypatch.setattr(gui, "has_active_manual_run", lambda: False)

    def _blocking_conn(*_a, **_k):
        gate.wait(timeout=2.0)
        return ConnectionTestResult(ok=True, message="ok")

    monkeypatch.setattr("gui.mixins.connection.test_immich_connection", _blocking_conn)
    gui.inputs["config"]["server"].setText("http://localhost:2283")
    gui.inputs["config"]["api_key"].setText("secret")

    from PySide6.QtCore import QTimer

    close_ev = QCloseEvent()
    QTimer.singleShot(20, lambda: gui.closeEvent(close_ev))
    gui.on_test_connection_clicked()
    gate.set()
    QThreadPool.globalInstance().waitForDone(2000)

    assert close_ev.isAccepted()
    assert gui._is_closing is True
    assert not getattr(gui, "_active_event_loops", [])


# ── 10. RunsPage clear history OSError handling ───────────────────────────────


def test_runs_page_clear_history_handles_oserror(gui, monkeypatch):
    rec = RunRecord(
        run_id="r_err",
        profile_name=gui.app_config.profile_name,
        tab_key="stack",
        dry_run=True,
        status=RunStatus.SUCCEEDED,
        display_command="immich-go stack",
        started_at="2026-01-01T00:00:00+00:00",
    )
    gui.runs_page._displayed_record = rec
    warn_mock = MagicMock()
    monkeypatch.setattr(QMessageBox, "warning", warn_mock)
    monkeypatch.setattr(
        "gui.tabs.runs_tab.clear_run_history",
        lambda _p: (_ for _ in ()).throw(OSError("corrupt history.toml")),
    )

    gui.runs_page._on_clear_history()

    warn_mock.assert_called_once()
    assert "corrupt history.toml" in warn_mock.call_args.args[2]
    assert gui.runs_page._displayed_record is rec


# ── 11. Low GUI fixes ─────────────────────────────────────────────────────────


def test_save_configuration_preserves_dirty_server_details(gui, tmp_path, monkeypatch):
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(tmp_path / "config.toml"))
    gui._mark_configuration_clean()
    gui._mark_server_details_clean()

    gui.inputs["config"]["api_key"].setText("unsaved-new-api-key")
    gui.inputs["config"]["skip-ssl"].setChecked(
        not gui.inputs["config"]["skip-ssl"].isChecked()
    )
    assert gui.has_unsaved_server_details() is True
    assert gui.has_unsaved_changes() is True

    gui.save_configuration(show_popup=False)

    assert gui.has_unsaved_changes() is False
    # API key was NOT persisted by save_configuration(), so track A stays dirty.
    assert gui.has_unsaved_server_details() is True


def test_configure_qt_app_falls_back_to_png_icon(qapp, tmp_path, monkeypatch):
    import app as app_module

    fake_png = tmp_path / "immich-go-gui.png"
    # Minimal 1x1 PNG bytes
    fake_png.write_bytes(
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x06\x00\x00\x00\x1f\x15c4\x00\x00\x00\rIDATx\x9cc`\x00\x00\x00"
        b"\x02\x00\x01H\xaf\xa4q\x00\x00\x00\x00IEND\xaeB`\x82"
    )
    from PySide6.QtGui import QIcon

    seen_paths: list[str] = []
    monkeypatch.setattr(app_module, "__file__", str(tmp_path / "app.py"))
    with (
        patch(
            "PySide6.QtGui.QIcon",
            side_effect=lambda p: (seen_paths.append(p), QIcon())[1],
        ),
        patch.object(qapp, "setWindowIcon"),
    ):
        app_module._configure_qt_app(qapp)
    assert seen_paths == [str(fake_png)]


def test_binary_debounce_timer_is_parented(gui):
    assert gui.binary_debounce.parent() is gui


# ── 12. CodeRabbit review follow-up regression tests ──────────────────────────


def test_monitor_autosave_updates_live_network_monitor_and_rejects_stale_result(
    gui, tmp_path, monkeypatch
):
    from core.monitor_config import NetworkPolicy
    from core.network_awareness import NetworkMonitor

    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(tmp_path / "config.toml"))
    _ = gui.network_policy_combo
    monkeypatch.setattr(gui, "_configure_monitor_activation", lambda **_k: None)

    nm = NetworkMonitor(NetworkPolicy.ALWAYS, [], server_url="http://old:2283")
    gui._network_monitor = nm
    gui._network_check_gen = 0
    gui._network_pause_reason = None
    gui._auto_pause_reason = None
    gui._applied_monitor_config = MonitorConfig(network_policy=NetworkPolicy.ALWAYS)
    monkeypatch.setattr(gui.app_config, "server_url", "http://new:2283")

    # Select ssid_only and set allowed SSIDs, then save monitor state.
    idx = gui.network_policy_combo.findData("ssid_only")
    gui.network_policy_combo.setCurrentIndex(idx)
    gui.ssid_input.setText("HomeWiFi, OfficeWiFi")
    old_gen = gui._network_check_gen
    old_nm_gen = nm.generation
    gui._save_monitor_state()

    assert nm._policy == NetworkPolicy.SSID_ONLY
    assert nm._allowed_ssids == {"HomeWiFi", "OfficeWiFi"}
    assert nm._server_url == "http://new:2283"
    assert nm.generation > old_nm_gen
    assert gui._network_check_gen > old_gen

    # Stale result completed against old generation must be ignored.
    gui._on_network_status_result(old_gen, NetworkStatus.BLOCKED_OFFLINE)
    assert gui._network_pause_reason is None


def test_watcher_batch_ready_drops_stale_state_after_profile_reload(
    tmp_path, monkeypatch
):
    folder = tmp_path / "photos"
    folder.mkdir()
    photo = folder / "img.jpg"
    photo.write_bytes(b"data")

    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(tmp_path / "config.toml"))
    saved: list[tuple[MonitorState, str]] = []
    monkeypatch.setattr(
        MonitorStateStore,
        "save",
        staticmethod(lambda st, prof="default": saved.append((st, prof))),
    )

    class _FakeSig:
        def __init__(self):
            self.calls = []

        def emit(self, *args):
            self.calls.append(args)

    class _FakeSignals:
        def __init__(self):
            self.log_entry = _FakeSig()
            self.run_requested = _FakeSig()

    class _Host(MonitorMixin):
        def __init__(self):
            self.monitor_config = MonitorConfig(folders=[str(folder)])
            self.monitor_state = MonitorState()
            self._monitor_state_gen = 1
            self._monitor_signals = _FakeSignals()
            self._state_lock = threading.Lock()
            self._auto_pause_reason = None
            self._monitor_shutdown = False
            self._is_closing = False
            self.profile = "alpha"

        def _monitor_profile_name(self):
            return self.profile

    host = _Host()
    old_state = host.monitor_state

    # Simulate profile switch away and back while is_within_folder runs.
    def _switch_during_match(_resolved, _path):
        host.monitor_state = MonitorState()
        host._monitor_state_gen += 1
        return True

    monkeypatch.setattr("core.folder_filters.is_within_folder", _switch_during_match)
    host._on_watcher_batch_ready([str(photo)])

    assert saved == []
    assert old_state.folders == {}
    assert host._monitor_signals.run_requested.calls == []


def test_windows_startup_toggle_reports_registry_success_and_failure(gui, monkeypatch):
    import sys
    import types

    _ = gui.launch_on_startup_check
    saved: list[bool] = []
    warns: list[tuple] = []
    monkeypatch.setattr(gui, "_save_monitor_state", lambda **_k: saved.append(True))
    monkeypatch.setattr(
        "gui.main_window.QMessageBox.warning",
        lambda *args: warns.append(args),
    )

    # Mock Windows registry success.
    class _FakeKey:
        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

    fake_winreg = types.SimpleNamespace(
        HKEY_CURRENT_USER=1,
        KEY_SET_VALUE=2,
        REG_SZ=1,
        OpenKey=lambda *_a, **_k: _FakeKey(),
        SetValueEx=MagicMock(),
        DeleteValue=MagicMock(),
    )
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setitem(sys.modules, "winreg", fake_winreg)

    gui.launch_on_startup_check.blockSignals(True)
    gui.launch_on_startup_check.setChecked(False)
    gui.launch_on_startup_check.blockSignals(False)
    gui.monitor_config.launch_on_startup = False

    gui._on_launch_on_startup_toggled(True)
    assert gui.monitor_config.launch_on_startup is True
    assert saved == [True]
    assert warns == []

    # Mock Windows registry failure (OSError): must revert & warn, NOT persist.
    saved.clear()
    fake_winreg.OpenKey = MagicMock(side_effect=OSError("access denied"))
    gui._on_launch_on_startup_toggled(False)
    # Failed disabling -> remains True and warns without saving.
    assert gui.monitor_config.launch_on_startup is True
    assert saved == []
    assert len(warns) == 1
    assert "access denied" in warns[0][2]


def test_lazy_monitor_tab_restores_active_runner_controls(tmp_path, qtbot, monkeypatch):
    from core.folder_runner import RunnerState
    from gui import ImmichGoGUI

    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(tmp_path / "config.toml"))
    monkeypatch.setenv("IMMICH_GO_GUI_HEADLESS", "1")
    monkeypatch.setattr(ImmichGoGUI, "check_binary_version", lambda self: None)
    monkeypatch.setattr(
        ImmichGoGUI,
        "load_configuration",
        lambda self, **k: self._load_monitor_state(),
    )
    monkeypatch.setattr(ImmichGoGUI, "_probe_keyring", lambda self: True)

    win = ImmichGoGUI()
    qtbot.addWidget(win)
    try:
        assert win._is_monitor_tab_built() is False
        rs = RunnerState()
        rs.reset()
        rs.set_total_folders(3)
        rs.set_completed_folders(1)
        rs.set_current_folder("vacation")
        rs.set_paused(True)
        win._monitor_runner_state = rs
        win._auto_pause_reason = "Manually paused"

        # First access lazily builds the tab and must sync controls.
        assert win.btn_monitor_pause.isEnabled() is True
        assert win.btn_monitor_pause.text() == "Resume"
        assert win.btn_monitor_cancel.isEnabled() is True
        assert win.btn_monitor_run.isEnabled() is False
        assert win.btn_monitor_full.isEnabled() is False
    finally:
        win._force_close = True
        win.close()


def test_binary_download_waits_for_worker_even_when_closing(gui, monkeypatch):
    from PySide6.QtCore import Signal

    waited: list[bool] = []

    class _InstantWorker(QThread):
        progress = Signal(int)
        finished = Signal(bool, str)

        def __init__(self, _mgr, _ver, _cancel_fn):
            super().__init__()

        def run(self):
            self.finished.emit(True, "done")

        def wait(self, *args, **kwargs):
            waited.append(True)
            return super().wait(*args, **kwargs)

    monkeypatch.setattr("gui.mixins.binary_ui.InstallWorker", _InstantWorker)
    monkeypatch.setattr("gui.mixins.binary_ui.QMessageBox.information", MagicMock())
    monkeypatch.setattr(gui, "check_binary_version", lambda: None)

    assert gui.update_binary(version="0.32.0", force_download=True) is True
    assert waited == [True]


def test_confirm_dialog_invalidated_when_profile_changes_during_preflight(
    gui, tmp_path, monkeypatch
):
    from PySide6.QtCore import QTimer

    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(tmp_path / "config.toml"))
    create_profile("other")

    gate = threading.Event()
    launched: list[object] = []

    def _slow_preflight(*_a, **_k):
        gate.wait(timeout=1.0)
        return ConnectionTestResult(ok=True, message="ok")

    monkeypatch.setattr(
        "gui.mixins.confirm_dialog.check_preflight_server_connection",
        _slow_preflight,
    )
    monkeypatch.setattr(gui, "check_binary_ready", lambda: (True, "ready"))
    monkeypatch.setattr(gui, "run_command", lambda plan: launched.append(plan))
    dlg_exec = MagicMock(return_value=1)
    monkeypatch.setattr("gui.mixins.confirm_dialog.QDialog.exec", dlg_exec)

    gui.stacked_widget.setCurrentIndex(1)
    gui.upload_tabs.setCurrentIndex(0)
    gui.inputs["config"]["server"].setText("https://dest.example")
    gui.inputs["config"]["api_key"].setText("dest-key")
    gui.inputs["upload-folder"]["path"].setText(str(tmp_path))

    def _switch():
        gui.app_config.profile_name = "other"
        gui._invalidate_pending_confirmation()
        gate.set()

    # Switch the session fixture's active profile temporarily for the test.
    orig_profile = gui.app_config.profile_name
    try:
        QTimer.singleShot(20, _switch)
        gui.show_confirm_dialog(is_dry_run=True)
    finally:
        gui.app_config.profile_name = orig_profile

    assert launched == []
    dlg_exec.assert_not_called()
    assert not getattr(gui, "_preflight_active", False)


def test_execution_refuses_mismatched_initiating_profile(gui, monkeypatch):
    from core.models import CommandPlan

    warn_mock = MagicMock()
    monkeypatch.setattr("gui.mixins.execution.QMessageBox.warning", warn_mock)
    monkeypatch.setattr(gui, "has_active_manual_run", lambda: False)

    plan = CommandPlan(
        argv=["upload", "from-folder"],
        env={},
        tab_key="upload-folder",
        binary_path="./immich-go",
    )
    plan._initiating_profile = "alpha"  # type: ignore[attr-defined]
    monkeypatch.setattr(gui.app_config, "profile_name", "beta")

    gui.run_command(plan)
    warn_mock.assert_called_once()
    assert "Profile Changed" in warn_mock.call_args.args[1]


def test_unrelated_monitor_autosave_preserves_watcher_queue(gui, tmp_path, monkeypatch):
    from core.folder_watcher import FolderWatcher

    folder = tmp_path / "photos"
    folder.mkdir()
    photo = folder / "queued.jpg"
    photo.write_bytes(b"img")

    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(tmp_path / "config.toml"))
    _ = gui.concurrency_spin
    cfg = MonitorConfig(
        monitor_enabled=True,
        file_watcher_enabled=True,
        folders=[str(folder)],
        watcher_debounce_seconds=60,
        concurrency=4,
    )
    MonitorConfigStore.save(cfg, gui.app_config.profile_name)
    gui._apply_monitor_config_to_widgets(cfg)
    gui.monitor_config = MonitorConfig.from_dict(cfg.to_dict())
    gui._applied_monitor_config = MonitorConfig.from_dict(cfg.to_dict())

    watcher = FolderWatcher(cfg, lambda _files: None)
    watcher.start()
    try:
        watcher._handle_event(str(photo))
        monkeypatch.setattr(gui, "_watcher", watcher)
        monkeypatch.setattr(gui, "_monitor_initialized", True)
        monkeypatch.setattr(
            gui,
            "_configure_monitor_activation",
            MagicMock(
                side_effect=AssertionError(
                    "watcher must not restart on concurrency change"
                )
            ),
        )

        gui.concurrency_spin.setValue(8)
        gui._save_monitor_state()

        assert watcher.running is True
        assert watcher.flush_pending() == [str(photo)]
    finally:
        watcher.stop()


def test_switch_profile_flushes_pending_monitor_edits_to_outgoing_profile(
    gui, tmp_path, monkeypatch
):
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(tmp_path / "config.toml"))
    create_profile("target")

    _ = gui.concurrency_spin
    monkeypatch.setattr(gui.app_config, "profile_name", "default")
    saved_profiles: list[tuple[str, dict]] = []

    def _spy_save(**kwargs):
        saved_profiles.append((gui.app_config.profile_name, kwargs))

    monkeypatch.setattr(gui, "_save_monitor_state", _spy_save)
    monkeypatch.setattr(gui, "_block_if_active_run", lambda _d: False)
    monkeypatch.setattr(gui, "has_unsaved_server_details", lambda: False)
    monkeypatch.setattr(gui, "has_unsaved_changes", lambda: False)
    monkeypatch.setattr(
        "gui.mixins.profiles_ui.set_active_profile_name", lambda _n: None
    )
    monkeypatch.setattr(
        gui,
        "load_configuration",
        lambda: setattr(gui.app_config, "profile_name", "target"),
    )
    monkeypatch.setattr(gui, "update_profiles_menu", lambda: None)
    monkeypatch.setattr(gui, "update_window_title", lambda: None)

    gui._schedule_monitor_save()
    assert gui._monitor_save_debounce.isActive()

    gui.switch_profile("target")

    assert not gui._monitor_save_debounce.isActive()
    assert saved_profiles == [("default", {"reactivate": False})]


# ── 13. Follow-up CodeRabbit review regression tests ──────────────────────────


def test_execution_rechecks_initiating_profile_after_update_binary(
    gui, tmp_path, monkeypatch
):
    from core.models import CommandPlan

    missing_bin = tmp_path / "does-not-exist-immich-go"
    plan = CommandPlan(
        argv=["upload", "from-folder"],
        env={},
        tab_key="upload-folder",
        binary_path=str(missing_bin),
    )
    plan._initiating_profile = "alpha"  # type: ignore[attr-defined]
    monkeypatch.setattr(gui.app_config, "profile_name", "alpha")
    monkeypatch.setattr(gui, "has_active_manual_run", lambda: False)

    # Simulate profile switch happening during update_binary()'s nested event loop.
    def _switch_during_update():
        gui.app_config.profile_name = "beta"
        return True

    warn_mock = MagicMock()
    start_mock = MagicMock()
    monkeypatch.setattr(gui, "update_binary", _switch_during_update)
    monkeypatch.setattr("gui.mixins.execution.QMessageBox.warning", warn_mock)
    monkeypatch.setattr("gui.mixins.execution.RunController.start", start_mock)

    gui.run_command(plan)

    start_mock.assert_not_called()
    warn_mock.assert_called_once()
    assert "Profile Changed" in warn_mock.call_args.args[1]


def test_set_monitor_enabled_false_stops_services_even_if_save_fails(gui, monkeypatch):
    activated: list[bool] = []
    warnings: list[tuple] = []
    monkeypatch.setattr(gui, "_save_monitor_state", lambda **_k: False)
    monkeypatch.setattr(
        gui,
        "_configure_monitor_activation",
        lambda **_k: activated.append(gui.monitor_config.monitor_enabled),
    )
    monkeypatch.setattr(
        "gui.mixins.monitor_mixin.QMessageBox.warning",
        lambda *args: warnings.append(args),
    )
    monkeypatch.setattr(gui.monitor_config, "monitor_enabled", True)

    gui.set_monitor_enabled(False)

    assert gui.monitor_config.monitor_enabled is False
    assert activated == [False]
    assert len(warnings) == 1
    assert "could not be saved" in warnings[0][2]

    # Enabling with a failed save must not trigger an extra activation restart.
    activated.clear()
    gui.set_monitor_enabled(True)
    assert activated == []


def test_watcher_batch_ready_discards_batch_when_owner_differs_from_profile(
    tmp_path, monkeypatch
):
    folder = tmp_path / "photos"
    folder.mkdir()
    photo = folder / "img.jpg"
    photo.write_bytes(b"data")

    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(tmp_path / "config.toml"))
    saved: list[tuple[MonitorState, str]] = []
    monkeypatch.setattr(
        MonitorStateStore,
        "save",
        staticmethod(lambda st, prof="default": saved.append((st, prof))),
    )

    class _FakeSig:
        def __init__(self):
            self.calls = []

        def emit(self, *args):
            self.calls.append(args)

    class _FakeSignals:
        def __init__(self):
            self.log_entry = _FakeSig()
            self.run_requested = _FakeSig()

    class _Host(MonitorMixin):
        def __init__(self):
            self.monitor_config = MonitorConfig(folders=[str(folder)])
            self.monitor_state = MonitorState()
            self._monitor_state_owner = "A"
            self._monitor_state_gen = 1
            self._monitor_signals = _FakeSignals()
            self._state_lock = threading.Lock()
            self._auto_pause_reason = None
            self._monitor_shutdown = False
            self._is_closing = False

        def _monitor_profile_name(self):
            # Simulate load_configuration() updating profile_name to B before
            # monitor_state is swapped away from A's state.
            return "B"

    host = _Host()
    host._on_watcher_batch_ready([str(photo)])

    assert saved == []
    assert host.monitor_state.folders == {}
    assert host._monitor_signals.run_requested.calls == []


def test_switch_profile_aborts_when_monitor_flush_fails(gui, monkeypatch):
    _ = gui.concurrency_spin
    monkeypatch.setattr(gui.app_config, "profile_name", "alpha")
    monkeypatch.setattr(gui, "_block_if_active_run", lambda _d: False)
    monkeypatch.setattr(gui, "has_unsaved_server_details", lambda: False)
    monkeypatch.setattr(gui, "has_unsaved_changes", lambda: False)
    monkeypatch.setattr(gui, "_save_monitor_state", lambda **_k: False)
    set_active_mock = MagicMock()
    load_mock = MagicMock()
    warn_mock = MagicMock()
    monkeypatch.setattr(
        "gui.mixins.profiles_ui.set_active_profile_name", set_active_mock
    )
    monkeypatch.setattr(gui, "load_configuration", load_mock)
    monkeypatch.setattr("gui.mixins.profiles_ui.QMessageBox.warning", warn_mock)
    monkeypatch.setattr(gui, "update_profiles_menu", lambda: None)

    gui._schedule_monitor_save()
    assert gui._monitor_save_debounce.isActive()

    gui.switch_profile("beta")

    set_active_mock.assert_not_called()
    load_mock.assert_not_called()
    warn_mock.assert_called_once()
    assert "Monitor Settings Not Saved" in warn_mock.call_args.args[1]
    assert gui.app_config.profile_name == "alpha"


def test_network_policy_autosave_invalidates_allow_state_and_triggers_check(
    gui, tmp_path, monkeypatch
):
    from core.monitor_config import NetworkPolicy
    from core.network_awareness import NetworkMonitor

    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(tmp_path / "config.toml"))
    _ = gui.network_policy_combo
    monkeypatch.setattr(gui, "_configure_monitor_activation", lambda **_k: None)

    nm = NetworkMonitor(NetworkPolicy.ALWAYS, [], server_url="")
    monkeypatch.setattr(gui, "_network_monitor", nm)
    monkeypatch.setattr(gui, "_network_check_gen", 0)
    monkeypatch.setattr(gui, "_network_pause_reason", None)
    monkeypatch.setattr(gui, "_auto_pause_reason", None)
    monkeypatch.setattr(
        gui,
        "_applied_monitor_config",
        MonitorConfig(monitor_enabled=True, network_policy=NetworkPolicy.ALWAYS),
    )

    ticks: list[bool] = []
    monkeypatch.setattr(gui, "_on_network_tick", lambda: ticks.append(True))

    gui.monitor_enabled_check.blockSignals(True)
    gui.monitor_enabled_check.setChecked(True)
    gui.monitor_enabled_check.blockSignals(False)
    idx = gui.network_policy_combo.findData("ssid_only")
    gui.network_policy_combo.blockSignals(True)
    gui.network_policy_combo.setCurrentIndex(idx)
    gui.network_policy_combo.blockSignals(False)

    assert gui._save_monitor_state() is True
    assert ticks == [True]
    assert gui._network_pause_reason is not None
    assert "re-checking" in gui._network_pause_reason.lower()
    assert gui._auto_pause_reason == gui._network_pause_reason


def test_windows_startup_toggle_rolls_back_registry_when_save_fails(gui, monkeypatch):
    _ = gui.launch_on_startup_check
    calls: list[bool] = []
    warns: list[tuple] = []
    monkeypatch.setattr(
        gui,
        "_set_launch_on_startup",
        lambda enabled: (calls.append(enabled), True)[1],
    )
    monkeypatch.setattr(gui, "_save_monitor_state", lambda **_k: False)
    monkeypatch.setattr(
        "gui.main_window.QMessageBox.warning",
        lambda *args: warns.append(args),
    )

    gui.launch_on_startup_check.blockSignals(True)
    gui.launch_on_startup_check.setChecked(False)
    gui.launch_on_startup_check.blockSignals(False)
    monkeypatch.setattr(gui.monitor_config, "launch_on_startup", False)

    # Enabling registry succeeds, save fails -> rolls back registry & warns.
    gui._on_launch_on_startup_toggled(True)
    assert calls == [True, False]
    assert gui.monitor_config.launch_on_startup is False
    assert gui.launch_on_startup_check.isChecked() is False
    assert len(warns) == 1
    assert "reverted" in warns[0][2].lower()

    # Rollback failure warns clearly about out-of-sync state.
    calls.clear()
    warns.clear()
    results = iter([True, False])
    monkeypatch.setattr(
        gui,
        "_set_launch_on_startup",
        lambda enabled: (calls.append(enabled), next(results))[1],
    )
    gui._on_launch_on_startup_toggled(True)
    assert calls == [True, False]
    assert len(warns) == 1
    assert "Out of Sync" in warns[0][1]


def test_rename_active_profile_syncs_monitor_owner_and_secrets_hint(gui, monkeypatch):
    from core.profile_manager import create_profile, set_active_profile_name

    create_profile("watchprof")
    set_active_profile_name("watchprof")
    gui.load_configuration()
    gui._monitor_state_owner = "watchprof"

    monkeypatch.setattr(
        "gui.mixins.profiles_ui.QInputDialog.getText",
        lambda *_a, **_k: ("watchprof2", True),
    )
    gui.on_rename_profile_clicked()
    assert gui.app_config.profile_name == "watchprof2"
    assert gui._monitor_state_owner == "watchprof2"
    if hasattr(gui, "lbl_secrets_path_hint"):
        assert "watchprof2" in gui.lbl_secrets_path_hint.text()


def test_tray_quit_resets_force_close_when_deferred(gui, monkeypatch):
    from gui.tray import TrayManager

    tm = TrayManager.__new__(TrayManager)
    tm._window = gui
    monkeypatch.setattr(gui, "close", lambda: False)

    tm._quit_app()
    assert gui._force_close is False
    assert gui._quit_on_deferred_close is True


def test_apply_monitor_config_clears_unlisted_advanced_flags(gui):
    from core.monitor_config import MonitorConfig

    _ = gui.monitor_enabled_check
    if hasattr(gui, "_ensure_monitor_tab_built"):
        gui._ensure_monitor_tab_built()
    mon_rows = gui.adv_rows.get("monitor", {})
    assert mon_rows
    first_key, first_row = next(iter(mon_rows.items()))
    first_row.set_state({"enabled": True, "value": first_row.def_.default})

    gui._apply_monitor_config_to_widgets(MonitorConfig())
    assert first_row.state()["enabled"] is False


def test_resume_uploads_tolerates_missing_runner_state(gui, monkeypatch):
    monkeypatch.setattr(gui, "_monitor_runner_state", None, raising=False)
    gui._resume_uploads()


def test_open_monitor_log_folder_handles_oserror(gui, monkeypatch, tmp_path):
    from pathlib import Path

    warns: list[tuple] = []
    monkeypatch.setattr(gui.monitor_config, "log_dir", str(tmp_path / "blocked"))
    monkeypatch.setattr(
        Path,
        "mkdir",
        lambda *_a, **_k: (_ for _ in ()).throw(OSError("read-only")),
    )
    monkeypatch.setattr(
        "gui.mixins.diagnostics.QMessageBox.warning",
        lambda *args: warns.append(args),
    )
    gui.open_monitor_log_folder()
    assert len(warns) == 1
    assert "read-only" in warns[0][2]


def test_deferred_close_prompts_before_saving_edits_made_during_wait(gui, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from core.models import RunRecord, RunStatus

    prompts: list[str] = []
    saved: list[bool] = []
    monkeypatch.setattr(gui, "_pending_close_after_cancel", True, raising=False)
    monkeypatch.setattr(gui, "_discard_config_on_deferred_close", False, raising=False)
    monkeypatch.setattr(gui, "has_unsaved_changes", lambda: True)
    monkeypatch.setattr(gui, "has_unsaved_server_details", lambda: False)
    monkeypatch.setattr(
        gui,
        "_prompt_save_pending_configuration",
        lambda ctx: (prompts.append(ctx), QMessageBox.StandardButton.Cancel)[1],
    )
    monkeypatch.setattr(
        gui,
        "_save_pending_configuration",
        lambda **_k: (saved.append(True), True)[1],
    )

    rec = RunRecord(
        run_id="r1",
        profile_name="default",
        tab_key="upload-folder",
        dry_run=True,
        display_command="immich-go upload from-folder --dry-run /photos",
        status=RunStatus.CANCELLED,
        exit_code=-1,
        started_at="2026-01-01T00:00:00+00:00",
        finished_at="2026-01-01T00:00:01+00:00",
        log_path="",
    )
    gui._on_manual_run_finished(rec)
    assert prompts == ["closing"]
    assert saved == []
    assert gui._pending_close_after_cancel is False


def test_set_monitor_enabled_reverts_when_save_fails(gui, monkeypatch):
    _ = gui.monitor_enabled_check
    gui.monitor_config.monitor_enabled = False
    gui.monitor_enabled_check.blockSignals(True)
    gui.monitor_enabled_check.setChecked(True)
    gui.monitor_enabled_check.blockSignals(False)
    monkeypatch.setattr(gui, "_save_monitor_state", lambda **_k: False)
    monkeypatch.setattr(gui, "_configure_monitor_activation", lambda **_k: None)

    gui.set_monitor_enabled(True)
    assert gui.monitor_config.monitor_enabled is False
    assert gui.monitor_enabled_check.isChecked() is False


def test_disabling_monitor_keeps_active_network_paused_upload_paused(gui, monkeypatch):
    from core.folder_runner import RunnerState

    _ = gui.monitor_enabled_check
    gui._ensure_monitor_backends()
    rs = RunnerState()
    rs.set_running(True)
    rs.set_paused(True)
    rs.pause_event.clear()
    monkeypatch.setattr(gui, "_monitor_runner_state", rs)
    gui.monitor_config.monitor_enabled = False
    gui._network_pause_reason = "Network paused: offline"
    gui._activity_pause_reason = None
    gui._auto_pause_reason = "Network paused: offline"

    gui._configure_monitor_activation()
    assert rs.pause_event.is_set() is False
    assert rs.get_paused() is True


def test_resume_uploads_keeps_idle_progress_card_idle(gui, monkeypatch):
    _ = gui.monitor_enabled_check
    gui._ensure_monitor_backends()
    rs = gui._monitor_runner_state
    rs.set_running(False)
    states: list[str] = []
    monkeypatch.setattr(
        gui.progress_card, "set_running", lambda *_a, **_k: states.append("running")
    )
    monkeypatch.setattr(gui.progress_card, "set_idle", lambda: states.append("idle"))

    gui._resume_uploads()
    assert states == ["idle"]


def test_export_diagnostics_ignores_symlinked_log(gui, tmp_path, monkeypatch):
    import zipfile

    import pytest

    cfg_dir = tmp_path / "cfg"
    log_dir = cfg_dir / "logs"
    log_dir.mkdir(parents=True)
    secret_target = tmp_path / "secret_outside.txt"
    secret_target.write_text("CANARY_DO_NOT_EXPORT", encoding="utf-8")
    try:
        (log_dir / "immich-go-gui.log").symlink_to(secret_target)
    except OSError as exc:
        pytest.skip(f"Symlink creation unavailable: {exc}")
    cfg_path = cfg_dir / "config.toml"
    cfg_path.write_text('server = "http://localhost:2283"\n', encoding="utf-8")
    zip_path = tmp_path / "diag.zip"

    monkeypatch.setattr(
        "gui.mixins.diagnostics.default_config_dir", lambda _p=None: cfg_dir
    )
    monkeypatch.setattr(
        "gui.mixins.diagnostics.default_config_path", lambda _p=None: cfg_path
    )
    monkeypatch.setattr(
        "gui.mixins.diagnostics.default_metadata_path",
        lambda _p=None: cfg_dir / "binary_metadata.json",
    )
    monkeypatch.setattr(
        "core.profile_manager.global_profiles_path",
        lambda: cfg_dir / "profiles.toml",
    )
    monkeypatch.setattr(
        "gui.mixins.diagnostics.QFileDialog.getSaveFileName",
        lambda *_a, **_k: (str(zip_path), "ZIP (*.zip)"),
    )
    monkeypatch.setattr(
        "gui.mixins.diagnostics.QMessageBox.information",
        lambda *_a, **_k: None,
    )

    gui.export_diagnostics()
    assert zip_path.is_file()
    with zipfile.ZipFile(zip_path) as zf:
        assert "log_tail.txt" not in zf.namelist()
        for name in zf.namelist():
            assert "CANARY_DO_NOT_EXPORT" not in zf.read(name).decode(
                "utf-8", errors="replace"
            )


def test_config_tab_inline_url_validation(gui):
    assert gui.switch_to_section("configuration") is True
    for bad in ("ftp://example.com", "http://localhost:99999", "http://host name"):
        gui.server_url_edit.setText(bad)
        res = gui.validate_inputs_light()
        assert "server" in res.field_errors
        assert res.errors

    for ok in ("http://127.0.0.1:2283", "localhost:2283", "immich", ""):
        gui.server_url_edit.setText(ok)
        res_ok = gui.validate_inputs_light()
        assert "server" not in res_ok.field_errors


def test_binary_check_updates_keeps_checking_caption_during_local_probe(
    gui, monkeypatch
):
    from core.binary_manager import BinaryStatus

    gui._binary_update_check_in_flight = True
    gui.btn_check_updates.setText("Checking…")
    gui._apply_binary_version_result(
        BinaryStatus(state="ok", card_text="Binary: 0.32.0", version_text="0.32.0"),
        "/bin/immich-go",
    )
    assert gui.btn_check_updates.text() == "Checking…"
    assert gui._binary_restore_caption == "Check for Updates"

    monkeypatch.setattr(
        "gui.mixins.binary_ui.QMessageBox.information", lambda *_a: None
    )
    gui._on_binary_updates_fetched("0.32.0", "0.32.0", "")
    assert gui._binary_update_check_in_flight is False
    assert gui.btn_check_updates.text() == "Check for Updates"


def test_tray_quit_double_re_deferral_preserves_quit_flag(gui, monkeypatch):
    from core.models import RunRecord, RunStatus

    gui._pending_close_after_cancel = True
    gui._quit_on_deferred_close = True
    gui._discard_config_on_deferred_close = False
    monkeypatch.setattr(gui, "has_unsaved_changes", lambda: False)
    monkeypatch.setattr(gui, "has_unsaved_server_details", lambda: False)
    monkeypatch.setattr(gui, "_cancel_active_manual_run", lambda: False)

    rec = RunRecord(
        run_id="r2",
        profile_name="default",
        tab_key="upload-folder",
        dry_run=True,
        display_command="immich-go upload from-folder --dry-run /photos",
        status=RunStatus.CANCELLED,
        exit_code=-1,
        started_at="2026-01-01T00:00:00+00:00",
        finished_at="2026-01-01T00:00:01+00:00",
        log_path="",
    )
    gui._on_manual_run_finished(rec)
    assert gui._pending_close_after_cancel is True
    assert gui._quit_on_deferred_close is True


def test_eliding_labels_used_for_config_footer_and_runs_meta(gui):
    from gui.widgets import ElidingLabel

    assert isinstance(gui.lbl_secrets_path_hint, ElidingLabel)
    assert isinstance(gui.lbl_footer_status, ElidingLabel)
    assert isinstance(gui.runs_page.lbl_run_meta, ElidingLabel)


def test_profile_switch_keeps_network_pause_until_check_returns(gui, monkeypatch):
    from core.monitor_config import MonitorConfig

    _ = gui.monitor_enabled_check
    gui._monitor_initialized = True
    gui._network_pause_reason = "Network paused: old profile"
    gui._auto_pause_reason = "Network paused: old profile"
    enabled_cfg = MonitorConfig(monitor_enabled=True)
    monkeypatch.setattr(
        "core.monitor_config.MonitorConfigStore.load", lambda _p: enabled_cfg
    )
    monkeypatch.setattr(gui, "_configure_monitor_activation", lambda **_k: None)
    gui._load_monitor_state()
    assert gui._network_pause_reason == "Network paused: re-checking policy"
    assert gui._auto_pause_reason == "Network paused: re-checking policy"


def test_rename_profile_updates_secrets_path_tooltip(gui, monkeypatch):
    from core.config_manager import default_secrets_path

    monkeypatch.setattr(gui, "_session_profile_name", lambda: "alpha")
    monkeypatch.setattr(
        "gui.mixins.profiles_ui.QInputDialog.getText",
        lambda *_a, **_k: ("beta", True),
    )
    monkeypatch.setattr(
        "gui.mixins.profiles_ui.rename_profile",
        lambda _old, _new: None,
    )
    monkeypatch.setattr(gui, "update_profiles_menu", lambda: None)
    monkeypatch.setattr(gui, "update_window_title", lambda: None)

    gui.on_rename_profile_clicked()
    expected = str(default_secrets_path("beta"))
    assert gui.lbl_secrets_path_hint.toolTip() == expected
    assert expected in gui.lbl_secrets_path_hint.text()


def test_watcher_batch_retained_while_network_paused_and_resumed(
    gui, tmp_path, monkeypatch
):
    from core.folder_runner import RunnerState
    from core.monitor_config import MonitorConfig
    from core.monitor_state import MonitorState

    _ = gui.monitor_enabled_check
    gui._ensure_monitor_backends()
    monkeypatch.setattr(gui, "_monitor_runner_state", RunnerState())
    monkeypatch.setattr(gui, "_monitor_thread", None, raising=False)
    folder = tmp_path / "photos"
    folder.mkdir()
    photo = folder / "img.jpg"
    photo.write_bytes(b"img")

    monkeypatch.setattr(
        gui,
        "monitor_config",
        MonitorConfig(monitor_enabled=True, folders=[str(folder)]),
    )
    monkeypatch.setattr(gui, "monitor_state", MonitorState())
    monkeypatch.setattr(
        gui, "_monitor_state_owner", gui._monitor_profile_name(), raising=False
    )
    monkeypatch.setattr(
        gui,
        "_network_pause_reason",
        "Network paused: re-checking policy",
        raising=False,
    )
    monkeypatch.setattr(
        gui,
        "_auto_pause_reason",
        "Network paused: re-checking policy",
        raising=False,
    )
    monkeypatch.setattr(gui, "_pending_retry", False, raising=False)
    monkeypatch.setattr(gui, "_pending_watcher_run", False, raising=False)

    requested: list[tuple[bool, str]] = []
    dispatched: list[tuple[list[str], bool, str]] = []
    monkeypatch.setattr(
        "core.monitor_state.MonitorStateStore.save", lambda *_a, **_k: None
    )
    gui._monitor_signals.run_requested.connect(
        lambda full, trig: requested.append((full, trig))
    )
    monkeypatch.setattr(
        gui, "_resolve_monitor_credentials", lambda: ("http://127.0.0.1:2283", "key")
    )
    monkeypatch.setattr(
        gui,
        "_run_all_folders",
        lambda folders, full, trig, *_a: dispatched.append((list(folders), full, trig)),
    )

    class _SyncThread:
        def __init__(self, target, args=(), daemon=True):
            self._target = target
            self._args = args

        def start(self):
            self._target(*self._args)

    monkeypatch.setattr("gui.mixins.monitor_mixin.threading.Thread", _SyncThread)

    gui._on_watcher_batch_ready([str(photo)])
    assert requested == []
    assert gui._pending_watcher_run is True
    assert gui._pending_retry is False
    assert (
        str(photo)
        in gui.monitor_state.get_folder_state(str(folder.resolve())).pending_files
    )

    gui._network_pause_reason = None
    gui._sync_auto_pause_state()
    assert dispatched == [([str(folder)], False, "watcher")]
    assert gui._pending_watcher_run is False


def test_save_server_details_restarts_network_check_when_monitor_active(
    gui, monkeypatch
):
    from unittest.mock import MagicMock

    _ = gui.monitor_enabled_check
    gui._monitor_initialized = True
    gui.monitor_config.monitor_enabled = True
    nm = MagicMock()
    gui._network_monitor = nm
    ticks: list[int] = []
    monkeypatch.setattr(gui, "_is_monitor_inactive", lambda: False)
    monkeypatch.setattr(
        gui, "_on_network_tick", lambda: ticks.append(gui._network_check_gen)
    )
    monkeypatch.setattr(
        "gui.mixins.persistence.save_server_url", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        gui, "_resolve_and_save_secret", lambda **_k: (MagicMock(message=""), False)
    )
    gui.server_url_edit.setText("http://127.0.0.1:2283")
    gui.api_key_edit.setText("dummy-key")
    prev_gen = getattr(gui, "_network_check_gen", 0)

    gui.save_server_details(show_popup=False)
    nm.set_server_url.assert_called_once_with("http://127.0.0.1:2283")
    assert ticks == [prev_gen + 1]


def test_rename_profile_partial_error_reconciles_gui(gui, monkeypatch):
    from core.config_manager import default_secrets_path
    from core.profile_manager import ProfileRenamePartialError

    warnings: list[tuple] = []
    monkeypatch.setattr(gui, "_session_profile_name", lambda: "alpha")
    gui._monitor_state_owner = "alpha"
    monkeypatch.setattr(
        "gui.mixins.profiles_ui.QInputDialog.getText",
        lambda *_a, **_k: ("beta", True),
    )
    monkeypatch.setattr(
        "gui.mixins.profiles_ui.rename_profile",
        lambda _old, _new: (_ for _ in ()).throw(
            ProfileRenamePartialError("partial", retained_name="beta")
        ),
    )
    monkeypatch.setattr(
        "gui.mixins.profiles_ui.QMessageBox.warning",
        lambda *args: warnings.append(args),
    )
    monkeypatch.setattr(gui, "update_profiles_menu", lambda: None)
    monkeypatch.setattr(gui, "update_window_title", lambda: None)

    gui.on_rename_profile_clicked()
    assert gui.app_config.profile_name == "beta"
    assert gui._monitor_state_owner == "beta"
    assert gui.lbl_secrets_path_hint.toolTip() == str(default_secrets_path("beta"))
    assert len(warnings) == 1
    assert "Partially Completed" in warnings[0][1]
