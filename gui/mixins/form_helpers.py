from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from core.advanced_flags import ADVANCED_FLAGS
from gui.widgets import AdvancedFlagRow, Card, FormSection, make_banner
from theme import load_themed_icon


class FormHelpersMixin:
    def _make_field_error_label(self) -> QLabel:
        lbl = QLabel("")
        lbl.setObjectName("FieldError")
        lbl.setWordWrap(True)
        lbl.setStyleSheet("color: #E06C75; font-size: 12px;")
        lbl.hide()
        return lbl

    def _register_field_error_label(
        self, tab_key: str, field_key: str, label: QLabel
    ) -> None:
        self._field_error_labels[(tab_key, field_key)] = label

    def _wrap_with_field_error(
        self, tab_key: str, field_key: str, widget: QWidget
    ) -> QWidget:
        container = QWidget()
        layout = QVBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        layout.addWidget(widget)
        err = self._make_field_error_label()
        layout.addWidget(err)
        self._register_field_error_label(tab_key, field_key, err)
        self._bind_field_error_clear(tab_key, field_key, widget)
        return container

    def _bind_field_error_clear(self, tab_key: str, field_key: str, widget) -> None:
        def on_edited(*_args):
            dirty = getattr(self, "_dirty_fields", None)
            if dirty is None:
                dirty = set()
                self._dirty_fields = dirty
            dirty.add((tab_key, field_key))
            self._clear_field_error(tab_key, field_key)

        if hasattr(widget, "textChanged"):
            widget.textChanged.connect(on_edited)
        elif hasattr(widget, "plainTextChanged"):
            widget.plainTextChanged.connect(on_edited)

    def _mark_tab_submitted(self, tab_key: str) -> None:
        submitted = getattr(self, "_submitted_tabs", None)
        if submitted is None:
            submitted = set()
            self._submitted_tabs = submitted
        submitted.add(tab_key)

    def _clear_field_error(self, tab_key: str, field_key: str) -> None:
        lbl = self._field_error_labels.get((tab_key, field_key))
        if lbl is not None:
            lbl.clear()
            lbl.hide()

    def _apply_field_errors(
        self, tab_key: str, field_errors: dict[str, str] | None
    ) -> None:
        field_errors = field_errors or {}
        active_labels = getattr(self, "_active_error_labels", None)
        if active_labels is None:
            active_labels = set()
            self._active_error_labels = active_labels

        # Clear previously visible error labels that are no longer active
        for lbl in list(active_labels):
            lbl.clear()
            lbl.hide()
        active_labels.clear()

        dirty = getattr(self, "_dirty_fields", set())
        submitted = getattr(self, "_submitted_tabs", set())

        for (label_tab, field_key), lbl in self._field_error_labels.items():
            if field_key in ("server", "api_key") or label_tab == tab_key:
                msg = field_errors.get(field_key, "")
                is_interacted = (
                    (label_tab, field_key) in dirty
                    or tab_key in submitted
                    or "required" not in msg.lower()
                )
                if msg and is_interacted:
                    lbl.setText(msg)
                    lbl.show()
                    active_labels.add(lbl)

    def _add_ssl_skip_row(
        self,
        form: FormSection,
        tab_dict: dict,
        key: str = "skip-ssl",
        label_text: str = "Skip SSL Verification",
    ):
        chk_ssl = QCheckBox(label_text)
        tab_dict[key] = chk_ssl
        container = QVBoxLayout()
        container.setContentsMargins(0, 0, 0, 0)
        container.setSpacing(4)
        container.addWidget(chk_ssl)
        warn_banner = make_banner(
            "Skipping SSL verification reduces security. "
            "Use only for trusted self-hosted servers with self-signed certificates.",
            tone="warning",
            theme=getattr(self, "_applied_theme", None),
        )
        warn_banner.setVisible(False)
        container.addWidget(warn_banner)
        chk_ssl.toggled.connect(warn_banner.setVisible)
        form.addRow("", container)
        return chk_ssl

    def _set_password_revealed(
        self, line_edit: QLineEdit, action, revealed: bool
    ) -> None:
        line_edit.setEchoMode(
            QLineEdit.EchoMode.Normal if revealed else QLineEdit.EchoMode.Password
        )
        action.icon_name = "eye-off" if revealed else "eye"
        cur_theme = getattr(self, "_applied_theme", None) or "dark"
        action.setIcon(load_themed_icon(action.icon_name, cur_theme))

    def _reset_password_visibility(self) -> None:
        """Reset all password-toggle fields to masked mode and the eye icon."""
        for line_edit, action in getattr(self, "_password_toggles", ()):
            self._set_password_revealed(line_edit, action, False)

    def _add_password_toggle(self, line_edit: QLineEdit):
        theme = getattr(self, "_applied_theme", None) or "dark"
        action = line_edit.addAction(
            load_themed_icon("eye", theme), QLineEdit.ActionPosition.TrailingPosition
        )
        action.icon_name = "eye"
        action.setToolTip("Show or hide secret")
        themed_actions = getattr(self, "_themed_actions", None)
        if themed_actions is None:
            themed_actions = []
            self._themed_actions = themed_actions
        themed_actions.append(action)

        password_toggles = getattr(self, "_password_toggles", None)
        if password_toggles is None:
            password_toggles = []
            self._password_toggles = password_toggles
        password_toggles.append((line_edit, action))

        def _toggle():
            self._set_password_revealed(
                line_edit,
                action,
                line_edit.echoMode() == QLineEdit.EchoMode.Password,
            )

        action.triggered.connect(_toggle)
        for child in line_edit.findChildren(QToolButton):
            child.setAutoRaise(True)
            child.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def _add_browse_file_action(self, line_edit: QLineEdit, title: str):
        theme = getattr(self, "_applied_theme", None) or "dark"
        action = line_edit.addAction(
            load_themed_icon("folder", theme), QLineEdit.ActionPosition.TrailingPosition
        )
        action.icon_name = "folder"
        action.setToolTip(title)
        themed_actions = getattr(self, "_themed_actions", None)
        if themed_actions is None:
            themed_actions = []
            self._themed_actions = themed_actions
        themed_actions.append(action)

        def _pick():
            path, _ = QFileDialog.getOpenFileName(self, title)
            if path:
                line_edit.setText(path)

        action.triggered.connect(_pick)
        for child in line_edit.findChildren(QToolButton):
            child.setAutoRaise(True)
            child.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def _add_browse_action(self, line_edit: QLineEdit, title: str):
        theme = getattr(self, "theme_mode", "dark")
        action = line_edit.addAction(
            load_themed_icon("folder", theme), QLineEdit.ActionPosition.TrailingPosition
        )
        action.icon_name = "folder"
        themed_actions = getattr(self, "_themed_actions", None)
        if themed_actions is None:
            themed_actions = []
            self._themed_actions = themed_actions
        themed_actions.append(action)
        action.triggered.connect(lambda: self._browse_into(line_edit, title))
        for child in line_edit.findChildren(QToolButton):
            child.setAutoRaise(True)
            child.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def _browse_into(self, line_edit: QLineEdit, title: str):
        folder = QFileDialog.getExistingDirectory(
            self,
            title,
            "",
            QFileDialog.Option.ShowDirsOnly,
        )
        if folder:
            line_edit.setText(folder)

    def _build_advanced_flags_card(self, tab_key: str, schema_key: str | None = None):
        """Build an advanced-flags card, deferring row widget creation until needed.

        Args:
            tab_key: Storage key for ``adv_rows`` (also the default schema).
            schema_key: Optional different schema to source flag definitions
                from (e.g. the Monitor tab reuses "upload-folder" flags but
                stores rows under its own key).
        """
        card = Card("Advanced Flags")

        hint = QLabel(
            "Advanced flags are disabled by default. "
            "Check a flag to include it in the generated command."
        )
        hint.setObjectName("Hint")
        hint.setWordWrap(True)
        card.layout.addWidget(hint)

        filter_bar = QHBoxLayout()
        filter_bar.setContentsMargins(0, 0, 0, 0)
        filter_bar.setSpacing(8)
        search_edit = QLineEdit()
        search_edit.setPlaceholderText("Filter flags by name or description…")
        theme = getattr(self, "_applied_theme", None) or "dark"
        search_act = search_edit.addAction(
            load_themed_icon("search", theme), QLineEdit.ActionPosition.LeadingPosition
        )
        search_act.icon_name = "search"
        themed_actions = getattr(self, "_themed_actions", None)
        if themed_actions is None:
            themed_actions = []
            self._themed_actions = themed_actions
        themed_actions.append(search_act)
        filter_bar.addWidget(search_edit, 1)

        btn_enabled_only = QPushButton("Enabled only")
        btn_enabled_only.setObjectName("FilterChip")
        btn_enabled_only.setCheckable(True)
        btn_enabled_only.setCursor(Qt.CursorShape.PointingHandCursor)
        filter_bar.addWidget(btn_enabled_only, 0)
        card.layout.addLayout(filter_bar)

        rows_container = QVBoxLayout()
        rows_container.setContentsMargins(0, 0, 0, 0)
        rows_container.setSpacing(6)
        card.layout.addLayout(rows_container)

        empty_filter_lbl = QLabel("No matching advanced flags.")
        empty_filter_lbl.setObjectName("Hint")
        empty_filter_lbl.setVisible(False)
        card.layout.addWidget(empty_filter_lbl)

        card.setVisible(bool(getattr(self, "is_advanced", False)))
        self.adv_frames.append(card)

        if not hasattr(self, "adv_rows"):
            self.adv_rows = {}
        if not hasattr(self, "_adv_filter_callbacks"):
            self._adv_filter_callbacks = {}

        effective_schema = schema_key or tab_key
        section_entries: list[tuple[QLabel, list[AdvancedFlagRow]]] = []

        def _apply_filter():
            query = search_edit.text().strip().lower()
            only_enabled = btn_enabled_only.isChecked()
            any_visible = False
            for sec_lbl, sec_rows in section_entries:
                sec_visible = False
                for r in sec_rows:
                    haystack = f"{r.def_.flag} {r.def_.label} {r.def_.hint}".lower()
                    matches_text = not query or query in haystack
                    matches_enabled = not only_enabled or r.enable.isChecked()
                    show = matches_text and matches_enabled
                    r.setVisible(show)
                    if show:
                        sec_visible = True
                        any_visible = True
                sec_lbl.setVisible(sec_visible)
            empty_filter_lbl.setVisible(bool(section_entries) and not any_visible)

        search_edit.textChanged.connect(_apply_filter)
        btn_enabled_only.toggled.connect(_apply_filter)
        self._adv_filter_callbacks[tab_key] = _apply_filter

        def _flag_category(def_) -> str:
            f = (def_.flag or def_.key).lower()
            if any(
                k in f
                for k in (
                    "concurrent",
                    "timeout",
                    "ssl",
                    "pause",
                    "rate",
                    "retry",
                    "client-",
                    "session",
                )
            ):
                return "Performance & Network"
            if any(
                k in f
                for k in (
                    "log",
                    "trace",
                    "no-ui",
                    "dry-run",
                    "debug",
                    "verbose",
                )
            ):
                return "Logging & Diagnostics"
            if any(
                k in f
                for k in (
                    "album",
                    "stack",
                    "manage-",
                    "tz",
                    "time",
                    "device",
                    "sidecar",
                    "xmp",
                    "live",
                    "burst",
                    "tag",
                )
            ):
                return "Albums, Stacking & Metadata"
            if any(
                k in f
                for k in (
                    "date",
                    "include",
                    "exclude",
                    "ext",
                    "from-",
                    "favorite",
                    "archived",
                    "trash",
                    "rating",
                    "people",
                    "city",
                    "state",
                    "country",
                    "make",
                    "model",
                    "partner",
                )
            ):
                return "Source & Filtering"
            return "General Options"

        def _populate_rows():
            rows: dict[str, AdvancedFlagRow] = {}
            dict.__setitem__(self.adv_rows, tab_key, rows)
            grouped: dict[str, list] = {}
            for def_ in ADVANCED_FLAGS.get(effective_schema, ()):
                grouped.setdefault(_flag_category(def_), []).append(def_)

            cat_order = [
                "Source & Filtering",
                "Albums, Stacking & Metadata",
                "Performance & Network",
                "Logging & Diagnostics",
                "General Options",
            ]
            for cat in cat_order:
                defs = grouped.get(cat)
                if not defs:
                    continue
                sec_lbl = QLabel(cat.upper())
                sec_lbl.setObjectName("SectionLabel")
                rows_container.addWidget(sec_lbl)
                sec_rows: list[AdvancedFlagRow] = []
                for def_ in defs:
                    row = AdvancedFlagRow(def_)
                    row.enable.toggled.connect(
                        lambda _, r=row: self._schedule_status_update()
                    )
                    row.enable.toggled.connect(lambda _=False: _apply_filter())
                    if hasattr(row.value_widget, "textChanged"):
                        row.value_widget.textChanged.connect(
                            lambda *_, r=row: self._schedule_status_update()
                        )
                    elif hasattr(row.value_widget, "currentIndexChanged"):
                        row.value_widget.currentIndexChanged.connect(
                            lambda _, r=row: self._schedule_status_update()
                        )
                    elif hasattr(row.value_widget, "valueChanged"):
                        row.value_widget.valueChanged.connect(
                            lambda _, r=row: self._schedule_status_update()
                        )
                    rows[def_.key] = row
                    sec_rows.append(row)
                    rows_container.addWidget(row)
                section_entries.append((sec_lbl, sec_rows))

            if tab_key == "monitor":
                pending = getattr(self, "_pending_monitor_advanced_state", None)
                if isinstance(pending, dict):
                    for key, state in pending.items():
                        row = rows.get(key)
                        if row is not None:
                            row.set_state(state)
                    self._pending_monitor_advanced_state = None
                    _apply_filter()
            _apply_filter()
            return rows

        if hasattr(self.adv_rows, "register_factory"):
            self.adv_rows.register_factory(tab_key, _populate_rows)
        else:
            _populate_rows()
        return card

    def _refilter_advanced_flags(self, tab_key: str | None = None) -> None:
        """Re-apply advanced flag search/enabled filters after programmatic state changes."""
        callbacks = getattr(self, "_adv_filter_callbacks", {})
        if tab_key is not None:
            cb = callbacks.get(tab_key)
            if cb is not None:
                cb()
            return
        for cb in list(callbacks.values()):
            cb()
