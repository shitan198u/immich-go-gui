from unittest.mock import MagicMock

from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import QMessageBox

from core.command_builder import validate_state_light
from gui.widgets.status_card import StatusCard


def test_status_card_elides_and_sets_tooltip(qtbot):
    card = StatusCard()
    qtbot.addWidget(card)
    card.resize(120, 80)
    qtbot.waitExposed(card)
    long_text = "Server: " + "x" * 200
    card.set_server("ok", long_text)
    assert card.txt_s.toolTip() == long_text
    assert card.txt_s.text() == long_text
    w = card.txt_s.contentsRect().width() or card.txt_s.width()
    if w > 0:
        elided = card.txt_s.fontMetrics().elidedText(long_text, card.txt_s._elide, w)
        assert len(elided) < len(long_text)
        assert "…" in elided


def test_active_manual_run_status_state(gui, monkeypatch):
    monkeypatch.setattr(gui, "has_active_manual_run", lambda: False)
    gui.update_status()
    assert gui.lbl_running_warning.isHidden() is True
    assert gui.btn_view_run.isHidden() is True

    monkeypatch.setattr(gui, "has_active_manual_run", lambda: True)
    gui.update_status()
    assert gui.lbl_running_warning.isHidden() is False
    assert gui.btn_view_run.isHidden() is False
    assert not gui.btn_run.isEnabled()
    assert not gui.btn_dry_run.isEnabled()

    monkeypatch.setattr(gui, "has_active_manual_run", lambda: False)
    gui.update_status()
    assert gui.lbl_running_warning.isHidden() is True
    assert gui.btn_view_run.isHidden() is True


def test_close_event_save_prompt(gui, monkeypatch):
    from PySide6.QtGui import QCloseEvent

    calls = {"pending": 0, "prompt": 0}

    def fake_prompt(context):
        calls["prompt"] += 1
        return QMessageBox.StandardButton.Save

    monkeypatch.setattr(gui, "_prompt_save_pending_configuration", fake_prompt)
    monkeypatch.setattr(
        gui,
        "_save_pending_configuration",
        lambda show_popup=False: (
            calls.__setitem__("pending", calls["pending"] + 1),
            True,
        )[1],
    )
    gui._mark_configuration_clean()
    gui._mark_server_details_clean()
    gui.inputs["config"]["server"].setText("http://changed:2283")
    event = QCloseEvent()
    gui.closeEvent(event)
    assert calls["prompt"] == 1
    assert calls["pending"] == 1
    assert event.isAccepted()


def test_close_event_both_tracks_dirty_single_prompt(gui, monkeypatch):
    from PySide6.QtGui import QCloseEvent

    calls = {"pending": 0, "prompt": 0}

    def fake_prompt(context):
        calls["prompt"] += 1
        return QMessageBox.StandardButton.Save

    monkeypatch.setattr(gui, "_prompt_save_pending_configuration", fake_prompt)
    monkeypatch.setattr(
        gui,
        "_save_pending_configuration",
        lambda show_popup=False: (
            calls.__setitem__("pending", calls["pending"] + 1),
            True,
        )[1],
    )
    gui._mark_configuration_clean()
    gui._mark_server_details_clean()
    gui.inputs["config"]["api_key"].setText("new-key")
    gui.inputs["config"]["skip-ssl"].setChecked(
        not gui.inputs["config"]["skip-ssl"].isChecked()
    )
    event = QCloseEvent()
    gui.closeEvent(event)
    assert calls["prompt"] == 1
    assert calls["pending"] == 1
    assert event.isAccepted()


def test_close_event_cancel_ignores(gui, monkeypatch):
    from PySide6.QtGui import QCloseEvent

    monkeypatch.setattr(
        gui,
        "_prompt_save_pending_configuration",
        lambda context: QMessageBox.StandardButton.Cancel,
    )
    monkeypatch.setattr(
        gui,
        "_save_pending_configuration",
        lambda show_popup=False: (_ for _ in ()).throw(AssertionError("save")),
    )
    gui._mark_configuration_clean()
    gui._mark_server_details_clean()
    gui.inputs["config"]["server"].setText("http://changed:2283")
    event = QCloseEvent()
    gui.closeEvent(event)
    assert not event.isAccepted()


def test_close_event_discard_no_save(gui, monkeypatch):
    from PySide6.QtGui import QCloseEvent

    calls = {"pending": 0, "prompt": 0}

    def fake_prompt(context):
        calls["prompt"] += 1
        return QMessageBox.StandardButton.Discard

    monkeypatch.setattr(gui, "_prompt_save_pending_configuration", fake_prompt)
    monkeypatch.setattr(
        gui,
        "_save_pending_configuration",
        lambda show_popup=False: calls.__setitem__("pending", calls["pending"] + 1),
    )
    gui._mark_configuration_clean()
    gui._mark_server_details_clean()
    gui.inputs["config"]["server"].setText("http://changed:2283")
    event = QCloseEvent()
    gui.closeEvent(event)
    assert calls["prompt"] == 1
    assert calls["pending"] == 0
    assert event.isAccepted()


def test_close_event_clean_skips_save_prompt(gui, monkeypatch):
    from PySide6.QtGui import QCloseEvent

    calls = {"question": 0}

    def fake_question(*args, **kwargs):
        calls["question"] += 1
        return kwargs.get("defaultButton")

    monkeypatch.setattr("gui.mixins.persistence.QMessageBox.question", fake_question)
    gui._mark_configuration_clean()
    gui._mark_server_details_clean()
    event = QCloseEvent()
    gui.closeEvent(event)
    assert calls["question"] == 0
    assert event.isAccepted()


def test_icon_cache_preserved_on_theme_switch_and_cleared_on_screen_change(
    gui, monkeypatch
):
    cleared = {"n": 0}

    def fake_clear():
        cleared["n"] += 1

    monkeypatch.setattr("gui.mixins.theme_mixin.clear_icon_cache", fake_clear)
    monkeypatch.setattr(
        "gui.mixins.theme_mixin.apply_application_theme", lambda mode: "dark"
    )
    monkeypatch.setattr(gui, "refresh_sidebar_icons", lambda *_: None)
    gui.apply_theme("Dark")
    assert cleared["n"] == 0
    gui._on_screen_changed()
    assert cleared["n"] == 1


def test_theme_switch_light_dark_system(gui, monkeypatch):
    # Avoid full QSS re-apply / widget walk — this test only checks mode state.
    monkeypatch.setattr(
        "gui.mixins.theme_mixin.apply_application_theme", lambda mode: "dark"
    )
    monkeypatch.setattr(gui, "findChildren", lambda *a, **k: [])
    monkeypatch.setattr(gui, "refresh_sidebar_icons", lambda *_: None)
    gui.apply_theme("Light")
    assert gui.theme_mode == "Light"
    gui.apply_theme("Dark")
    assert gui.theme_mode == "Dark"
    gui.apply_theme("System")
    assert gui.theme_mode == "System"


def test_validate_state_light_does_not_call_glob(monkeypatch):
    called = {"n": 0}

    def fake_glob(*_args, **_kwargs):
        called["n"] += 1
        return []

    monkeypatch.setattr("core.command_builder.glob.glob", fake_glob)
    res = validate_state_light(
        "upload-folder",
        {"server": "http://localhost:2283", "api_key": "key"},
        {"path": "/tmp/*.jpg"},
    )
    assert res.is_valid
    assert called["n"] == 0


def test_binary_debounce_and_ban_file_lines_repeat(gui):
    gui.toggle_advanced(True)
    gui.stacked_widget.setCurrentIndex(1)
    gui.upload_tabs.setCurrentIndex(0)
    gui.inputs["config"]["server"].setText("http://localhost:2283")
    gui.inputs["config"]["api_key"].setText("key")
    gui.inputs["upload-folder"]["path"].setText("/photos")

    fired = {"n": 0}
    original = gui._on_manual_binary_changed

    def counting_handler():
        fired["n"] += 1
        original()

    gui._on_manual_binary_changed = counting_handler
    gui.binary_debounce.timeout.emit()

    ban_row = gui.adv_rows["upload-folder"]["ban-file"]
    ban_row.enable.setChecked(True)
    ban_row.value_widget.setPlainText("*.tmp\n*.bak")
    gui._do_update_status()


def test_inline_field_errors_shown_on_validation(gui):
    gui.stacked_widget.setCurrentIndex(1)
    gui.upload_tabs.setCurrentIndex(0)
    gui.inputs["config"]["server"].setText("http://localhost:2283")
    gui.inputs["config"]["api_key"].setText("key")
    gui.inputs["upload-folder"]["path"].clear()
    gui.update_status()
    lbl = gui._field_error_labels[("upload-folder", "path")]
    assert lbl.text()
    assert "required" in lbl.text().lower()


def test_immich_tabs_show_inline_error_for_invalid_date_range(gui):
    gui.inputs["config"]["server"].setText("http://localhost:2283")
    gui.inputs["config"]["api_key"].setText("key")

    gui.stacked_widget.setCurrentIndex(1)
    gui.upload_tabs.setCurrentIndex(4)  # upload-immich
    gui.inputs["upload-immich"]["from-server"].setText("http://src:2283")
    gui.inputs["upload-immich"]["from-api-key"].setText("src-key")
    gui.inputs["upload-immich"]["from-date-range"].setText("not-a-date")
    gui.update_status()
    lbl = gui._field_error_labels[("upload-immich", "from-date-range")]
    assert lbl.text()

    gui.inputs["upload-immich"]["from-date-range"].clear()

    gui.stacked_widget.setCurrentIndex(2)
    gui.archive_tabs.setCurrentIndex(4)  # archive-immich
    gui.inputs["archive-immich"]["write-to"].setText("/tmp/out")
    gui.inputs["archive-immich"]["from-date-range"].setText("not-a-date")
    gui.update_status()
    lbl_arch = gui._field_error_labels[("archive-immich", "from-date-range")]
    assert lbl_arch.text()

    gui.inputs["archive-immich"]["from-date-range"].clear()


def test_weak_slot_releases_deleted_receiver():
    import gc
    import weakref

    from theme import _weak_slot

    calls = []

    class Receiver:
        def on_changed(self):
            calls.append(True)

    obj = Receiver()
    obj_ref = weakref.ref(obj)
    slot = _weak_slot(obj.on_changed)
    slot()
    assert calls == [True]
    del obj
    gc.collect()
    assert obj_ref() is None
    slot()
    assert calls == [True]


def test_apply_application_theme_detaches_existing_stylesheet_first(qapp, monkeypatch):
    from theme import apply_application_theme

    calls = []
    orig_set_ss = qapp.setStyleSheet

    def tracked_set_ss(ss):
        calls.append(ss)
        return orig_set_ss(ss)

    monkeypatch.setattr(qapp, "setStyleSheet", tracked_set_ss)
    orig_set_ss("QWidget { color: red; }")
    apply_application_theme("light", force=True)
    assert calls[0] == ""
    assert len(calls) == 2
    assert calls[1] != ""


def test_add_browse_action_uses_applied_theme_when_system(gui, qtbot, monkeypatch):
    from PySide6.QtWidgets import QLineEdit

    edit = QLineEdit()
    qtbot.addWidget(edit)
    seen = []

    monkeypatch.setattr(gui, "theme_mode", "system")
    monkeypatch.setattr(gui, "_applied_theme", "light")
    monkeypatch.setattr(
        "gui.mixins.form_helpers.load_themed_icon",
        lambda name, theme: (
            seen.append((name, theme)),
            gui.style().standardIcon(gui.style().StandardPixmap.SP_DirIcon),
        )[1],
    )
    gui._add_browse_action(edit, "Select folder")
    assert seen == [("folder", "light")]


def test_sync_target_server_labels_normalizes_url(gui):
    srv_edit = gui.inputs["config"]["server"]
    orig_srv = srv_edit.text()
    try:
        gui.stacked_widget.setCurrentIndex(3)
        srv_edit.setText("immich.example.com:2283/")
        gui._sync_target_server_labels(("stack",))
        assert (
            gui.inputs["stack"]["target-server"].text()
            == "http://immich.example.com:2283"
        )
    finally:
        srv_edit.setText(orig_srv)
        gui._sync_target_server_labels()


def test_close_event_save_failure_vetoes_appimage_restart(gui, monkeypatch):
    monkeypatch.setattr(gui, "_force_close", False, raising=False)
    monkeypatch.setattr(gui, "_restart_intent", True, raising=False)
    monkeypatch.setattr(gui, "_pending_restart_command", ["/tmp/new.AppImage"])
    monkeypatch.setattr(gui, "_pending_close_after_cancel", True)
    monkeypatch.setattr(gui, "_quit_on_deferred_close", True)
    monkeypatch.setattr(gui, "has_active_manual_run", lambda: False)
    monkeypatch.setattr(
        gui,
        "_prompt_save_pending_configuration",
        lambda _: QMessageBox.StandardButton.Save,
    )
    save = MagicMock(return_value=False)
    monkeypatch.setattr(gui, "_save_pending_configuration", save)
    shutdown = MagicMock()
    monkeypatch.setattr(gui, "_shutdown_monitor_safely", shutdown)
    handle_tray = MagicMock(return_value=True)
    monkeypatch.setattr(gui.tray_manager, "handle_close", handle_tray)

    event = QCloseEvent()
    gui.closeEvent(event)

    handle_tray.assert_not_called()
    save.assert_called_once_with(show_popup=False)
    shutdown.assert_not_called()
    assert not event.isAccepted()
    assert gui._pending_restart_command is None
    assert not gui._pending_close_after_cancel
    assert not gui._quit_on_deferred_close
