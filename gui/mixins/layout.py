from collections.abc import Callable
from typing import Any, ClassVar

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QStackedWidget,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from gui.widgets import (
    BasePage,
    NavGroup,
    NavItem,
    StatusCard,
    SwitchButton,
)

_UPLOAD_TAB_KEYS = (
    "upload-folder",
    "upload-gp",
    "upload-icloud",
    "upload-picasa",
    "upload-immich",
)
_UPLOAD_TAB_TITLES = (
    "From Folder",
    "Google Takeout",
    "iCloud",
    "Picasa",
    "From Immich",
)
_UPLOAD_CRUMBS = (
    "upload \u00b7 from-folder",
    "upload \u00b7 from-google-photos",
    "upload \u00b7 from-icloud",
    "upload \u00b7 from-picasa",
    "upload \u00b7 from-immich",
)
_ARCHIVE_TAB_KEYS = (
    "archive-folder",
    "archive-gp",
    "archive-icloud",
    "archive-picasa",
    "archive-immich",
)
_ARCHIVE_TAB_TITLES = (
    "From Folder",
    "Google Takeout",
    "iCloud",
    "Picasa",
    "From Immich",
)
_ARCHIVE_CRUMBS = (
    "archive \u00b7 from-folder",
    "archive \u00b7 from-google-photos",
    "archive \u00b7 from-icloud",
    "archive \u00b7 from-picasa",
    "archive \u00b7 from-immich",
)


class _LazyTabDict(dict):
    """Dictionary whose per-tab entries are constructed on first access."""

    def __init__(self) -> None:
        super().__init__()
        self._factories: dict[str, Callable[[], Any]] = {}

    def register_factory(self, key: str, factory: Callable[[], Any]) -> None:
        self._factories[key] = factory

    def is_materialized(self, key: str) -> bool:
        return dict.__contains__(self, key)

    def materialized_keys(self) -> list[str]:
        return list(dict.keys(self))

    def materialized_items(self):
        return dict.items(self)

    def materialized_values(self):
        return dict.values(self)

    def _materialize(self, key: str) -> None:
        factory = self._factories.pop(key, None)
        if factory is not None and not dict.__contains__(self, key):
            val = factory()
            if val is not None and not dict.__contains__(self, key):
                dict.__setitem__(self, key, val)

    def __contains__(self, key: object) -> bool:
        return dict.__contains__(self, key) or (
            isinstance(key, str) and key in self._factories
        )

    def __getitem__(self, key: str):
        if not dict.__contains__(self, key):
            self._materialize(key)
        return super().__getitem__(key)

    def get(self, key: str, default=None):
        if not dict.__contains__(self, key):
            if key not in self._factories:
                return default
            self._materialize(key)
        return super().get(key, default)


def _create_tab_slot() -> tuple[QWidget, QVBoxLayout]:
    slot = QWidget()
    lay = QVBoxLayout(slot)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(0)
    return slot, lay


def _build_lazy_tab_widget(host, tab_key: str) -> QWidget:
    if tab_key == "upload-folder":
        from gui.tabs.upload.folder import build_upload_folder_tab

        w = build_upload_folder_tab(host)
        host.upload_folder_tab = w
        return w
    if tab_key == "upload-gp":
        from gui.tabs.upload.google_photos import build_upload_gp_tab

        w = build_upload_gp_tab(host)
        host.upload_gp_tab = w
        return w
    if tab_key == "upload-icloud":
        from gui.tabs.upload.icloud import build_upload_icloud_tab

        w = build_upload_icloud_tab(host)
        host.upload_icloud_tab = w
        return w
    if tab_key == "upload-picasa":
        from gui.tabs.upload.picasa import build_upload_picasa_tab

        w = build_upload_picasa_tab(host)
        host.upload_picasa_tab = w
        return w
    if tab_key == "upload-immich":
        from gui.tabs.upload.immich import build_upload_immich_tab

        w = build_upload_immich_tab(host)
        host.upload_immich_tab = w
        return w
    if tab_key == "archive-folder":
        from gui.tabs.archive.folder import build_archive_folder_tab

        w = build_archive_folder_tab(host)
        host.archive_folder_tab = w
        return w
    if tab_key == "archive-gp":
        from gui.tabs.archive.google_photos import build_archive_gp_tab

        w = build_archive_gp_tab(host)
        host.archive_gp_tab = w
        return w
    if tab_key == "archive-icloud":
        from gui.tabs.archive.icloud import build_archive_icloud_tab

        w = build_archive_icloud_tab(host)
        host.archive_icloud_tab = w
        return w
    if tab_key == "archive-picasa":
        from gui.tabs.archive.picasa import build_archive_picasa_tab

        w = build_archive_picasa_tab(host)
        host.archive_picasa_tab = w
        return w
    if tab_key == "archive-immich":
        from gui.tabs.archive.immich import build_archive_immich_tab

        w = build_archive_immich_tab(host)
        host.archive_immich_tab = w
        return w
    if tab_key == "stack":
        from gui.tabs.stack_tab import build_stack_tab

        w = build_stack_tab(host)
        host.stack_tab = w
        return w
    raise KeyError(f"Unknown lazy tab: {tab_key}")


class LayoutMixin:
    TAB_KEYS: ClassVar[list[str]] = [
        "config",
        "upload",
        "archive",
        "stack",
        "monitor",
    ]

    def _get_active_tab_key(self) -> str:
        idx = self.stacked_widget.currentIndex()
        if idx == 0:
            return "config"
        if idx == 1:
            u = self.upload_tabs.currentIndex() if hasattr(self, "upload_tabs") else 0
            return _UPLOAD_TAB_KEYS[min(u, len(_UPLOAD_TAB_KEYS) - 1)]
        if idx == 2:
            a = self.archive_tabs.currentIndex() if hasattr(self, "archive_tabs") else 0
            return _ARCHIVE_TAB_KEYS[min(a, len(_ARCHIVE_TAB_KEYS) - 1)]
        if idx == 3:
            return "stack"
        if idx == 4:
            return "monitor"
        return "config"

    def _connect_tab_signals(self, tab_key: str) -> None:
        connected = getattr(self, "_tab_signals_connected", None)
        if connected is None:
            connected = set()
            self._tab_signals_connected = connected
        if tab_key in connected:
            return
        if hasattr(self.inputs, "is_materialized") and not self.inputs.is_materialized(
            tab_key
        ):
            return
        tab_dict = dict.get(self.inputs, tab_key)
        if not tab_dict:
            return
        connected.add(tab_key)
        for widget in tab_dict.values():
            if isinstance(widget, QLineEdit):
                widget.textChanged.connect(
                    lambda _, w=widget: self._schedule_status_update()
                )
            elif isinstance(widget, QCheckBox):
                widget.toggled.connect(
                    lambda _, w=widget: self._schedule_status_update()
                )
            elif isinstance(widget, QComboBox):
                widget.currentIndexChanged.connect(
                    lambda _, w=widget: self._schedule_status_update()
                )
            elif isinstance(widget, QSpinBox):
                widget.valueChanged.connect(
                    lambda _, w=widget: self._schedule_status_update()
                )
            elif isinstance(widget, QPlainTextEdit):
                widget.textChanged.connect(
                    lambda w=widget: self._schedule_status_update()
                )

    def _register_lazy_tab(self, tab_key: str, slot_layout: QVBoxLayout) -> None:
        def _build():
            real_tab = _build_lazy_tab_widget(self, tab_key)
            slot_layout.addWidget(real_tab)
            self._connect_tab_signals(tab_key)
            if tab_key in ("archive-immich", "stack") and hasattr(
                self.inputs, "is_materialized"
            ):
                tab_dict = dict.get(self.inputs, tab_key)
                if tab_dict and "target-server" in tab_dict:
                    srv_edit = dict.get(self.inputs, "config", {}).get("server")
                    srv = srv_edit.text().strip() if srv_edit else ""
                    tab_dict["target-server"].setText(srv if srv else "Not Configured")
            return dict.get(self.inputs, tab_key, {})

        if hasattr(self.inputs, "register_factory"):
            self.inputs.register_factory(tab_key, _build)
        if hasattr(self.adv_rows, "register_factory"):
            # Accessing adv_rows[tab_key] builds the tab first (which replaces
            # the adv_rows factory with the row-populating factory) and then
            # invokes the row-populating factory.
            def _ensure_tab_then_adv():
                self._ensure_tab_built(tab_key)
                return self.adv_rows.get(tab_key, {})

            self.adv_rows.register_factory(tab_key, _ensure_tab_then_adv)

    def _ensure_tab_built(self, tab_key: str) -> None:
        if hasattr(self.inputs, "is_materialized"):
            if not self.inputs.is_materialized(tab_key) and tab_key in self.inputs:
                _ = self.inputs[tab_key]
        if getattr(self, "is_advanced", False):
            self._ensure_advanced_built(tab_key)

    def _ensure_advanced_built(self, tab_key: str) -> None:
        if tab_key == "config":
            return
        if hasattr(self.adv_rows, "is_materialized"):
            if not self.adv_rows.is_materialized(tab_key) and tab_key in self.adv_rows:
                _ = self.adv_rows[tab_key]

    def _build_upload_page(self):
        page = BasePage()
        self.upload_tabs = QTabWidget()
        self.upload_tabs.setDocumentMode(True)

        for key, title in zip(_UPLOAD_TAB_KEYS, _UPLOAD_TAB_TITLES, strict=True):
            slot, slot_layout = _create_tab_slot()
            self.upload_tabs.addTab(slot, title)
            self._register_lazy_tab(key, slot_layout)

        page.addWidget(self.upload_tabs)
        self.upload_tabs.currentChanged.connect(self._on_upload_tab_changed)
        return page

    def _on_upload_tab_changed(self, index: int):
        idx = min(index, len(_UPLOAD_TAB_KEYS) - 1)
        self._ensure_tab_built(_UPLOAD_TAB_KEYS[idx])
        self.update_header_crumb(_UPLOAD_CRUMBS[idx])
        self.update_status()

    def _build_archive_page(self):
        page = BasePage()
        self.archive_tabs = QTabWidget()
        self.archive_tabs.setDocumentMode(True)

        for key, title in zip(_ARCHIVE_TAB_KEYS, _ARCHIVE_TAB_TITLES, strict=True):
            slot, slot_layout = _create_tab_slot()
            self.archive_tabs.addTab(slot, title)
            self._register_lazy_tab(key, slot_layout)

        page.addWidget(self.archive_tabs)
        self.archive_tabs.currentChanged.connect(self._on_archive_tab_changed)
        return page

    def _on_archive_tab_changed(self, index: int):
        idx = min(index, len(_ARCHIVE_TAB_KEYS) - 1)
        self._ensure_tab_built(_ARCHIVE_TAB_KEYS[idx])
        self.update_header_crumb(_ARCHIVE_CRUMBS[idx])
        self.update_status()

    def _build_stack_page_slot(self) -> QWidget:
        slot, slot_layout = _create_tab_slot()
        self._register_lazy_tab("stack", slot_layout)
        return slot

    def _build_monitor_page_slot(self) -> QWidget:
        slot, slot_layout = _create_tab_slot()
        self._monitor_slot_layout = slot_layout
        self._monitor_tab_built = False
        return slot

    def _is_monitor_tab_built(self) -> bool:
        return bool(getattr(self, "_monitor_tab_built", False))

    def _ensure_monitor_tab_built(self) -> None:
        if self._is_monitor_tab_built():
            return
        from gui.tabs.monitor_tab import build_monitor_tab

        self._monitor_tab_built = True
        widget = build_monitor_tab(self)
        slot_layout = getattr(self, "_monitor_slot_layout", None)
        if slot_layout is not None:
            slot_layout.addWidget(widget)
        if hasattr(self, "_connect_monitor_tab_signals"):
            self._connect_monitor_tab_signals()
        pending_cfg = getattr(self, "_pending_monitor_config", None) or getattr(
            self, "monitor_config", None
        )
        if pending_cfg is not None and hasattr(
            self, "_apply_monitor_config_to_widgets"
        ):
            self._apply_monitor_config_to_widgets(pending_cfg)
        if hasattr(self, "_refresh_watcher_status"):
            self._refresh_watcher_status()
        if getattr(self, "_applied_theme", None) is not None:
            if hasattr(self, "activity_feed") and hasattr(
                self.activity_feed, "refresh_theme"
            ):
                self.activity_feed.refresh_theme()
            if hasattr(self, "progress_card") and hasattr(
                self.progress_card, "refresh_theme"
            ):
                self.progress_card.refresh_theme()

    def _on_main_tab_changed(self, index: int) -> None:
        if index == 4:
            self._ensure_monitor_tab_built()
            self.update_status()
            return
        tab_key = self._get_active_tab_key()
        self._ensure_tab_built(tab_key)
        self.update_status()

    def _build_sidebar(self):
        sidebar = QFrame()
        sidebar.setObjectName("Sidebar")
        sidebar.setFixedWidth(260)
        sidebar_layout = QVBoxLayout(sidebar)
        sidebar_layout.setContentsMargins(12, 16, 12, 16)

        self.btn_config = NavItem("Configuration", None)
        self.btn_config.icon_name = "settings"
        self.btn_config.setChecked(True)
        self.btn_config.clicked.connect(
            lambda: self.switch_tab(0, "configuration", self.btn_config)
        )
        sidebar_layout.addWidget(NavGroup("", [self.btn_config]))

        self.btn_upload = NavItem("Upload", None)
        self.btn_upload.icon_name = "upload"
        self.btn_upload.clicked.connect(
            lambda: self.switch_tab(1, "upload", self.btn_upload)
        )
        sidebar_layout.addWidget(NavGroup("UPLOAD", [self.btn_upload]))

        self.btn_archive = NavItem("Archive", None)
        self.btn_archive.icon_name = "archive"
        self.btn_archive.clicked.connect(
            lambda: self.switch_tab(2, "archive", self.btn_archive)
        )
        sidebar_layout.addWidget(NavGroup("ARCHIVE", [self.btn_archive]))

        self.btn_stack = NavItem("Stack Assets", None)
        self.btn_stack.icon_name = "layers"
        self.btn_stack.clicked.connect(
            lambda: self.switch_tab(3, "stack", self.btn_stack)
        )
        sidebar_layout.addWidget(NavGroup("ORGANIZE", [self.btn_stack]))

        self.btn_monitor = NavItem("Monitor", None)
        self.btn_monitor.icon_name = "sync"
        self.btn_monitor.clicked.connect(
            lambda: self.switch_tab(4, "monitor", self.btn_monitor)
        )
        sidebar_layout.addWidget(NavGroup("BACKUP", [self.btn_monitor]))

        sidebar_layout.addStretch()

        self.status_card = StatusCard()
        sidebar_layout.addWidget(self.status_card)

        self.main_layout.addWidget(sidebar)

    def _build_content_area(self):
        content_frame = QFrame()
        content_layout = QVBoxLayout(content_frame)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(0)

        header = QFrame()
        header.setObjectName("HeaderFrame")
        header.setFixedHeight(60)
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(24, 0, 24, 0)

        title_box = QVBoxLayout()
        self.lbl_app_name = QLabel("Immich Go GUI")
        self.lbl_app_name.setObjectName("AppName")
        self.lbl_crumb = QLabel("configuration")
        self.lbl_crumb.setObjectName("Crumb")
        title_box.addWidget(self.lbl_app_name)
        title_box.addWidget(self.lbl_crumb)
        header_layout.addLayout(title_box)
        header_layout.addStretch()

        adv_box = QHBoxLayout()
        self.lbl_mode = QLabel("Simple")
        self.lbl_mode.setObjectName("ModeLabel")
        self.lbl_mode.setToolTip(
            "Simple mode hides advanced options and excludes them from the generated command."
        )
        adv_box.addWidget(self.lbl_mode)
        self.switch_advanced = SwitchButton()
        self.switch_advanced.setToolTip(
            "Simple mode hides advanced options and excludes them from the generated command."
        )
        self.switch_advanced.toggled.connect(self.toggle_advanced)
        adv_box.addWidget(self.switch_advanced)
        header_layout.addLayout(adv_box)

        content_layout.addWidget(header)

        self.stacked_widget = QStackedWidget()
        content_layout.addWidget(self.stacked_widget)

        self.footer = QFrame()
        self.footer.setObjectName("FooterFrame")
        self.footer.setFixedHeight(70)
        footer_layout = QHBoxLayout(self.footer)
        footer_layout.setContentsMargins(24, 0, 24, 0)

        self.lbl_running_warning = QLabel(
            "\u26a0\ufe0f Immich-Go is currently running in a terminal. "
            "Close the terminal to run another command."
        )
        self.lbl_running_warning.setObjectName("RunningWarning")
        self.lbl_running_warning.setStyleSheet("color: #EAB308; font-weight: 500;")
        self.lbl_running_warning.setVisible(False)
        footer_layout.addWidget(self.lbl_running_warning)
        footer_layout.addStretch()

        self.btn_dry_run = QPushButton("Preview (Dry Run)")
        self.btn_dry_run.setObjectName("BtnPreview")
        self.btn_dry_run.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_dry_run.clicked.connect(lambda: self.show_confirm_dialog(True))
        footer_layout.addWidget(self.btn_dry_run)

        self.btn_run = QPushButton("Run Command")
        self.btn_run.setObjectName("BtnRun")
        self.btn_run.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_run.clicked.connect(lambda: self.show_confirm_dialog(False))
        footer_layout.addWidget(self.btn_run)

        content_layout.addWidget(self.footer)
        self.main_layout.addWidget(content_frame)

    def toggle_advanced(self, checked):
        self.is_advanced = checked
        if hasattr(self, "app_config"):
            self.app_config.advanced_mode = checked
        if hasattr(self, "switch_advanced"):
            self.switch_advanced.blockSignals(True)
            self.switch_advanced.setChecked(checked)
            self.switch_advanced.blockSignals(False)
        if hasattr(self, "btn_mode"):
            self.btn_mode.blockSignals(True)
            self.btn_mode.setChecked(checked)
            self.btn_mode.blockSignals(False)
        if hasattr(self, "lbl_mode"):
            self.lbl_mode.setText("Advanced" if checked else "Simple")
        for w in getattr(self, "adv_frames", []):
            w.setVisible(checked)
        if checked:
            self._ensure_advanced_built(self._get_active_tab_key())

    def switch_tab(self, index, crumb, btn):
        self.stacked_widget.setCurrentIndex(index)
        if index == 1 and hasattr(self, "upload_tabs"):
            u = self.upload_tabs.currentIndex()
            crumb = _UPLOAD_CRUMBS[min(u, len(_UPLOAD_CRUMBS) - 1)]
        elif index == 2 and hasattr(self, "archive_tabs"):
            a = self.archive_tabs.currentIndex()
            crumb = _ARCHIVE_CRUMBS[min(a, len(_ARCHIVE_CRUMBS) - 1)]
        elif index == 4:
            crumb = "monitor"
        self.update_header_crumb(crumb)
        for w in (
            self.btn_config,
            self.btn_upload,
            self.btn_archive,
            self.btn_stack,
            self.btn_monitor,
        ):
            w.setChecked(False)
        btn.setChecked(True)
        self.footer.setVisible(index not in (0, 4))
        tab_key = self._get_active_tab_key()
        self._ensure_tab_built(tab_key)
        if (
            hasattr(self.inputs, "is_materialized")
            and self.inputs.is_materialized(tab_key)
            and "target-server" in self.inputs[tab_key]
        ):
            srv_edit = self.inputs.get("config", {}).get("server")
            srv = srv_edit.text() if srv_edit else ""
            self.inputs[tab_key]["target-server"].setText(
                srv if srv else "Not Configured"
            )

    def update_header_crumb(self, text):
        self.lbl_crumb.setText(text)
