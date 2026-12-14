from PySide6.QtCore import QEventLoop, QObject, QRunnable, QThreadPool, Signal
from PySide6.QtWidgets import QCheckBox, QMessageBox

from core.network import test_immich_connection


class _ConnSignals(QObject):
    finished = Signal(int, object)


class _ConnTask(QRunnable):
    def __init__(
        self,
        gen: int,
        server_url: str,
        api_key: str,
        skip_ssl: bool,
        timeout: float,
        signals: _ConnSignals,
    ) -> None:
        super().__init__()
        self._gen = gen
        self._server_url = server_url
        self._api_key = api_key
        self._skip_ssl = skip_ssl
        self._timeout = timeout
        self._signals = signals

    def run(self) -> None:
        res = test_immich_connection(
            self._server_url,
            self._api_key,
            skip_ssl=self._skip_ssl,
            timeout=self._timeout,
        )
        self._signals.finished.emit(self._gen, res)


class ConnectionMixin:
    def _ensure_conn_signals(self) -> _ConnSignals:
        if not hasattr(self, "_conn_signals"):
            self._conn_signals = _ConnSignals()
            self._conn_signals.finished.connect(self._on_auto_conn_finished)
        return self._conn_signals

    def on_test_connection_clicked(self):
        srv_widget = self.inputs.get("config", {}).get("server")
        api_widget = self.inputs.get("config", {}).get("api_key")
        ssl_widget = self.inputs.get("config", {}).get("skip-ssl")

        server_url = srv_widget.text().strip() if srv_widget else ""
        api_key = api_widget.text().strip() if api_widget else ""
        skip_ssl = ssl_widget.isChecked() if ssl_widget else False

        if not server_url:
            QMessageBox.warning(
                self, "Test Connection", "Please enter a Server URL first."
            )
            return
        if not api_key:
            QMessageBox.warning(
                self, "Test Connection", "Please enter an API Key first."
            )
            return

        btn = getattr(self, "btn_test_connection", None)
        orig_text = btn.text() if btn is not None else "Test Connection"
        if btn is not None:
            btn.setEnabled(False)
            btn.setText("Testing…")

        signals = _ConnSignals()
        loop = QEventLoop()
        result_box: dict[str, object] = {}

        def _done(_gen: int, result: object) -> None:
            result_box["res"] = result
            loop.quit()

        signals.finished.connect(_done)
        QThreadPool.globalInstance().start(
            _ConnTask(0, server_url, api_key, skip_ssl, 6.0, signals)
        )
        loop.exec()

        if btn is not None:
            btn.setEnabled(True)
            btn.setText(orig_text)

        res = result_box["res"]
        if res.ok:
            self._last_conn_test_ok = True
            QMessageBox.information(self, "Test Connection Succeeded", res.message)
        else:
            self._last_conn_test_ok = False
            QMessageBox.warning(self, "Test Connection Failed", res.message)
        self.update_status()

    def _auto_test_connection(self):
        """Silent background test — updates status card off the GUI thread."""
        srv = self.server_url_edit.text().strip()
        key = self.api_key_edit.text().strip()
        gen = getattr(self, "_conn_test_gen", 0) + 1
        self._conn_test_gen = gen
        if not srv or not key:
            self._last_conn_test_ok = None
            self.update_status()
            return
        skip_ssl = self.inputs["config"].get("skip-ssl", QCheckBox()).isChecked()
        signals = self._ensure_conn_signals()
        QThreadPool.globalInstance().start(
            _ConnTask(gen, srv, key, skip_ssl, 4.0, signals)
        )

    def _on_auto_conn_finished(self, gen: int, res: object) -> None:
        if gen != getattr(self, "_conn_test_gen", 0):
            return
        self._last_conn_test_ok = getattr(res, "ok", False)
        self.update_status()
