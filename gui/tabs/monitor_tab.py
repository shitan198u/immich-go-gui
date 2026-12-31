"""Monitor tab — folder watching, scheduling, and backup controls.

Provides the full UI for the backup monitoring system: watched folder list,
schedule configuration, file watcher status, manual controls, and activity feed.
"""

import sys
from typing import ClassVar

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from gui.widgets import BasePage, Card, FormSection, spin_with_unit_label
from gui.widgets.activity_feed import ActivityFeed, ProgressCard

# (config value, display label) pairs for the network policy combo.
# Defined once so load/save never match on display text.
NETWORK_POLICY_OPTIONS = [
    ("always", "Always (any network)"),
    ("no_metered", "No Metered Connections (Limited OS Support)"),
    ("ssid_only", "Allowed SSIDs Only"),
]

TRAY_ICON_STYLE_OPTIONS = [
    ("Colorful (Default)", "colorful"),
    ("Monochrome - Auto (System)", "monochrome-system"),
    ("Monochrome - Light Taskbar", "monochrome-light"),
    ("Monochrome - Dark Taskbar", "monochrome-dark"),
]


class FolderListWidget(QFrame):
    """Widget for managing the list of watched folders."""

    folder_added = Signal(str)
    folder_removed = Signal(str)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("FolderListWidget")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        # Add folder row
        add_row = QHBoxLayout()
        add_row.setSpacing(8)
        self._folder_input = QLineEdit()
        self._folder_input.setPlaceholderText(
            "C:\\Users\\You\\Pictures or /home/you/photos"
        )
        add_row.addWidget(self._folder_input, 1)

        self._btn_browse = QPushButton("Browse…")
        self._btn_browse.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_browse.clicked.connect(self._browse_folder)
        add_row.addWidget(self._btn_browse)

        self._btn_add = QPushButton("Add Folder")
        self._btn_add.setObjectName("BtnPreview")
        self._btn_add.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_add.clicked.connect(self._add_current)
        add_row.addWidget(self._btn_add)
        layout.addLayout(add_row)

        # Empty state + Folder list
        self._empty_label = QLabel(
            "No folders watched yet. Browse or paste a folder path above and click Add Folder."
        )
        self._empty_label.setObjectName("WatchedEmptyHint")
        self._empty_label.setWordWrap(True)
        self._empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._empty_label)

        self._list = QListWidget()
        self._list.setObjectName("WatchedFolderList")
        self._list.setMinimumHeight(110)
        self._list.setMaximumHeight(180)
        self._list.itemSelectionChanged.connect(self._sync_list_ui)
        layout.addWidget(self._list)

        # Remove button
        btn_row = QHBoxLayout()
        self._btn_remove = QPushButton("Remove Selected")
        self._btn_remove.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_remove.clicked.connect(self._remove_selected)
        btn_row.addWidget(self._btn_remove)
        btn_row.addStretch()
        layout.addLayout(btn_row)
        self._sync_list_ui()

    def _sync_list_ui(self) -> None:
        has_items = self._list.count() > 0
        self._list.setVisible(has_items)
        self._empty_label.setVisible(not has_items)
        self._btn_remove.setEnabled(bool(self._list.selectedItems()))

    def _browse_folder(self) -> None:
        """Open folder browser dialog."""
        from PySide6.QtWidgets import QFileDialog

        folder = QFileDialog.getExistingDirectory(self, "Select Folder to Watch")
        if folder:
            self._folder_input.setText(folder)

    def _add_current(self) -> None:
        """Add the current input path to the watched list."""
        from pathlib import Path

        from PySide6.QtWidgets import QMessageBox

        path = self._folder_input.text().strip()
        if not path:
            return

        if not Path(path).is_dir():
            QMessageBox.warning(
                self,
                "Folder Not Found",
                f"The folder does not exist:\n{path}",
            )
            return

        # Check not duplicate
        for i in range(self._list.count()):
            if self._list.item(i).text() == path:
                return

        item = QListWidgetItem(path)
        self._list.addItem(item)
        self._folder_input.clear()
        self._sync_list_ui()
        self.folder_added.emit(path)

    def _remove_selected(self) -> None:
        """Remove selected folders from the list."""
        selected = self._list.selectedItems()
        removed_paths: list[str] = []
        for item in selected:
            removed_paths.append(item.text())
            row = self._list.row(item)
            if row >= 0:
                self._list.takeItem(row)
        self._sync_list_ui()
        for path in removed_paths:
            self.folder_removed.emit(path)

    def set_folders(self, folders: list[str]) -> None:
        """Replace all folders in the list."""
        self._list.clear()
        for f in folders:
            self._list.addItem(QListWidgetItem(f))
        self._sync_list_ui()

    def get_folders(self) -> list[str]:
        """Get all folders currently in the list."""
        return [self._list.item(i).text() for i in range(self._list.count())]

    def pending_text(self) -> str:
        """Path typed into the input box but not yet added to the list."""
        return self._folder_input.text().strip()


class ScheduleGroup(QWidget):
    """Schedule configuration for weekly and monthly full scans."""

    schedule_changed = Signal()

    DAYS_OF_WEEK: ClassVar[list[str]] = [
        "Monday",
        "Tuesday",
        "Wednesday",
        "Thursday",
        "Friday",
        "Saturday",
        "Sunday",
    ]

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)

        # Weekly
        weekly_lbl = QLabel("WEEKLY INCREMENTAL SCAN")
        weekly_lbl.setObjectName("SectionLabel")
        layout.addWidget(weekly_lbl)

        weekly_row = QHBoxLayout()
        weekly_row.setSpacing(10)

        self._weekly_enabled = QCheckBox("Enabled")
        self._weekly_enabled.setChecked(True)
        self._weekly_enabled.toggled.connect(lambda: self.schedule_changed.emit())
        weekly_row.addWidget(self._weekly_enabled)

        weekly_row.addWidget(QLabel("Day:"))
        self._weekly_day = QComboBox()
        self._weekly_day.addItems(self.DAYS_OF_WEEK)
        self._weekly_day.setCurrentIndex(6)  # Sunday
        self._weekly_day.currentIndexChanged.connect(
            lambda: self.schedule_changed.emit()
        )
        weekly_row.addWidget(self._weekly_day)

        weekly_row.addWidget(QLabel("Hour:"))
        self._weekly_hour = QSpinBox()
        self._weekly_hour.setRange(0, 23)
        self._weekly_hour.setValue(3)
        self._weekly_hour.valueChanged.connect(lambda: self.schedule_changed.emit())
        weekly_row.addWidget(self._weekly_hour)

        weekly_row.addWidget(QLabel("Min:"))
        self._weekly_minute = QSpinBox()
        self._weekly_minute.setRange(0, 59)
        self._weekly_minute.setValue(0)
        self._weekly_minute.valueChanged.connect(lambda: self.schedule_changed.emit())
        weekly_row.addWidget(self._weekly_minute)
        weekly_row.addStretch()
        layout.addLayout(weekly_row)

        # Monthly
        monthly_lbl = QLabel("MONTHLY FULL RESCAN")
        monthly_lbl.setObjectName("SectionLabel")
        layout.addWidget(monthly_lbl)

        monthly_row = QHBoxLayout()
        monthly_row.setSpacing(10)

        self._monthly_enabled = QCheckBox("Enabled")
        self._monthly_enabled.setChecked(True)
        self._monthly_enabled.toggled.connect(lambda: self.schedule_changed.emit())
        monthly_row.addWidget(self._monthly_enabled)

        monthly_row.addWidget(QLabel("Day:"))
        self._monthly_day = QSpinBox()
        self._monthly_day.setRange(1, 28)
        self._monthly_day.setValue(1)
        self._monthly_day.valueChanged.connect(lambda: self.schedule_changed.emit())
        monthly_row.addWidget(self._monthly_day)

        monthly_row.addWidget(QLabel("Hour:"))
        self._monthly_hour = QSpinBox()
        self._monthly_hour.setRange(0, 23)
        self._monthly_hour.setValue(4)
        self._monthly_hour.valueChanged.connect(lambda: self.schedule_changed.emit())
        monthly_row.addWidget(self._monthly_hour)

        monthly_row.addWidget(QLabel("Min:"))
        self._monthly_minute = QSpinBox()
        self._monthly_minute.setRange(0, 59)
        self._monthly_minute.setValue(0)
        self._monthly_minute.valueChanged.connect(lambda: self.schedule_changed.emit())
        monthly_row.addWidget(self._monthly_minute)
        monthly_row.addStretch()
        layout.addLayout(monthly_row)

    def get_values(self) -> dict:
        return {
            "weekly_enabled": self._weekly_enabled.isChecked(),
            "weekly_day": self._weekly_day.currentIndex(),
            "weekly_hour": self._weekly_hour.value(),
            "weekly_minute": self._weekly_minute.value(),
            "monthly_enabled": self._monthly_enabled.isChecked(),
            "monthly_day": self._monthly_day.value(),
            "monthly_hour": self._monthly_hour.value(),
            "monthly_minute": self._monthly_minute.value(),
        }

    def set_values(self, values: dict) -> None:
        if "weekly_enabled" in values:
            self._weekly_enabled.setChecked(values["weekly_enabled"])
        if "weekly_day" in values:
            self._weekly_day.setCurrentIndex(values["weekly_day"])
        if "weekly_hour" in values:
            self._weekly_hour.setValue(values["weekly_hour"])
        if "weekly_minute" in values:
            self._weekly_minute.setValue(values["weekly_minute"])
        if "monthly_enabled" in values:
            self._monthly_enabled.setChecked(values["monthly_enabled"])
        if "monthly_day" in values:
            self._monthly_day.setValue(values["monthly_day"])
        if "monthly_hour" in values:
            self._monthly_hour.setValue(values["monthly_hour"])
        if "monthly_minute" in values:
            self._monthly_minute.setValue(values["monthly_minute"])


class WatcherStatusWidget(QFrame):
    """Status display for the file watcher."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("WatcherStatus")

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        self._status_dot = QLabel("●")
        self._status_dot.setObjectName("WatcherStatusDot")
        self._status_dot.setFixedWidth(20)
        layout.addWidget(self._status_dot)

        self._status_text = QLabel("File watcher active — monitoring for changes")
        self._status_text.setObjectName("WatcherStatusText")
        layout.addWidget(self._status_text)
        layout.addStretch()
        self._status_dot.setProperty("state", "active")

    def _set_dot_state(self, state: str) -> None:
        """Update the dot's state property so the theme stylesheet applies."""
        self._status_dot.setProperty("state", state)
        style = self._status_dot.style()
        style.unpolish(self._status_dot)
        style.polish(self._status_dot)

    def set_active(self, folder_count: int, skipped_count: int = 0) -> None:
        self._set_dot_state("active")
        text = f"File watcher active — monitoring {folder_count} folder(s)"
        if skipped_count > 0:
            text += f" ({skipped_count} inaccessible/skipped)"
        self._status_text.setText(text)

    def set_inactive(self, reason: str = "") -> None:
        self._set_dot_state("inactive")
        self._status_text.setText(reason or "File watcher inactive")

    def set_error(self, message: str) -> None:
        self._set_dot_state("error")
        self._status_text.setText(message)


def build_monitor_tab(host) -> QWidget:
    """Build the Monitor tab with all sub-components using the shared Card design."""

    root = QWidget()
    root.setObjectName("MonitorTab")
    root_lay = QVBoxLayout(root)
    root_lay.setContentsMargins(24, 16, 24, 0)
    root_lay.setSpacing(0)

    monitor_tabs = QTabWidget()
    monitor_tabs.setDocumentMode(True)
    monitor_tabs.tabBar().setDrawBase(False)
    host.monitor_tabs = monitor_tabs
    root_lay.addWidget(monitor_tabs)

    host.inputs["monitor"] = {}

    # ── Sub-tab 1: Overview & Activity ───────────────────────
    overview_page = BasePage()
    overview_page.layout.setContentsMargins(0, 16, 0, 24)
    overview_page.layout.setSpacing(20)

    ctrl_card = Card("Backup Monitor")
    top_row = QHBoxLayout()
    top_row.setSpacing(16)
    host.monitor_enabled_check = QCheckBox("Enable Backup Monitor")
    host.monitor_enabled_check.setToolTip(
        "Master switch for scheduled backups and background monitoring. "
        "When enabled, the application remains available for system tray operation."
    )
    host.inputs["monitor"]["monitor_enabled"] = host.monitor_enabled_check
    top_row.addWidget(host.monitor_enabled_check)
    top_row.addStretch()
    host.watcher_status = WatcherStatusWidget()
    top_row.addWidget(host.watcher_status)
    ctrl_card.layout.addLayout(top_row)

    host.progress_card = ProgressCard()
    ctrl_card.layout.addWidget(host.progress_card)

    controls = QHBoxLayout()
    controls.setSpacing(8)

    host.btn_monitor_run = QPushButton("Run Now")
    host.btn_monitor_run.setObjectName("BtnRun")
    host.btn_monitor_run.setCursor(Qt.CursorShape.PointingHandCursor)
    controls.addWidget(host.btn_monitor_run)

    host.btn_monitor_full = QPushButton("Full Rescan Now")
    host.btn_monitor_full.setCursor(Qt.CursorShape.PointingHandCursor)
    controls.addWidget(host.btn_monitor_full)

    host.btn_monitor_pause = QPushButton("Pause")
    host.btn_monitor_pause.setCursor(Qt.CursorShape.PointingHandCursor)
    host.btn_monitor_pause.setEnabled(False)
    controls.addWidget(host.btn_monitor_pause)

    host.btn_monitor_cancel = QPushButton("Cancel")
    host.btn_monitor_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
    host.btn_monitor_cancel.setEnabled(False)
    controls.addWidget(host.btn_monitor_cancel)

    controls.addStretch()
    ctrl_card.layout.addLayout(controls)
    overview_page.addWidget(ctrl_card)

    folders_card = Card("Watched Folders")
    host.folder_list = FolderListWidget()
    folders_card.layout.addWidget(host.folder_list)
    overview_page.addWidget(folders_card)

    activity_card = Card("Activity Log")
    host.activity_feed = ActivityFeed(show_title=False)
    host.activity_feed.setMinimumHeight(180)
    activity_card.layout.addWidget(host.activity_feed)
    overview_page.addWidget(activity_card)

    overview_page.addStretch()
    monitor_tabs.addTab(overview_page, "Overview && Activity")

    # ── Sub-tab 2: Schedule & Settings ───────────────────────
    settings_page = BasePage()
    settings_page.layout.setContentsMargins(0, 16, 0, 24)
    settings_page.layout.setSpacing(20)

    sched_card = Card("Schedule")
    host.schedule_group = ScheduleGroup()
    sched_card.layout.addWidget(host.schedule_group)
    settings_page.addWidget(sched_card)

    net_card = Card("Network Policy")
    net_form = FormSection()
    host.network_policy_combo = QComboBox()
    for value, label in NETWORK_POLICY_OPTIONS:
        host.network_policy_combo.addItem(label, value)
    host.inputs["monitor"]["network_policy"] = host.network_policy_combo
    net_form.add_row("Upload Policy", host.network_policy_combo)

    ssid_container = QWidget()
    ssid_lay = QHBoxLayout(ssid_container)
    ssid_lay.setContentsMargins(0, 0, 0, 0)
    host.ssid_input = QLineEdit()
    host.ssid_input.setPlaceholderText("MyHomeWiFi, OfficeWiFi")
    host.inputs["monitor"]["allowed_ssids"] = host.ssid_input
    ssid_lay.addWidget(host.ssid_input)
    net_form.add_row("Allowed SSIDs", ssid_container)
    ssid_label = net_form.labelForField(ssid_container)

    def _sync_ssid_visibility():
        is_ssid = host.network_policy_combo.currentData() == "ssid_only"
        ssid_container.setVisible(is_ssid)
        if ssid_label is not None:
            ssid_label.setVisible(is_ssid)

    host._sync_ssid_visibility = _sync_ssid_visibility
    host.network_policy_combo.currentIndexChanged.connect(
        lambda _idx=0: _sync_ssid_visibility()
    )
    _sync_ssid_visibility()

    net_card.layout.addLayout(net_form)
    settings_page.addWidget(net_card)

    opts_card = Card("Options & System Tray")
    opts_form = FormSection()

    host.concurrency_spin = QSpinBox()
    host.concurrency_spin.setRange(1, 16)
    host.concurrency_spin.setValue(4)
    host.inputs["monitor"]["concurrency"] = host.concurrency_spin
    opts_form.add_row(
        "Concurrency", spin_with_unit_label(host.concurrency_spin, "tasks")
    )

    host.days_back_spin = QSpinBox()
    host.days_back_spin.setRange(1, 365)
    host.days_back_spin.setValue(7)
    host.inputs["monitor"]["days_back"] = host.days_back_spin
    opts_form.add_row("Days Back", spin_with_unit_label(host.days_back_spin, "days"))

    host.debounce_spin = QSpinBox()
    host.debounce_spin.setRange(5, 300)
    host.debounce_spin.setValue(30)
    host.inputs["monitor"]["debounce"] = host.debounce_spin
    opts_form.add_row(
        "Watcher Debounce", spin_with_unit_label(host.debounce_spin, "sec")
    )

    host.file_watcher_check = QCheckBox("Enable real-time file watching")
    host.file_watcher_check.setToolTip(
        "Watch configured folders for changes and start incremental uploads. "
        "This is separate from scheduled backups and only operates while the backup monitor is enabled."
    )
    host.file_watcher_check.setChecked(True)
    host.inputs["monitor"]["file_watcher_enabled"] = host.file_watcher_check
    opts_form.addRow("", host.file_watcher_check)

    host.minimize_to_tray_check = QCheckBox(
        "Close to system tray when monitor is enabled"
    )
    host.minimize_to_tray_check.setChecked(True)
    host.inputs["monitor"]["minimize_to_tray"] = host.minimize_to_tray_check
    opts_form.addRow("", host.minimize_to_tray_check)

    host.start_minimized_check = QCheckBox("Start minimized to tray")
    host.start_minimized_check.setToolTip(
        "Hide the main window at launch and keep the app in the system tray. "
        "Only applies when a system tray is available."
    )
    host.inputs["monitor"]["start_minimized"] = host.start_minimized_check
    opts_form.addRow("", host.start_minimized_check)

    host.launch_on_startup_check = QCheckBox("Start monitor with Windows")
    host.inputs["monitor"]["launch_on_startup"] = host.launch_on_startup_check
    if sys.platform != "win32":
        host.launch_on_startup_check.setEnabled(False)
        host.launch_on_startup_check.setVisible(False)
    else:
        opts_form.addRow("", host.launch_on_startup_check)

    host.tray_icon_style_combo = QComboBox()
    for label, data in TRAY_ICON_STYLE_OPTIONS:
        host.tray_icon_style_combo.addItem(label, userData=data)
    host.inputs["monitor"]["tray_icon_style"] = host.tray_icon_style_combo
    opts_form.add_row("Tray Icon Style", host.tray_icon_style_combo)

    opts_card.layout.addLayout(opts_form)
    settings_page.addWidget(opts_card)

    adv_card = host._build_advanced_flags_card("monitor", schema_key="upload-folder")
    settings_page.addWidget(adv_card)
    settings_page.addStretch()
    monitor_tabs.addTab(settings_page, "Schedule && Settings")

    return root
