"""Live activity feed widget for the Monitor tab.

Shows a scrolling list of recent upload events: file names, folder progress,
errors, and summaries. Supports color-coded log levels.
"""

from collections import deque

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QFont, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from theme import detect_system_theme, theme_tokens


def _active_theme_name() -> str:
    app = QApplication.instance()
    if app is not None:
        prop = app.property("theme")
        if prop in ("light", "dark"):
            return str(prop)
    return detect_system_theme()


class ActivityEntry:
    """A single log entry in the activity feed."""

    def __init__(self, folder: str, message: str, level: str = "info"):
        self.folder = folder
        self.message = message
        self.level = level  # info, warn, error, success, progress


class ActivityFeed(QFrame):
    """Scrolling activity log for monitor operations."""

    max_entries = 500

    def __init__(self, parent: QWidget | None = None, *, show_title: bool = True):
        super().__init__(parent)
        self.setObjectName("ActivityFeed")

        self._pending: list[ActivityEntry] = []
        self._history: deque[ActivityEntry] = deque(maxlen=self.max_entries)
        self._flush_timer = QTimer(self)
        self._flush_timer.setSingleShot(True)
        self._flush_timer.setInterval(100)
        self._flush_timer.timeout.connect(self._flush)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)

        # Header
        header = QHBoxLayout()
        if show_title:
            title = QLabel("Activity")
            title.setStyleSheet("font-weight: 600; font-size: 13px;")
            header.addWidget(title)
        header.addStretch()

        btn_clear = QPushButton("Clear")
        btn_clear.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_clear.clicked.connect(self.clear)
        header.addWidget(btn_clear)
        layout.addLayout(header)

        # Text area
        self._text = QPlainTextEdit()
        self._text.setReadOnly(True)
        # QTextEdit does not expose setMaximumBlockCount directly, while its
        # document does.  Using the document API also keeps this widget
        # compatible with QPlainTextEdit and older packaged builds that used
        # QTextEdit here.
        self._text.document().setMaximumBlockCount(self.max_entries)
        font = QFont("Consolas, Courier New, monospace", 9)
        self._text.setFont(font)
        layout.addWidget(self._text)

    def add_entry(self, folder: str, message: str, level: str = "info") -> None:
        """Queue an entry to be appended to the feed."""
        self._pending.append(ActivityEntry(folder, message, level))
        if not self._flush_timer.isActive():
            self._flush_timer.start()

    def _format_for_level(self, level: str, tokens: dict) -> QTextCharFormat:
        fmt = QTextCharFormat()
        fmt.setFontFamilies(["Consolas", "Courier New", "monospace"])
        if level == "error":
            fmt.setForeground(QColor("#ef4444"))
        elif level == "warn":
            fmt.setForeground(QColor(tokens.get("warning", "#f59e0b")))
        elif level == "success":
            fmt.setForeground(QColor("#22c55e"))
        elif level == "progress":
            fmt.setForeground(QColor(tokens.get("accent", "#3b82f6")))
        elif level == "summary":
            fmt.setForeground(QColor("#a855f7"))
            fmt.setFontWeight(QFont.Weight.Bold)
        else:
            fmt.setForeground(QColor(tokens.get("text", "#18222C")))
        return fmt

    def _append_entries(self, entries: list[ActivityEntry]) -> None:
        tokens = theme_tokens(_active_theme_name())
        cursor = self._text.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        for entry in entries:
            fmt = self._format_for_level(entry.level, tokens)
            folder_text = f"[{entry.folder}] " if entry.folder else ""
            cursor.insertText(f"{folder_text}{entry.message}\n", fmt)
        self._text.setTextCursor(cursor)
        sb = self._text.verticalScrollBar()
        if sb:
            sb.setValue(sb.maximum())

    def _flush(self) -> None:
        """Flush pending entries to the text widget (batched for performance)."""
        if not self._pending:
            return

        entries = self._pending
        self._pending = []
        self._history.extend(entries)
        self._append_entries(entries)

    def refresh_theme(self) -> None:
        """Re-render buffered log entries using the active theme's contrast tokens."""
        if not self._history:
            return
        self._text.clear()
        self._append_entries(list(self._history))

    def clear(self) -> None:
        """Clear all entries."""
        self._pending.clear()
        self._history.clear()
        self._text.clear()


class ProgressCard(QFrame):
    """Card showing overall upload progress across all folders."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("ProgressCard")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(8)

        # Status line
        self._status_tone = "idle"
        self.status_label = QLabel("Idle")
        self._apply_status_style()
        layout.addWidget(self.status_label)

        # Folders progress
        self.folders_label = QLabel("No active uploads")
        self.folders_label.setObjectName("Hint")
        layout.addWidget(self.folders_label)

        # Current file
        self.file_label = QLabel("")
        self.file_label.setObjectName("Hint")
        self.file_label.setWordWrap(True)
        self.file_label.setVisible(False)
        layout.addWidget(self.file_label)

        # Stats row
        self.stats_label = QLabel("")
        self.stats_label.setObjectName("Hint")
        self.stats_label.setVisible(False)
        layout.addWidget(self.stats_label)

    def _apply_status_style(self) -> None:
        tone = getattr(self, "_status_tone", "idle")
        color_map = {
            "idle": theme_tokens(_active_theme_name())["text_muted"],
            "running": "#3b82f6",
            "paused": "#f59e0b",
            "complete_ok": "#22c55e",
            "complete_err": "#f59e0b",
        }
        color = color_map.get(tone, color_map["idle"])
        self.status_label.setStyleSheet(
            f"font-size: 14px; font-weight: 700; color: {color};"
        )

    def refresh_theme(self) -> None:
        """Re-apply theme-aware status styling without resetting progress."""
        self._apply_status_style()

    def set_idle(self) -> None:
        self._status_tone = "idle"
        self.status_label.setText("Idle")
        self._apply_status_style()
        self.folders_label.setText("Waiting for changes or scheduled run...")
        self.file_label.setText("")
        self.file_label.setVisible(False)
        self.stats_label.setText("")
        self.stats_label.setVisible(False)

    def set_running(
        self,
        folder: str,
        completed: int,
        total: int,
        current_file: str = "",
        uploaded: int = 0,
        skipped: int = 0,
        failed: int = 0,
    ) -> None:
        self._status_tone = "running"
        self.status_label.setText("Running")
        self._apply_status_style()
        self.folders_label.setText(f"Folder {completed} of {total}: {folder}")
        if current_file:
            self.file_label.setText(f"Uploading: {current_file}")
            self.file_label.setVisible(True)
        else:
            self.file_label.setText("")
            self.file_label.setVisible(False)
        parts = [f"{uploaded} uploaded"]
        if skipped:
            parts.append(f"{skipped} skipped")
        if failed:
            parts.append(f"{failed} failed")
        stats_text = " · ".join(parts)
        self.stats_label.setText(stats_text)
        self.stats_label.setVisible(bool(stats_text))

    def set_paused(self, reason: str = "") -> None:
        self._status_tone = "paused"
        self.status_label.setText("Paused")
        self._apply_status_style()
        self.folders_label.setText(reason or "Uploads paused")

    def set_complete(self, success: int, fail: int) -> None:
        if fail == 0:
            self._status_tone = "complete_ok"
            self.status_label.setText("Complete")
        else:
            self._status_tone = "complete_err"
            self.status_label.setText("Complete (with errors)")
        self._apply_status_style()
        self.folders_label.setText(f"{success} succeeded, {fail} failed")
        self.file_label.setText("")
        self.file_label.setVisible(False)
        self.stats_label.setText("")
        self.stats_label.setVisible(False)
