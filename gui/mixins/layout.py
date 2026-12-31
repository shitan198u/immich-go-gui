from collections.abc import Callable
from importlib import import_module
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
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from core.profile_manager import active_profile_name
from gui.widgets import (
    ElidingLabel,
    NavItem,
    StatusCard,
    SwitchButton,
)

_UPLOAD_TABS: tuple[tuple[str, str, str], ...] = (
    ("upload-folder", "From Folder", "upload \u00b7 from-folder"),
    ("upload-gp", "Google Takeout", "upload \u00b7 from-google-photos"),
    ("upload-icloud", "iCloud", "upload \u00b7 from-icloud"),
    ("upload-picasa", "Picasa", "upload \u00b7 from-picasa"),
    ("upload-immich", "From Immich", "upload \u00b7 from-immich"),
)
_ARCHIVE_TABS: tuple[tuple[str, str, str], ...] = (
    ("archive-folder", "From Folder", "archive \u00b7 from-folder"),
    ("archive-gp", "Google Takeout", "archive \u00b7 from-google-photos"),
    ("archive-icloud", "iCloud", "archive \u00b7 from-icloud"),
    ("archive-picasa", "Picasa", "archive \u00b7 from-picasa"),
    ("archive-immich", "From Immich", "archive \u00b7 from-immich"),
)

_LAZY_TAB_SPECS: dict[str, tuple[str, str, str]] = {
    "upload-folder": (
        "gui.tabs.upload.folder",
        "build_upload_folder_tab",
        "upload_folder_tab",
    ),
    "upload-gp": (
        "gui.tabs.upload.google_photos",
        "build_upload_gp_tab",
        "upload_gp_tab",
    ),
    "upload-icloud": (
        "gui.tabs.upload.icloud",
        "build_upload_icloud_tab",
        "upload_icloud_tab",
    ),
    "upload-picasa": (
        "gui.tabs.upload.picasa",
        "build_upload_picasa_tab",
        "upload_picasa_tab",
    ),
    "upload-immich": (
        "gui.tabs.upload.immich",
        "build_upload_immich_tab",
        "upload_immich_tab",
    ),
    "archive-folder": (
        "gui.tabs.archive.folder",
        "build_archive_folder_tab",
        "archive_folder_tab",
    ),
    "archive-gp": (
        "gui.tabs.archive.google_photos",
        "build_archive_gp_tab",
        "archive_gp_tab",
    ),
    "archive-icloud": (
        "gui.tabs.archive.icloud",
        "build_archive_icloud_tab",
        "archive_icloud_tab",
    ),
    "archive-picasa": (
        "gui.tabs.archive.picasa",
        "build_archive_picasa_tab",
        "archive_picasa_tab",
    ),
    "archive-immich": (
        "gui.tabs.archive.immich",
        "build_archive_immich_tab",
        "archive_immich_tab",
    ),
    "stack": ("gui.tabs.stack_tab", "build_stack_tab", "stack_tab"),
}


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
    spec = _LAZY_TAB_SPECS.get(tab_key)
    if spec is None:
        raise KeyError(f"Unknown lazy tab: {tab_key}")
    module_name, builder_name, host_attr = spec
    builder = getattr(import_module(module_name), builder_name)
    widget = builder(host)
    setattr(host, host_attr, widget)
    return widget


class LayoutMixin:
    TAB_KEYS: ClassVar[list[str]] = [
        "config",
        "upload",
        "archive",
        "stack",
        "monitor",
        "runs",
    ]

    def _get_active_tab_key(self) -> str:
        idx = self.stacked_widget.currentIndex()
        if idx == 0:
            return "config"
        if idx == 1:
            u = self.upload_tabs.currentIndex() if hasattr(self, "upload_tabs") else 0
            return _UPLOAD_TABS[min(u, len(_UPLOAD_TABS) - 1)][0]
        if idx == 2:
            a = self.archive_tabs.currentIndex() if hasattr(self, "archive_tabs") else 0
            return _ARCHIVE_TABS[min(a, len(_ARCHIVE_TABS) - 1)][0]
        if idx == 3:
            return "stack"
        if idx == 4:
            return "monitor"
        if idx == 5:
            return "runs"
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

    def _refresh_tab_focus_order(self, tab_key: str) -> None:
        roots = getattr(self, "_lazy_tab_roots", None)
        if not isinstance(roots, dict):
            return
        real_tab = roots.get(tab_key)
        if real_tab is None:
            return
        parent_tabs: QWidget | None = real_tab.parentWidget()
        while parent_tabs is not None and not isinstance(parent_tabs, QTabWidget):
            parent_tabs = parent_tabs.parentWidget()
        if not isinstance(parent_tabs, QTabWidget):
            return
        tab_bar = parent_tabs.tabBar()
        win = tab_bar.window()
        focusable = [
            w
            for w in real_tab.findChildren(QWidget)
            if w.focusPolicy() != Qt.FocusPolicy.NoFocus
            and w.objectName() != "qt_scrollarea_viewport"
            and (w.inherits("QPlainTextEdit") or not w.inherits("QAbstractScrollArea"))
            and w.window() is win
        ]
        if focusable:
            prev_w: QWidget = tab_bar
            for nxt_w in focusable:
                QWidget.setTabOrder(prev_w, nxt_w)
                prev_w = nxt_w

    def _register_lazy_tab(self, tab_key: str, slot_layout: QVBoxLayout) -> None:
        def _build():
            real_tab = _build_lazy_tab_widget(self, tab_key)
            slot_layout.addWidget(real_tab)
            roots = getattr(self, "_lazy_tab_roots", None)
            if not isinstance(roots, dict):
                roots = {}
                self._lazy_tab_roots = roots
            roots[tab_key] = real_tab
            self._refresh_tab_focus_order(tab_key)
            self._connect_tab_signals(tab_key)
            if tab_key in ("archive-immich", "stack") and hasattr(
                self, "_sync_target_server_labels"
            ):
                self._sync_target_server_labels((tab_key,))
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
        page = QWidget()
        page.setObjectName("SubTabPage")
        lay = QVBoxLayout(page)
        lay.setContentsMargins(24, 16, 24, 0)
        lay.setSpacing(0)

        self.upload_tabs = QTabWidget()
        self.upload_tabs.setDocumentMode(True)
        self.upload_tabs.tabBar().setDrawBase(False)

        for key, title, _crumb in _UPLOAD_TABS:
            slot, slot_layout = _create_tab_slot()
            self.upload_tabs.addTab(slot, title)
            self._register_lazy_tab(key, slot_layout)

        lay.addWidget(self.upload_tabs)
        self.upload_tabs.currentChanged.connect(self._on_upload_tab_changed)
        return page

    def _on_upload_tab_changed(self, index: int):
        tab_key, _title, crumb = _UPLOAD_TABS[min(index, len(_UPLOAD_TABS) - 1)]
        self._ensure_tab_built(tab_key)
        self.update_header_crumb(crumb)
        self.update_status()

    def _build_archive_page(self):
        page = QWidget()
        page.setObjectName("SubTabPage")
        lay = QVBoxLayout(page)
        lay.setContentsMargins(24, 16, 24, 0)
        lay.setSpacing(0)

        self.archive_tabs = QTabWidget()
        self.archive_tabs.setDocumentMode(True)
        self.archive_tabs.tabBar().setDrawBase(False)

        for key, title, _crumb in _ARCHIVE_TABS:
            slot, slot_layout = _create_tab_slot()
            self.archive_tabs.addTab(slot, title)
            self._register_lazy_tab(key, slot_layout)

        lay.addWidget(self.archive_tabs)
        self.archive_tabs.currentChanged.connect(self._on_archive_tab_changed)
        return page

    def _on_archive_tab_changed(self, index: int):
        tab_key, _title, crumb = _ARCHIVE_TABS[min(index, len(_ARCHIVE_TABS) - 1)]
        self._ensure_tab_built(tab_key)
        self.update_header_crumb(crumb)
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
        if hasattr(self, "_sync_monitor_run_controls"):
            self._sync_monitor_run_controls()
        if getattr(self, "_applied_theme", None) is not None and hasattr(
            self, "_refresh_monitor_widgets_theme"
        ):
            self._refresh_monitor_widgets_theme()

    def _on_main_tab_changed(self, index: int) -> None:
        if index == 4:
            self._ensure_monitor_tab_built()
            self.update_status()
            return
        if index == 5:
            self.update_status()
            return
        tab_key = self._get_active_tab_key()
        self._ensure_tab_built(tab_key)
        self.update_status()

    def _build_sidebar(self):
        sidebar = QFrame()
        sidebar.setObjectName("Sidebar")
        sidebar.setFixedWidth(250)
        sidebar_layout = QVBoxLayout(sidebar)
        sidebar_layout.setContentsMargins(12, 14, 12, 14)
        sidebar_layout.setSpacing(6)

        self.btn_profile_pill = QPushButton()
        self.btn_profile_pill.setObjectName("ProfilePill")
        self.btn_profile_pill.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_profile_pill.setToolTip("Switch or manage configuration profiles")
        self.btn_profile_pill.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self.btn_profile_pill.clicked.connect(self._open_profiles_popup)

        pill_layout = QHBoxLayout(self.btn_profile_pill)
        pill_layout.setContentsMargins(10, 8, 10, 8)
        pill_layout.setSpacing(10)

        self.profile_icon_label = QLabel()
        self.profile_icon_label.setFixedSize(18, 18)
        self.profile_icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.profile_icon_label.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
        )
        pill_layout.addWidget(self.profile_icon_label)

        pill_text_col = QVBoxLayout()
        pill_text_col.setContentsMargins(0, 0, 0, 0)
        pill_text_col.setSpacing(1)

        pill_caption = QLabel("PROFILE")
        pill_caption.setObjectName("ProfileCaption")
        pill_caption.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        pill_text_col.addWidget(pill_caption)

        self.profile_name_label = QLabel(active_profile_name())
        self.profile_name_label.setObjectName("ProfileName")
        self.profile_name_label.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
        )
        pill_text_col.addWidget(self.profile_name_label)

        pill_layout.addLayout(pill_text_col, 1)

        self.profile_chevron_label = QLabel()
        self.profile_chevron_label.setFixedSize(14, 14)
        self.profile_chevron_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.profile_chevron_label.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
        )
        pill_layout.addWidget(self.profile_chevron_label)

        sidebar_layout.addWidget(self.btn_profile_pill)
        sidebar_layout.addSpacing(8)

        self.btn_config = NavItem("Configuration", None)
        self.btn_config.icon_name = "settings"
        self.btn_config.setChecked(True)
        self.btn_config.clicked.connect(
            lambda: self.switch_tab(0, "configuration", self.btn_config)
        )
        sidebar_layout.addWidget(self.btn_config)

        divider = QFrame()
        divider.setObjectName("SidebarDivider")
        sidebar_layout.addWidget(divider)

        self.btn_upload = NavItem("Upload", None)
        self.btn_upload.icon_name = "upload"
        self.btn_upload.clicked.connect(
            lambda: self.switch_tab(1, "upload", self.btn_upload)
        )
        sidebar_layout.addWidget(self.btn_upload)

        self.btn_archive = NavItem("Archive", None)
        self.btn_archive.icon_name = "archive"
        self.btn_archive.clicked.connect(
            lambda: self.switch_tab(2, "archive", self.btn_archive)
        )
        sidebar_layout.addWidget(self.btn_archive)

        self.btn_stack = NavItem("Stack Assets", None)
        self.btn_stack.icon_name = "layers"
        self.btn_stack.clicked.connect(
            lambda: self.switch_tab(3, "stack", self.btn_stack)
        )
        sidebar_layout.addWidget(self.btn_stack)

        self.btn_monitor = NavItem("Monitor", None)
        self.btn_monitor.icon_name = "sync"
        self.btn_monitor.clicked.connect(
            lambda: self.switch_tab(4, "monitor", self.btn_monitor)
        )
        sidebar_layout.addWidget(self.btn_monitor)

        self.btn_runs = NavItem("Runs", None)
        self.btn_runs.icon_name = "terminal"
        self.btn_runs.clicked.connect(lambda: self.switch_tab(5, "runs", self.btn_runs))
        sidebar_layout.addWidget(self.btn_runs)

        sidebar_layout.addStretch()

        sidebar_divider = QFrame()
        sidebar_divider.setObjectName("SidebarDivider")
        sidebar_divider.setFrameShape(QFrame.Shape.HLine)
        sidebar_divider.setFixedHeight(1)
        sidebar_layout.addWidget(sidebar_divider)
        sidebar_layout.addSpacing(8)

        mode_card = QFrame()
        mode_card.setObjectName("ModeCard")
        mode_card.setToolTip(
            "Simple mode hides advanced options and excludes them from the generated command."
        )
        mode_layout = QHBoxLayout(mode_card)
        mode_layout.setContentsMargins(10, 8, 10, 8)
        mode_layout.setSpacing(10)

        mode_text_col = QVBoxLayout()
        mode_text_col.setContentsMargins(0, 0, 0, 0)
        mode_text_col.setSpacing(1)

        mode_caption = QLabel("MODE")
        mode_caption.setObjectName("ModeCaption")
        mode_text_col.addWidget(mode_caption)

        self.lbl_mode = QLabel("Simple")
        self.lbl_mode.setObjectName("ModeLabel")
        mode_text_col.addWidget(self.lbl_mode)

        mode_layout.addLayout(mode_text_col, 1)

        self.switch_advanced = SwitchButton()
        self.switch_advanced.setToolTip(
            "Simple mode hides advanced options and excludes them from the generated command."
        )
        self.switch_advanced.toggled.connect(self.toggle_advanced)
        mode_layout.addWidget(self.switch_advanced)

        sidebar_layout.addWidget(mode_card)
        sidebar_layout.addSpacing(8)

        self.status_card = StatusCard()
        sidebar_layout.addWidget(self.status_card)

        self.main_layout.addWidget(sidebar)

    def _open_profiles_popup(self):
        if hasattr(self, "profiles_menu") and hasattr(self, "btn_profile_pill"):
            self.profiles_menu.setMinimumWidth(self.btn_profile_pill.width())
            pos = self.btn_profile_pill.mapToGlobal(
                self.btn_profile_pill.rect().bottomLeft()
            )
            self.profiles_menu.popup(pos)

    def _build_content_area(self):
        content_frame = QFrame()
        content_layout = QVBoxLayout(content_frame)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(0)

        header = QFrame()
        header.setObjectName("HeaderFrame")
        header.setFixedHeight(64)
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(24, 8, 24, 6)

        title_box = QVBoxLayout()
        title_box.setContentsMargins(0, 0, 0, 0)
        title_box.setSpacing(1)
        self.lbl_app_name = QLabel("Configuration")
        self.lbl_app_name.setObjectName("AppName")
        self.lbl_crumb = QLabel("Configuration")
        self.lbl_crumb.setObjectName("Crumb")
        title_box.addWidget(self.lbl_app_name)
        title_box.addWidget(self.lbl_crumb)
        header_layout.addLayout(title_box)
        header_layout.addStretch()

        adv_box = QHBoxLayout()
        adv_box.setSpacing(8)
        self.btn_active_adv = QPushButton("")
        self.btn_active_adv.setObjectName("ActiveAdvBadge")
        self.btn_active_adv.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_active_adv.setVisible(False)
        self.btn_active_adv.setToolTip("Click to view or edit enabled advanced flags")
        self.btn_active_adv.clicked.connect(lambda: self.toggle_advanced(True))
        adv_box.addWidget(self.btn_active_adv)
        header_layout.addLayout(adv_box)

        content_layout.addWidget(header)

        self.stacked_widget = QStackedWidget()
        content_layout.addWidget(self.stacked_widget)

        self.footer = QFrame()
        self.footer.setObjectName("FooterFrame")
        self.footer.setFixedHeight(68)
        footer_layout = QHBoxLayout(self.footer)
        footer_layout.setContentsMargins(24, 0, 24, 0)
        footer_layout.setSpacing(10)

        self.lbl_running_warning = QLabel(
            "Immich-Go is currently running in the Runs view."
        )
        self.lbl_running_warning.setObjectName("RunningWarning")
        self.lbl_running_warning.setStyleSheet("color: #EAB308; font-weight: 500;")
        self.lbl_running_warning.setVisible(False)
        footer_layout.addWidget(self.lbl_running_warning)

        self.btn_view_run = QPushButton("View Active Run →")
        self.btn_view_run.setObjectName("BtnFixConfig")
        self.btn_view_run.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_view_run.setVisible(False)
        self.btn_view_run.clicked.connect(
            lambda: self.switch_tab(5, "runs", self.btn_runs)
        )
        footer_layout.addWidget(self.btn_view_run)

        self.lbl_footer_status = ElidingLabel("", Qt.TextElideMode.ElideRight)
        self.lbl_footer_status.setObjectName("FooterReadiness")
        self.lbl_footer_status.setMinimumWidth(0)
        self.lbl_footer_status.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        footer_layout.addWidget(self.lbl_footer_status, 1)

        self.btn_fix_config = QPushButton("Open Configuration →")
        self.btn_fix_config.setObjectName("BtnFixConfig")
        self.btn_fix_config.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_fix_config.setVisible(False)
        self.btn_fix_config.clicked.connect(self._open_config_from_footer)
        footer_layout.addWidget(self.btn_fix_config)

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
        if hasattr(self, "lbl_mode"):
            self.lbl_mode.setText("Advanced" if checked else "Simple")
        for w in getattr(self, "adv_frames", []):
            w.setVisible(checked)
        if checked:
            self._ensure_advanced_built(self._get_active_tab_key())
        if hasattr(self, "btn_run") and hasattr(self, "update_status"):
            self.update_status()

    _SECTION_ROUTES: ClassVar[dict[str, tuple[int, str, str]]] = {
        "configuration": (0, "Configuration", "btn_config"),
        "upload": (1, "upload \u00b7 from-folder", "btn_upload"),
        "archive": (2, "archive \u00b7 from-folder", "btn_archive"),
        "stack": (3, "Stack Assets", "btn_stack"),
        "monitor": (4, "Monitor", "btn_monitor"),
        "runs": (5, "Runs", "btn_runs"),
    }

    def switch_to_section(self, section: str) -> bool:
        """Navigate to a named sidebar section via ``switch_tab``."""
        route = self._SECTION_ROUTES.get(section)
        if route is None or not hasattr(self, "switch_tab"):
            return False
        index, crumb, btn_attr = route
        btn = getattr(self, btn_attr, None)
        if btn is None:
            return False
        self.switch_tab(index, crumb, btn)
        return True

    def switch_tab(self, index, crumb, btn):
        self.stacked_widget.setCurrentIndex(index)
        if index == 0:
            crumb = "Configuration"
        elif index == 1 and hasattr(self, "upload_tabs"):
            u = self.upload_tabs.currentIndex()
            crumb = _UPLOAD_TABS[min(u, len(_UPLOAD_TABS) - 1)][2]
        elif index == 2 and hasattr(self, "archive_tabs"):
            a = self.archive_tabs.currentIndex()
            crumb = _ARCHIVE_TABS[min(a, len(_ARCHIVE_TABS) - 1)][2]
        elif index == 3:
            crumb = "Stack Assets"
        elif index == 4:
            crumb = "Monitor"
        elif index == 5:
            crumb = "Runs"
        self.update_header_crumb(crumb)
        for w in (
            self.btn_config,
            self.btn_upload,
            self.btn_archive,
            self.btn_stack,
            self.btn_monitor,
            self.btn_runs,
        ):
            w.setChecked(False)
        btn.setChecked(True)
        self.footer.setVisible(index not in (0, 4, 5))
        if index == 5:
            return
        tab_key = self._get_active_tab_key()
        self._ensure_tab_built(tab_key)
        if hasattr(self, "_sync_target_server_labels"):
            self._sync_target_server_labels((tab_key,))

    def _open_config_from_footer(self):
        self.switch_tab(0, "Configuration", self.btn_config)
        if hasattr(self, "config_tabs"):
            target_idx = getattr(self, "_footer_config_tab_index", 0)
            self.config_tabs.setCurrentIndex(target_idx)

    def update_header_crumb(self, text):
        self.lbl_crumb.setText(text)
        if not hasattr(self, "lbl_app_name"):
            return
        key = str(text).strip().lower()
        if key == "configuration":
            title = "Configuration"
        elif key.startswith("upload"):
            title = "Upload Media"
        elif key.startswith("archive"):
            title = "Archive Media"
        elif key in ("stack", "stack assets"):
            title = "Stack Assets"
        elif key == "monitor":
            title = "Backup Monitor"
        elif key == "runs":
            title = "Runs"
        else:
            title = "Immich Go GUI"
        self.lbl_app_name.setText(title)
