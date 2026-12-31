from PySide6.QtWidgets import QLineEdit, QPlainTextEdit


def _local_drop_paths(event) -> list[str]:
    return [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]


def _accept_url_drag(event) -> None:
    if event.mimeData().hasUrls():
        event.acceptProposedAction()


class DroppableLineEdit(QLineEdit):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)

    def dragEnterEvent(self, event):
        _accept_url_drag(event)

    def dragMoveEvent(self, event):
        _accept_url_drag(event)

    def dropEvent(self, event):
        paths = _local_drop_paths(event)
        if paths:
            self.setText(paths[0])
            event.acceptProposedAction()
        else:
            event.ignore()


class DroppablePlainTextEdit(QPlainTextEdit):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)

    def dragEnterEvent(self, event):
        _accept_url_drag(event)

    def dragMoveEvent(self, event):
        _accept_url_drag(event)

    def dropEvent(self, event):
        paths = _local_drop_paths(event)
        if paths:
            self.setPlainText("\n".join(paths))
            event.acceptProposedAction()
        else:
            event.ignore()
