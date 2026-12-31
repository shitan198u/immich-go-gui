from PySide6.QtCore import QEventLoop, QObject, QRunnable, QThreadPool, Signal
from PySide6.QtWidgets import QMessageBox

from core.network import ConnectionTestResult, test_immich_connection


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
        is_closing_fn=None,
    ) -> None:
        super().__init__()
        self._gen = gen
        self._server_url = server_url
        self._api_key = api_key
        self._skip_ssl = skip_ssl
        self._timeout = timeout
        self._signals = signals
        self._is_closing_fn = is_closing_fn

    def _is_closing(self) -> bool:
        return bool(self._is_closing_fn is not None and self._is_closing_fn())

    def run(self) -> None:
        if self._is_closing():
            return
        try:
            res = test_immich_connection(
                self._server_url,
                self._api_key,
                skip_ssl=self._skip_ssl,
                timeout=self._timeout,
                allow_local=True,
            )
        except Exception as exc:
            res = ConnectionTestResult(ok=False, message=str(exc))
        if self._is_closing():
            return
        try:
            self._signals.finished.emit(self._gen, res)
        except RuntimeError:
            pass


class ConnectionMixin:
    def _current_conn_params(self) -> tuple[str, str, bool]:
        cfg_inputs = self.inputs.get("config", {})
        srv_widget = cfg_inputs.get("server") or getattr(self, "server_url_edit", None)
        api_widget = cfg_inputs.get("api_key") or getattr(self, "api_key_edit", None)
        ssl_widget = cfg_inputs.get("skip-ssl")
        server_url = srv_widget.text().strip() if srv_widget else ""
        api_key = api_widget.text().strip() if api_widget else ""
        skip_ssl = ssl_widget.isChecked() if ssl_widget else False
        return server_url, api_key, skip_ssl

    def _next_conn_generation(self, params: tuple[str, str, bool]) -> int:
        gen = getattr(self, "_conn_test_gen", 0) + 1
        self._conn_test_gen = gen
        self._pending_conn_params = params
        return gen

    def _is_conn_result_current(
        self, gen: int, params: tuple[str, str, bool] | None = None
    ) -> bool:
        if gen != getattr(self, "_conn_test_gen", 0):
            return False
        target = (
            params
            if params is not None
            else getattr(self, "_pending_conn_params", None)
        )
        return not (target is not None and target != self._current_conn_params())

    def _ensure_conn_signals(self) -> _ConnSignals:
        if not hasattr(self, "_conn_signals"):
            parent = self if isinstance(self, QObject) else None
            self._conn_signals = _ConnSignals(parent)
            self._conn_signals.finished.connect(self._on_auto_conn_finished)
        return self._conn_signals

    def on_test_connection_clicked(self):
        if getattr(self, "_conn_dialog_active", False):
            return
        server_url, api_key, skip_ssl = self._current_conn_params()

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

        if hasattr(self, "_conn_test_debounce"):
            self._conn_test_debounce.stop()

        btn = getattr(self, "btn_test_connection", None)
        orig_text = btn.text() if btn is not None else "Test Connection"
        if btn is not None:
            btn.setEnabled(False)
            btn.setText("Testing…")

        params = (server_url, api_key, skip_ssl)
        gen = self._next_conn_generation(params)
        parent = self if isinstance(self, QObject) else None
        signals = _ConnSignals(parent)
        loop = QEventLoop()
        result_box: dict[str, object] = {}

        def _done(_gen: int, result: object) -> None:
            result_box["res"] = result
            loop.quit()

        signals.finished.connect(_done)
        loops = getattr(self, "_active_event_loops", None)
        if loops is None:
            loops = []
            self._active_event_loops = loops
        loops.append(loop)
        self._conn_dialog_active = True
        try:
            QThreadPool.globalInstance().start(
                _ConnTask(
                    gen,
                    server_url,
                    api_key,
                    skip_ssl,
                    6.0,
                    signals,
                )
            )
            loop.exec()
        finally:
            self._conn_dialog_active = False
            if loop in loops:
                loops.remove(loop)
            signals.deleteLater()

        if getattr(self, "_is_closing", False):
            return

        if btn is not None:
            btn.setEnabled(True)
            btn.setText(orig_text)

        if not self._is_conn_result_current(gen, params):
            return

        res = result_box.get("res")
        if res is None:
            return
        if res.ok:
            self._last_conn_test_ok = True
            QMessageBox.information(self, "Test Connection Succeeded", res.message)
        else:
            self._last_conn_test_ok = False
            QMessageBox.warning(self, "Test Connection Failed", res.message)
        self.update_status()

    def _auto_test_connection(self):
        """Silent background test — updates status card off the GUI thread."""
        if getattr(self, "_is_closing", False):
            return
        srv, key, skip_ssl = self._current_conn_params()
        gen = self._next_conn_generation((srv, key, skip_ssl))
        if not srv or not key:
            self._last_conn_test_ok = None
            self.update_status()
            return
        signals = self._ensure_conn_signals()
        QThreadPool.globalInstance().start(
            _ConnTask(
                gen,
                srv,
                key,
                skip_ssl,
                4.0,
                signals,
                is_closing_fn=lambda: getattr(self, "_is_closing", False),
            )
        )

    def _on_auto_conn_finished(self, gen: int, res: object) -> None:
        if getattr(self, "_is_closing", False):
            return
        if not self._is_conn_result_current(gen):
            return
        self._last_conn_test_ok = getattr(res, "ok", False)
        self.update_status()
