import os
import sys

from PySide6.QtCore import QObject, QRunnable, Qt, QThread, QThreadPool, QTimer, Signal
from PySide6.QtWidgets import (
    QDialog,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
)

from core import (
    clean_version,
    default_binary_base_dir,
    get_binary_path,
    load_binary_metadata,
    save_binary_metadata,
)


class _BinaryCheckSignals(QObject):
    finished = Signal(str, object, str)


class _BinaryVersionSignals(QObject):
    finished = Signal(int, object, str)


class _BinaryVersionTask(QRunnable):
    def __init__(
        self, gen: int, manager, signals: _BinaryVersionSignals, is_closing_fn=None
    ) -> None:
        super().__init__()
        self._gen = gen
        self._manager = manager
        self._signals = signals
        self._is_closing_fn = is_closing_fn

    def _is_closing(self) -> bool:
        return bool(self._is_closing_fn is not None and self._is_closing_fn())

    def run(self) -> None:
        if self._is_closing():
            return
        status = self._manager.check_binary()
        if self._is_closing():
            return
        binary_path = self._manager.resolve_binary_path()
        if self._is_closing():
            return
        try:
            self._signals.finished.emit(self._gen, status, binary_path)
        except RuntimeError:
            pass


class _BinaryCheckTask(QRunnable):
    def __init__(
        self, manager, signals: _BinaryCheckSignals, current_version: str = ""
    ) -> None:
        super().__init__()
        self._manager = manager
        self._signals = signals
        self._current_version = current_version

    def run(self) -> None:
        latest = self._manager.get_latest_version()
        notes = ""
        if latest and clean_version(self._current_version) != clean_version(latest):
            notes = self._manager.get_release_notes(latest)
        self._signals.finished.emit(self._current_version, latest, notes)


class InstallWorker(QThread):
    progress = Signal(int)
    finished = Signal(bool, str)

    def __init__(self, manager, ver, cancel_fn):
        super().__init__()
        self.manager = manager
        self.ver = ver
        self.cancel_fn = cancel_fn

    def run(self):
        ok, msg = self.manager.download_and_install(
            version=self.ver,
            progress_cb=self.progress.emit,
            cancel_check=self.cancel_fn,
        )
        self.finished.emit(ok, msg)


class BinaryUIMixin:
    def get_latest_release_info(self) -> str | None:
        return self.binary_manager.get_latest_version()

    def get_download_url(self, version: str | None = None) -> str | None:
        return self.binary_manager.get_download_url(version)

    def check_binary_ready(self) -> tuple[bool, str]:
        """Check that the binary exists and is executable."""
        status = self.binary_manager.check_binary()
        if status.state == "err":
            return False, status.message
        return True, "Binary ready."

    def check_binary_version(self):
        self._binary_version_gen = getattr(self, "_binary_version_gen", 0) + 1
        status = self.binary_manager.check_binary()
        self.binary_path = self.binary_manager.resolve_binary_path()
        self._apply_binary_version_result(status, self.binary_path)

    def check_binary_version_async(self) -> None:
        self._binary_version_gen = getattr(self, "_binary_version_gen", 0) + 1
        gen = self._binary_version_gen
        self.binary_path = self.binary_manager.resolve_binary_path()
        self.current_version = "Checking version…"
        if hasattr(self, "lbl_binary_path"):
            self.lbl_binary_path.setText(self.binary_path)
        if not hasattr(self, "_binary_version_signals"):
            self._binary_version_signals = _BinaryVersionSignals(self)
            self._binary_version_signals.finished.connect(
                self._on_binary_version_checked
            )

        def _dispatch_binary_task() -> None:
            if getattr(self, "_is_closing", False):
                return
            if getattr(self, "_binary_version_gen", 0) != gen:
                return
            QThreadPool.globalInstance().start(
                _BinaryVersionTask(
                    gen,
                    self.binary_manager,
                    self._binary_version_signals,
                    is_closing_fn=lambda: getattr(self, "_is_closing", False),
                )
            )

        QTimer.singleShot(0, _dispatch_binary_task)

    def _on_binary_version_checked(self, gen: int, status, binary_path: str) -> None:
        if getattr(self, "_is_closing", False):
            return
        if gen != getattr(self, "_binary_version_gen", 0):
            return
        self._apply_binary_version_result(status, binary_path)

    def _apply_binary_version_result(self, status, binary_path: str) -> None:
        self.binary_path = binary_path
        self.current_version = status.version_text

        self._set_binary_status(
            status.state,
            status.card_text,
            status.version_text,
        )
        caption = "Download Immich-Go" if status.state == "err" else "Check for Updates"
        self._binary_restore_caption = caption
        if hasattr(self, "btn_check_updates"):
            self.btn_check_updates.setText(caption)

    def _set_binary_status(self, state: str, card_text: str, version_text: str):
        if hasattr(self, "status_card"):
            self.status_card.set_binary(state, card_text)
        if hasattr(self, "lbl_binary_version"):
            self.lbl_binary_version.setText(version_text)
        if hasattr(self, "lbl_binary_path"):
            self.lbl_binary_path.setText(getattr(self, "binary_path", ""))

    def _ensure_binary_check_signals(self) -> _BinaryCheckSignals:
        if not hasattr(self, "_binary_check_signals"):
            self._binary_check_signals = _BinaryCheckSignals()
            self._binary_check_signals.finished.connect(self._on_binary_updates_fetched)
        return self._binary_check_signals

    def check_for_updates(self):
        self.check_binary_version()
        btn = getattr(self, "btn_check_updates", None)
        if btn is not None:
            btn_text_attr = getattr(btn, "text", None)
            current_btn_text = (
                btn_text_attr()
                if callable(btn_text_attr)
                else (btn_text_attr or "Check for Updates")
            )
            if not getattr(self, "_binary_restore_caption", None):
                self._binary_restore_caption = current_btn_text
            btn.setEnabled(False)
            btn.setText("Checking…")
        signals = self._ensure_binary_check_signals()
        current_version = getattr(self, "current_version", "")
        QThreadPool.globalInstance().start(
            _BinaryCheckTask(self.binary_manager, signals, current_version)
        )

    def _on_binary_updates_fetched(
        self, checked_version: str, latest_version: str | None, release_notes: str
    ) -> None:
        current_version = getattr(self, "current_version", "Unknown")
        if (
            latest_version
            and clean_version(checked_version) != clean_version(current_version)
            and clean_version(current_version) != clean_version(latest_version)
            and not release_notes
            and not getattr(self, "_binary_rechecking_notes", False)
        ):
            self._binary_rechecking_notes = True
            signals = self._ensure_binary_check_signals()
            QThreadPool.globalInstance().start(
                _BinaryCheckTask(self.binary_manager, signals, current_version)
            )
            return
        self._binary_rechecking_notes = False

        btn = getattr(self, "btn_check_updates", None)
        if btn is not None:
            btn.setEnabled(True)
            btn.setText(getattr(self, "_binary_restore_caption", "Check for Updates"))

        if not latest_version:
            QMessageBox.warning(
                self,
                "Update Check",
                "Failed to fetch the latest version information from GitHub.",
            )
            return

        current_version = getattr(self, "current_version", "Unknown")

        cur_clean = clean_version(current_version)
        lat_clean = clean_version(latest_version)
        if cur_clean and lat_clean and cur_clean == lat_clean:
            QMessageBox.information(
                self,
                "Update Check",
                f"You are already on the latest version ({current_version}).",
            )
            return

        allow_untested = (
            getattr(self.app_config, "allow_untested_updates", False)
            if hasattr(self, "app_config")
            else False
        )

        decision = self.binary_manager.evaluate_update(
            current_version=current_version,
            latest_version=latest_version,
            allow_untested=allow_untested,
            release_notes=release_notes,
        )

        if not decision.allowed:
            QMessageBox.warning(
                self,
                "Update Not Allowed",
                decision.message,
            )
            return

        if decision.requires_confirmation:
            reply = QMessageBox.question(
                self,
                "Update Available",
                f"Latest version: {latest_version}\n"
                f"Current version: {current_version}\n\n"
                f"{decision.message}\n\n"
                f"Do you want to download and install {latest_version}?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )

            if reply != QMessageBox.StandardButton.Yes:
                return

        self.update_binary(version=latest_version, force_download=True)

    def _select_version(self, version: str, binary_path: str):
        self.binary_manager.select_version(version, binary_path)
        self.binary_path = binary_path
        self.check_binary_version()

    def _on_manual_binary_changed(self, text: str = ""):
        meta = load_binary_metadata()
        meta["manual_path"] = self.manual_binary_edit.text().strip()
        save_binary_metadata(meta)
        self.binary_path = get_binary_path(meta)
        self.check_binary_version()

    def update_binary(
        self, version: str | None = None, force_download: bool = False
    ) -> bool:
        if getattr(self, "_binary_update_active", False):
            return False
        self._binary_update_active = True
        try:
            return self._update_binary_impl(version, force_download)
        finally:
            self._binary_update_active = False

    def _update_binary_impl(
        self, version: str | None = None, force_download: bool = False
    ) -> bool:
        if version is None:
            version = self.get_latest_release_info()
            if not version:
                QMessageBox.critical(
                    self, "Error", "Could not determine latest version."
                )
                return False

        clean_v = clean_version(version)
        if not clean_v:
            QMessageBox.critical(self, "Error", f"Invalid version tag: {version!r}")
            return False
        binary_filename = (
            "immich-go.exe" if sys.platform.startswith("win") else "immich-go"
        )
        binary_path = os.path.join(
            str(default_binary_base_dir()), clean_v, binary_filename
        )

        if os.path.exists(binary_path) and not force_download:
            if self.binary_manager.verify_extracted_binary(
                binary_path, expected_version=clean_v
            ):
                self._select_version(clean_v, binary_path)
                return True

        progress_dialog = QDialog(self)
        progress_dialog.setWindowTitle("Downloading Immich-Go")
        progress_dialog.setFixedWidth(400)
        layout = QVBoxLayout(progress_dialog)
        status_label = QLabel(f"Downloading Immich-Go v{clean_v}...")
        layout.addWidget(status_label)
        progress_bar = QProgressBar()
        progress_bar.setRange(0, 100)
        layout.addWidget(progress_bar)
        cancel_button = QPushButton("Cancel")
        layout.addWidget(cancel_button)
        progress_dialog.setWindowFlags(
            progress_dialog.windowFlags() & ~Qt.WindowType.WindowCloseButtonHint
        )

        cancelled = False

        def on_cancel():
            nonlocal cancelled
            cancelled = True
            progress_dialog.reject()

        cancel_button.clicked.connect(on_cancel)

        result_box = {"success": False, "message": ""}

        worker = InstallWorker(self.binary_manager, clean_v, lambda: cancelled)
        worker.progress.connect(progress_bar.setValue)

        def on_finished(ok, msg):
            result_box["success"] = ok
            result_box["message"] = msg
            progress_dialog.accept()

        worker.finished.connect(on_finished)
        worker.start()
        progress_dialog.exec()
        worker.wait()

        success = result_box["success"]
        message = result_box["message"]

        if success:
            self.binary_path = self.binary_manager.resolve_binary_path()
            self.check_binary_version()
        elif cancelled:
            QMessageBox.information(self, "Cancelled", "Download was cancelled.")
        else:
            QMessageBox.critical(
                self, "Update Failed", message or "Download/installation failed."
            )

        return success
