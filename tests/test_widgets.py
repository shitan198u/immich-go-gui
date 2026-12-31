from unittest.mock import MagicMock, patch

from PySide6.QtCore import QMimeData, QPointF, Qt, QUrl
from PySide6.QtGui import QDropEvent

from core.flag_registry import REGISTRY
from gui.widgets import DroppablePlainTextEdit
from gui.widgets.activity_feed import ActivityFeed
from gui.widgets.advanced_flag_row import AdvancedFlagRow
from gui.widgets.eliding_label import ElidingLabel


class _FixedWidthLabel(ElidingLabel):
    """ElidingLabel subclass exposing a settable width() for sizeHint tests."""

    _test_width = 0

    def width(self):
        return self._test_width


def test_advanced_flag_row_duration_minutes_uses_static_unit_label(qtbot):
    flag_def = next(
        d
        for defs in REGISTRY.flags.values()
        for d in defs
        if d.kind == "duration_minutes"
    )
    row = AdvancedFlagRow(flag_def)
    qtbot.addWidget(row)
    assert row.value_widget.suffix() == ""


def test_advanced_flag_row_int_respects_flagdef_min_max(qtbot):
    """concurrent-tasks is 1-20 in flags.toml; UI must clamp, not 0-999999."""
    flag_def = next(
        f
        for f in REGISTRY.advanced_defs("upload-folder")
        if f.key == "concurrent-tasks"
    )
    assert flag_def.min_val == 1 and flag_def.max_val == 20
    row = AdvancedFlagRow(flag_def)
    qtbot.addWidget(row)
    spin = row.value_widget
    assert spin.minimum() == 1
    assert spin.maximum() == 20
    row.set_value(99)
    assert spin.value() == 20


def test_droppable_plain_text_edit_drop(qapp, qtbot):
    edit = DroppablePlainTextEdit()
    qtbot.addWidget(edit)
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile("/path/a.zip"), QUrl.fromLocalFile("/path/b.zip")])
    event = QDropEvent(
        QPointF(0, 0),
        Qt.DropAction.CopyAction,
        mime,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    edit.dropEvent(event)
    assert edit.toPlainText() == "/path/a.zip\n/path/b.zip"


def test_activity_feed_sets_document_block_limit(qapp, qtbot):
    feed = ActivityFeed()
    qtbot.addWidget(feed)

    assert feed._text.document().maximumBlockCount() == feed.max_entries


def test_browse_takeout_zips(gui):
    gui.stacked_widget.setCurrentIndex(1)
    gui.upload_tabs.setCurrentIndex(1)
    with patch(
        "PySide6.QtWidgets.QFileDialog.getOpenFileNames",
        return_value=(["/path/a.zip", "/path/b.zip"], ""),
    ):
        gui.browse_takeout_zips()
        assert (
            gui.inputs["upload-gp"]["path"].toPlainText() == "/path/a.zip\n/path/b.zip"
        )


def test_browse_folder_upload(gui):
    gui.stacked_widget.setCurrentIndex(1)
    gui.upload_tabs.setCurrentIndex(0)
    with patch(
        "PySide6.QtWidgets.QFileDialog.getExistingDirectory",
        return_value="/selected/folder",
    ):
        gui.browse_folder_upload()
        assert gui.inputs["upload-folder"]["path"].text() == "/selected/folder"


def test_native_dialog_options_passed(gui):
    with patch(
        "PySide6.QtWidgets.QFileDialog.getExistingDirectory", return_value="/test/path"
    ) as mock_get_dir:
        gui._browse_into(MagicMock(), "Test Caption")
        mock_get_dir.assert_called_once()
        from PySide6.QtWidgets import QFileDialog

        args, kwargs = mock_get_dir.call_args
        assert (
            args[3] == QFileDialog.Option.ShowDirsOnly
            or kwargs.get("options") == QFileDialog.Option.ShowDirsOnly
        )


def _expected_hint_width(full_w, widget_width):
    """Mirror ElidingLabel.sizeHint()'s width calculation."""
    if widget_width > 0:
        return min(full_w, max(widget_width, 200))
    return full_w


def test_eliding_label_size_hint_unsized_uses_full_text_width(qtbot):
    """When the widget has no width yet, sizeHint should not clamp at all."""
    label = _FixedWidthLabel("A moderately long label used for size hint testing")
    qtbot.addWidget(label)
    label._test_width = 0

    fm = label.fontMetrics()
    full_w = fm.horizontalAdvance(label.text()) + 2
    hint = label.sizeHint()

    assert hint.width() == full_w
    assert hint.height() == fm.lineSpacing()


def test_eliding_label_size_hint_clamps_to_200_when_narrow_and_long(qtbot):
    """Narrow widget (<200px) with long text should clamp the hint to 200."""
    label = _FixedWidthLabel(
        "A very long piece of text that will clearly exceed two hundred pixels"
    )
    qtbot.addWidget(label)

    fm = label.fontMetrics()
    full_w = fm.horizontalAdvance(label.text()) + 2
    assert full_w > 200  # sanity check on the fixture text

    label._test_width = 50
    hint = label.sizeHint()

    assert hint.width() == 200
    assert hint.width() == _expected_hint_width(full_w, 50)


def test_eliding_label_size_hint_uses_full_width_when_short_text_and_narrow(qtbot):
    """Narrow widget but short text: hint should not be padded up to the width."""
    label = _FixedWidthLabel("short")
    qtbot.addWidget(label)

    fm = label.fontMetrics()
    full_w = fm.horizontalAdvance(label.text()) + 2
    assert full_w < 200  # sanity check on the fixture text

    label._test_width = 50
    hint = label.sizeHint()

    assert hint.width() == full_w
    assert hint.width() == _expected_hint_width(full_w, 50)


def test_eliding_label_size_hint_caps_at_widget_width_when_wide(qtbot):
    """Wide widget (>=200px) should cap the hint at the widget's own width."""
    label = _FixedWidthLabel(
        "An extremely long label text intended to exceed three hundred pixels of width"
    )
    qtbot.addWidget(label)

    fm = label.fontMetrics()
    full_w = fm.horizontalAdvance(label.text()) + 2
    assert full_w > 300  # sanity check on the fixture text

    label._test_width = 300
    hint = label.sizeHint()

    assert hint.width() == 300
    assert hint.width() == _expected_hint_width(full_w, 300)


def test_eliding_label_size_hint_uses_full_width_when_less_than_widget_width(qtbot):
    """Short text inside a wide widget should report its own (smaller) full width."""
    label = _FixedWidthLabel("short")
    qtbot.addWidget(label)

    fm = label.fontMetrics()
    full_w = fm.horizontalAdvance(label.text()) + 2

    label._test_width = 300
    hint = label.sizeHint()

    assert hint.width() == full_w
    assert hint.width() == _expected_hint_width(full_w, 300)


def test_eliding_label_change_event_is_reentrant_safe(qtbot):
    from PySide6.QtCore import QEvent

    label = ElidingLabel("A long path/to/some/file/for/eliding")
    qtbot.addWidget(label)
    calls = {"n": 0}
    orig_refresh = label._refresh

    def guarded_refresh():
        calls["n"] += 1
        orig_refresh()
        if calls["n"] < 2:
            label.changeEvent(QEvent(QEvent.Type.StyleChange))

    label._refresh = guarded_refresh
    label.changeEvent(QEvent(QEvent.Type.StyleChange))
    assert calls["n"] == 1


def test_activity_feed_theme_contrast_and_refresh(qapp, qtbot):
    qapp.setProperty("theme", "light")
    feed = ActivityFeed()
    qtbot.addWidget(feed)
    feed.add_entry("photos", "Uploaded image.jpg", "info")
    feed._flush()

    cursor = feed._text.textCursor()
    cursor.setPosition(1)
    light_color = cursor.charFormat().foreground().color().name().lower()
    assert light_color == "#18222c"

    qapp.setProperty("theme", "dark")
    feed.refresh_theme()
    cursor = feed._text.textCursor()
    cursor.setPosition(1)
    dark_color = cursor.charFormat().foreground().color().name().lower()
    assert dark_color == "#e8ecef"


def test_progress_card_refresh_theme_preserves_fields(qapp, qtbot):
    from gui.widgets.activity_feed import ProgressCard

    qapp.setProperty("theme", "light")
    card = ProgressCard()
    qtbot.addWidget(card)
    card.set_idle()
    assert "#5d6b7a" in card.status_label.styleSheet().lower()
    prev_folders = card.folders_label.text()

    qapp.setProperty("theme", "dark")
    card.refresh_theme()
    assert "#97a1aa" in card.status_label.styleSheet().lower()
    assert card.folders_label.text() == prev_folders


def test_eliding_label_defers_elision_until_shown_and_caches_refresh(
    qtbot, monkeypatch
):
    elide_calls = {"n": 0}
    label = ElidingLabel("A very long path/to/some/file/for/eliding")
    qtbot.addWidget(label)
    orig_fm = label.fontMetrics

    class _CountingFM:
        def __init__(self, fm):
            self._fm = fm

        def elidedText(self, *args, **kwargs):
            elide_calls["n"] += 1
            return self._fm.elidedText(*args, **kwargs)

        def __getattr__(self, name):
            return getattr(self._fm, name)

    monkeypatch.setattr(label, "fontMetrics", lambda: _CountingFM(orig_fm()))
    label.setText("Another long path/to/some/file/for/eliding")
    assert elide_calls["n"] == 0

    label.resize(120, 24)
    label.show()
    qtbot.waitExposed(label)
    first_count = elide_calls["n"]
    assert first_count >= 1

    # Repeating _refresh without state change is a cached no-op.
    label._refresh()
    assert elide_calls["n"] == first_count


def test_droppable_widgets_ignore_non_local_drops(qapp):
    from unittest.mock import MagicMock

    from PySide6.QtCore import QMimeData, QUrl

    from gui.widgets.droppable import DroppableLineEdit, DroppablePlainTextEdit

    mime = QMimeData()
    mime.setUrls([QUrl("https://example.com/not-local")])
    for widget in (DroppableLineEdit(), DroppablePlainTextEdit()):
        ev = MagicMock()
        ev.mimeData.return_value = mime
        widget.dropEvent(ev)
        ev.ignore.assert_called_once()
        ev.acceptProposedAction.assert_not_called()


def test_droppable_widgets_accept_uri_list_drag_enter(qapp, qtbot):
    """Ensure Shiboken dispatches dragEnterEvent for text/uri-list-only drags."""
    from PySide6.QtCore import QCoreApplication, QMimeData, QPoint, Qt
    from PySide6.QtGui import QDragEnterEvent

    from gui.widgets.droppable import DroppableLineEdit, DroppablePlainTextEdit

    mime = QMimeData()
    mime.setData("text/uri-list", b"file:///path/to/photos\r\n")
    assert mime.hasUrls()
    assert not mime.hasFormat("text/plain")
    for widget in (DroppableLineEdit(), DroppablePlainTextEdit()):
        qtbot.addWidget(widget)
        ev = QDragEnterEvent(
            QPoint(5, 5),
            Qt.DropAction.CopyAction,
            mime,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        target = widget.viewport() if hasattr(widget, "viewport") else widget
        QCoreApplication.sendEvent(target, ev)
        assert ev.isAccepted(), f"{type(widget).__name__} rejected URI drag"


def test_activity_feed_show_title_false_omits_inner_heading(qapp):
    from PySide6.QtWidgets import QLabel

    from gui.widgets.activity_feed import ActivityFeed

    with_title = ActivityFeed(show_title=True)
    assert any(lbl.text() == "Activity" for lbl in with_title.findChildren(QLabel))

    without_title = ActivityFeed(show_title=False)
    assert not any(
        lbl.text() == "Activity" for lbl in without_title.findChildren(QLabel)
    )


def test_folder_list_rejects_nonexistent_folder(qapp, tmp_path, monkeypatch):
    from gui.tabs.monitor_tab import FolderListWidget

    warnings: list[tuple] = []
    monkeypatch.setattr(
        "PySide6.QtWidgets.QMessageBox.warning",
        lambda *args: warnings.append(args),
    )

    fl = FolderListWidget()
    missing = str(tmp_path / "does-not-exist")
    fl._folder_input.setText(missing)
    fl._add_current()
    assert fl.get_folders() == []
    assert len(warnings) == 1

    existing = tmp_path / "real"
    existing.mkdir()
    fl._folder_input.setText(str(existing))
    fl._add_current()
    assert fl.get_folders() == [str(existing)]


def _walk_focus_chain(start, *, visible_only: bool = False):
    chain = []
    seen: set[int] = set()
    cur = start
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        if not visible_only or cur.isVisible():
            chain.append(cur)
        cur = cur.nextInFocusChain()
    return chain


def test_upload_tab_focus_chain_reaches_form_controls(gui):
    from PySide6.QtWidgets import QComboBox, QLineEdit, QPlainTextEdit, QPushButton

    was_visible = gui.isVisible()
    prev_idx = gui.upload_tabs.currentIndex()
    try:
        gui.switch_to_section("upload")
        gui.show()
        visited = _walk_focus_chain(gui.upload_tabs.tabBar(), visible_only=True)

        assert any(isinstance(w, QLineEdit) for w in visited)
        assert any(isinstance(w, QPushButton) for w in visited)
        assert any(isinstance(w, QComboBox) for w in visited)

        # Google Takeout's DroppablePlainTextEdit must precede browse buttons
        gui.upload_tabs.setCurrentIndex(1)
        takeout_visited = _walk_focus_chain(gui.upload_tabs.tabBar(), visible_only=True)
        first_editor = next(
            (i for i, w in enumerate(takeout_visited) if isinstance(w, QPlainTextEdit)),
            None,
        )
        first_btn = next(
            (i for i, w in enumerate(takeout_visited) if isinstance(w, QPushButton)),
            None,
        )
        assert first_editor is not None
        assert first_btn is not None
        assert first_editor < first_btn
    finally:
        gui.upload_tabs.setCurrentIndex(prev_idx)
        if not was_visible:
            gui.hide()


def test_standalone_breadcrumbs_capitalized(gui):
    gui.switch_to_section("configuration")
    assert gui.lbl_crumb.text() == "Configuration"
    assert gui.lbl_app_name.text() == "Configuration"
    gui.switch_to_section("stack")
    assert gui.lbl_crumb.text() == "Stack Assets"
    assert gui.lbl_app_name.text() == "Stack Assets"
    gui.switch_to_section("monitor")
    assert gui.lbl_crumb.text() == "Monitor"
    assert gui.lbl_app_name.text() == "Backup Monitor"
    gui.switch_to_section("runs")
    assert gui.lbl_crumb.text() == "Runs"
    assert gui.lbl_app_name.text() == "Runs"
    # Direct lowercase switch_tab callers must also render capitalized crumbs & titles
    gui.switch_tab(0, "configuration", gui.btn_config)
    assert gui.lbl_crumb.text() == "Configuration"
    assert gui.lbl_app_name.text() == "Configuration"
    gui.switch_tab(3, "stack", gui.btn_stack)
    assert gui.lbl_crumb.text() == "Stack Assets"
    assert gui.lbl_app_name.text() == "Stack Assets"


def test_advanced_rows_precede_footer_in_tab_order(gui):
    prev_adv = gui.is_advanced
    try:
        gui.switch_to_section("upload")
        gui.toggle_advanced(True)
        gui._ensure_advanced_built("upload-folder")
        adv_rows = gui.adv_rows["upload-folder"]
        sample_row = next(
            r for r in adv_rows.values() if getattr(r, "value_widget", None) is not None
        )
        chain = _walk_focus_chain(gui.upload_tabs.tabBar())
        assert sample_row.enable in chain
        assert sample_row.value_widget in chain
        assert gui.btn_run in chain
        assert chain.index(sample_row.enable) < chain.index(gui.btn_run)
        assert chain.index(sample_row.value_widget) < chain.index(gui.btn_run)
    finally:
        gui.toggle_advanced(prev_adv)
