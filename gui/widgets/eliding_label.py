from PySide6.QtCore import QEvent, QSize, Qt
from PySide6.QtWidgets import QLabel


class ElidingLabel(QLabel):
    def __init__(self, text="", elide=Qt.TextElideMode.ElideMiddle, parent=None):
        super().__init__(parent)
        self._elide = elide
        self._full = text
        self._in_change_event = False
        self._dirty = bool(text)
        self._last_render_key = None
        self.setWordWrap(False)

    def setText(self, text):
        if text == self._full and not self._dirty:
            return
        self._full = text
        self._dirty = True
        self._refresh()

    def text(self):
        return self._full

    def _refresh(self, *, visible_hint: bool = False):
        if not (visible_hint or self.isVisible()):
            self._dirty = True
            return
        w = self.contentsRect().width() or self.width()
        render_key = (self._full, w, self._elide, self.font().key())
        if not self._dirty and render_key == self._last_render_key:
            return
        if w > 0:
            elided = self.fontMetrics().elidedText(self._full, self._elide, w)
        else:
            elided = self._full
        self._last_render_key = render_key
        self._dirty = False
        if QLabel.text(self) != elided:
            super().setText(elided)

    def sizeHint(self):
        """
        Return the preferred size for displaying the label's full text.

        Returns:
                QSize: A size whose width is based on the full text width and current widget width, and whose height matches the font's line spacing.
        """
        fm = self.fontMetrics()
        full_w = fm.horizontalAdvance(self._full) + 2
        w = min(full_w, max(self.width(), 200)) if self.width() > 0 else full_w
        return QSize(w, fm.lineSpacing())

    def minimumSizeHint(self):
        """
        Return the minimum size needed to display an ellipsis.

        Returns:
                QSize: A size based on the ellipsis width and current font line spacing.
        """
        fm = self.fontMetrics()
        return QSize(fm.horizontalAdvance("…") + 4, fm.lineSpacing())

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._refresh()

    def showEvent(self, e):
        super().showEvent(e)
        self._refresh(visible_hint=True)

    def changeEvent(self, e):
        if self._in_change_event:
            return
        self._in_change_event = True
        try:
            super().changeEvent(e)
            if e.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
                self._refresh()
        finally:
            self._in_change_event = False
