from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from theme import load_themed_icon


class Card(QFrame):
    def __init__(self, title, required=False, parent=None):
        super().__init__(parent)
        self.setObjectName("Card")
        self.layout = QVBoxLayout(self)
        self.layout.setContentsMargins(20, 18, 20, 20)
        self.layout.setSpacing(12)
        title_layout = QHBoxLayout()
        title_layout.setContentsMargins(0, 0, 0, 0)
        title_label = QLabel(title)
        title_label.setObjectName("CardTitle")
        title_layout.addWidget(title_label)
        if required:
            req_label = QLabel("Required")
            req_label.setObjectName("ReqBadge")
            title_layout.addWidget(req_label)
        title_layout.addStretch()
        self.layout.addLayout(title_layout)


def spin_with_unit_label(spin: QWidget, unit: str) -> QWidget:
    """Place a spin box beside a static unit label (suffix text is not editable)."""
    container = QWidget()
    row = QHBoxLayout(container)
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(6)
    row.addWidget(spin)
    unit_lbl = QLabel(unit)
    unit_lbl.setObjectName("FieldLabel")
    row.addWidget(unit_lbl)
    row.addStretch()
    return container


class FormSection(QFormLayout):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
        self.setRowWrapPolicy(QFormLayout.RowWrapPolicy.DontWrapRows)
        self.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        self.setVerticalSpacing(14)
        self.setHorizontalSpacing(20)

    def add_row(self, label_text, widget, hint=""):
        lbl = QLabel(label_text)
        lbl.setObjectName("FieldLabel")
        if label_text:
            lbl.setMinimumWidth(165)
        if isinstance(widget, QPlainTextEdit):
            widget.setSizePolicy(
                QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
            )
        elif isinstance(widget, QWidget):
            widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        if hint:
            container = QVBoxLayout()
            container.setContentsMargins(0, 0, 0, 0)
            container.setSpacing(4)
            container.addWidget(widget)
            hint_lbl = QLabel(hint)
            hint_lbl.setObjectName("Hint")
            hint_lbl.setWordWrap(True)
            container.addWidget(hint_lbl)
            self.addRow(lbl, container)
        else:
            self.addRow(lbl, widget)


def make_banner(text: str, *, tone: str = "info", theme: str | None = None) -> QFrame:
    """Create a themed info/warning banner with a crisp SVG icon (no emoji fallback issues)."""
    frame = QFrame()
    frame.setObjectName("WarningBanner" if tone == "warning" else "InfoBanner")
    row = QHBoxLayout(frame)
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(10)

    resolved_theme = theme
    if resolved_theme is None:
        app = QApplication.instance()
        prop = app.property("theme") if app is not None else None
        resolved_theme = str(prop) if prop in ("light", "dark") else "dark"

    icon_name = "alert-triangle" if tone == "warning" else "info"
    icon_lbl = QLabel()
    icon_lbl.setFixedSize(18, 18)
    icon_lbl.setPixmap(load_themed_icon(icon_name, resolved_theme).pixmap(16, 16))
    row.addWidget(icon_lbl, 0, Qt.AlignmentFlag.AlignTop)

    txt = QLabel(text)
    txt.setObjectName("WarningHint" if tone == "warning" else "FieldLabel")
    txt.setWordWrap(True)
    row.addWidget(txt, 1)
    return frame
