import shlex
import subprocess
import sys

from PySide6.QtCore import (
    QEventLoop,
    QObject,
    QRunnable,
    Qt,
    QThreadPool,
    QTimer,
    Signal,
)
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from core import SERVER_REQUIRED_TABS, resolve_profile_name
from core.network import ConnectionTestResult, check_preflight_server_connection
from core.run_engine import is_secret_env_entry
from gui.widgets import make_banner
from theme import load_themed_icon


class _PreflightSignals(QObject):
    finished = Signal(object)


class _PreflightTask(QRunnable):
    def __init__(
        self,
        tab_key: str,
        config_state: dict,
        tab_state: dict,
        advanced_state: dict | None,
        timeout: float,
        signals: _PreflightSignals,
        is_closing_fn=None,
    ) -> None:
        super().__init__()
        self._tab_key = tab_key
        self._config_state = config_state
        self._tab_state = tab_state
        self._advanced_state = advanced_state
        self._timeout = timeout
        self._signals = signals
        self._is_closing_fn = is_closing_fn

    def _is_closing(self) -> bool:
        return bool(self._is_closing_fn is not None and self._is_closing_fn())

    def run(self) -> None:
        if self._is_closing():
            return
        try:
            res = check_preflight_server_connection(
                self._tab_key,
                self._config_state,
                self._tab_state,
                timeout=self._timeout,
                advanced_state=self._advanced_state,
            )
        except Exception as exc:
            res = ConnectionTestResult(ok=False, message=str(exc))
        if self._is_closing():
            return
        try:
            self._signals.finished.emit(res)
        except RuntimeError:
            pass


class ConfirmDialogMixin:
    def _current_confirm_profile(self) -> str:
        if hasattr(self, "_session_profile_name"):
            return self._session_profile_name()
        return resolve_profile_name(config=getattr(self, "app_config", None))

    def _invalidate_pending_confirmation(self) -> None:
        """Cancel any in-flight preflight check or open confirmation dialog."""
        self._preflight_gen = getattr(self, "_preflight_gen", 0) + 1
        dlg = getattr(self, "_pending_confirm_dialog", None)
        if dlg is not None:
            try:
                dlg.reject()
            except RuntimeError:
                pass
        for loop in list(getattr(self, "_active_preflight_loops", ())):
            if loop.isRunning():
                loop.quit()

    def _run_preflight_async(
        self,
        tab_key: str,
        config_state: dict,
        tab_state: dict,
        *,
        advanced_state: dict | None = None,
        timeout: float = 3.0,
    ) -> ConnectionTestResult | None:
        parent = self if isinstance(self, QObject) else None
        signals = _PreflightSignals(parent)
        loop = QEventLoop()
        result_box: dict[str, ConnectionTestResult | None] = {"res": None}

        def _done(result: object) -> None:
            if isinstance(result, ConnectionTestResult):
                result_box["res"] = result
            loop.quit()

        signals.finished.connect(_done)
        loops = getattr(self, "_active_event_loops", None)
        if loops is None:
            loops = []
            self._active_event_loops = loops
        preflight_loops = getattr(self, "_active_preflight_loops", None)
        if preflight_loops is None:
            preflight_loops = []
            self._active_preflight_loops = preflight_loops
        loops.append(loop)
        preflight_loops.append(loop)
        try:
            QThreadPool.globalInstance().start(
                _PreflightTask(
                    tab_key,
                    config_state,
                    tab_state,
                    advanced_state,
                    timeout,
                    signals,
                )
            )
            loop.exec()
        finally:
            if loop in loops:
                loops.remove(loop)
            if loop in preflight_loops:
                preflight_loops.remove(loop)
            signals.deleteLater()
        if getattr(self, "_is_closing", False):
            return None
        return result_box["res"]

    def show_confirm_dialog(self, is_dry_run: bool):
        if getattr(self, "_preflight_active", False):
            return
        if self.stacked_widget.currentIndex() == 0:
            return

        initiating_profile = self._current_confirm_profile()
        self._preflight_gen = getattr(self, "_preflight_gen", 0) + 1
        preflight_gen = self._preflight_gen

        ready, msg = self.check_binary_ready()
        if not ready:
            reply = QMessageBox.question(
                self,
                "Binary Not Ready",
                f"{msg}\n\nDo you want to download it now?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply == QMessageBox.StandardButton.Yes:
                if not self.update_binary(force_download=True):
                    return
                if (
                    getattr(self, "_is_closing", False)
                    or preflight_gen != getattr(self, "_preflight_gen", preflight_gen)
                    or self._current_confirm_profile() != initiating_profile
                ):
                    return
                ready, msg = self.check_binary_ready()
                if not ready:
                    QMessageBox.critical(self, "Error", msg)
                    return
            else:
                return

        validation = self.validate_inputs()
        active_tab = self._get_active_tab_key()
        if hasattr(self, "_mark_tab_submitted"):
            self._mark_tab_submitted(active_tab)
        self._apply_field_errors(active_tab, validation.field_errors)
        if validation.errors:
            QMessageBox.warning(
                self,
                "Validation Errors",
                "\n".join(f"• {e}" for e in validation.errors),
            )
            return

        plan = self.build_plan(dry_run=is_dry_run)
        if plan.errors:
            QMessageBox.critical(
                self, "Command Build Errors", "\n".join(f"• {e}" for e in plan.errors)
            )
            return

        if plan.tab_key in SERVER_REQUIRED_TABS:
            config_state = self._collect_config_state()
            tab_state = self._collect_tab_state(plan.tab_key)
            advanced_state = (
                self._collect_advanced_state(plan.tab_key)
                if hasattr(self, "_collect_advanced_state")
                else None
            )
            self._preflight_active = True
            try:
                conn_res = self._run_preflight_async(
                    plan.tab_key,
                    config_state,
                    tab_state,
                    advanced_state=advanced_state,
                    timeout=3.0,
                )
            finally:
                self._preflight_active = False
            if (
                conn_res is None
                or getattr(self, "_is_closing", False)
                or preflight_gen != getattr(self, "_preflight_gen", preflight_gen)
                or self._current_confirm_profile() != initiating_profile
            ):
                return
            if not conn_res.ok:
                reply = QMessageBox.warning(
                    self,
                    "Server Unreachable",
                    f"Immich server connection check failed:\n\n{conn_res.message}\n\n"
                    f"Running immich-go will likely fail because the server cannot be reached.\n\n"
                    f"Do you want to proceed anyway?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                if reply != QMessageBox.StandardButton.Yes:
                    return
                if (
                    getattr(self, "_is_closing", False)
                    or preflight_gen != getattr(self, "_preflight_gen", preflight_gen)
                    or self._current_confirm_profile() != initiating_profile
                ):
                    return
                plan.warnings.insert(
                    0, f"Server pre-flight check failed: {conn_res.message}"
                )

        if validation.warnings:
            for w in validation.warnings:
                if w not in plan.warnings:
                    plan.warnings.insert(0, w)

        dlg = QDialog(self)
        dlg.setWindowTitle("Confirm Execution")
        dlg.setModal(True)
        dlg.resize(700, 520)
        outer = QVBoxLayout(dlg)
        outer.setContentsMargins(22, 20, 22, 20)
        outer.setSpacing(12)

        kicker = QLabel("DRY RUN" if is_dry_run else "LIVE EXECUTION")
        kicker.setObjectName("DlgKicker")
        outer.addWidget(kicker)

        title = QLabel("This is what will run")
        title.setObjectName("DlgTitle")
        outer.addWidget(title)

        desc = QLabel(
            "A dry run simulates the action. No files are changed."
            if is_dry_run
            else "This executes the real command in the embedded Runs terminal."
        )
        desc.setObjectName("DlgDesc")
        desc.setWordWrap(True)
        outer.addWidget(desc)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        body_widget = QWidget()
        layout = QVBoxLayout(body_widget)
        layout.setContentsMargins(0, 4, 4, 4)
        layout.setSpacing(12)

        lbl_cmd = QLabel("COMMAND")
        lbl_cmd.setObjectName("SectionLabel")
        layout.addWidget(lbl_cmd)

        if sys.platform.startswith("win"):
            cmd_str = subprocess.list2cmdline(plan.display_argv)
        else:
            cmd_str = " ".join(shlex.quote(p) for p in plan.display_argv)

        from PySide6.QtGui import QTextDocument, QTextOption

        cmd_block = QPlainTextEdit()
        cmd_block.setObjectName("CmdBlock")
        cmd_block.setPlainText(cmd_str)
        cmd_block.setReadOnly(True)
        measure = QTextDocument()
        measure.setDefaultFont(cmd_block.font())
        opt = QTextOption()
        opt.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        measure.setDefaultTextOption(opt)
        measure.setDocumentMargin(cmd_block.document().documentMargin())
        measure.setPlainText(cmd_str)
        measure.setTextWidth(616)
        measured_h = int(measure.size().height()) + 20
        target_h = min(max(measured_h, 84), 150)
        cmd_block.setMinimumHeight(target_h)
        cmd_block.setMaximumHeight(160)
        layout.addWidget(cmd_block)

        theme = getattr(self, "_applied_theme", None) or "dark"
        if plan.warnings:
            lbl_warn = QLabel("WARNINGS")
            lbl_warn.setObjectName("SectionLabel")
            layout.addWidget(lbl_warn)

            for w in plan.warnings:
                layout.addWidget(make_banner(w, tone="warning", theme=theme))

        # Collapsible technical details (Binary, Env Vars, Flag Sources)
        btn_details = QPushButton(
            "Execution Details (Binary, Environment, Flag Sources)"
        )
        btn_details.setObjectName("CollapseBtn")
        btn_details.setCheckable(True)
        btn_details.setChecked(False)
        btn_details.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_details.setIcon(load_themed_icon("chevron-right", theme))
        layout.addWidget(btn_details)

        details_box = QWidget()
        details_box.setVisible(False)
        d_lay = QVBoxLayout(details_box)
        d_lay.setContentsMargins(0, 4, 0, 0)
        d_lay.setSpacing(10)

        lbl_binary = QLabel("BINARY")
        lbl_binary.setObjectName("SectionLabel")
        d_lay.addWidget(lbl_binary)

        binary_pill = QLabel(plan.binary_path)
        binary_pill.setObjectName("ReadOnlyPathPill")
        binary_pill.setWordWrap(True)
        binary_pill.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        d_lay.addWidget(binary_pill)

        immich_env = {k: v for k, v in plan.env.items() if k.startswith("IMMICH_GO_")}
        if immich_env:
            lbl_env = QLabel("ENVIRONMENT VARIABLES")
            lbl_env.setObjectName("SectionLabel")
            d_lay.addWidget(lbl_env)

            env_lines = []
            for k, v in sorted(immich_env.items()):
                display_v = "********" if is_secret_env_entry(k, v) else v
                env_lines.append(f"{k}={display_v}")

            env_block = QPlainTextEdit()
            env_block.setObjectName("CmdBlock")
            env_block.setPlainText("\n".join(env_lines))
            env_block.setReadOnly(True)
            env_block.setMaximumHeight(80)
            d_lay.addWidget(env_block)

        if plan.emission_log:
            lbl_src = QLabel("FLAG SOURCES")
            lbl_src.setObjectName("SectionLabel")
            d_lay.addWidget(lbl_src)
            src_lines = []
            for entry in plan.emission_log:
                src_lines.append(f"{entry['flag']}  ←  {entry['source']}")
            src_block = QPlainTextEdit()
            src_block.setObjectName("CmdBlock")
            src_block.setPlainText("\n".join(src_lines))
            src_block.setReadOnly(True)
            src_block.setMaximumHeight(100)
            d_lay.addWidget(src_block)

        layout.addWidget(details_box)
        layout.addStretch()

        def _toggle_details(checked: bool) -> None:
            details_box.setVisible(checked)
            btn_details.setIcon(
                load_themed_icon("chevron-down" if checked else "chevron-right", theme)
            )

        btn_details.toggled.connect(_toggle_details)

        scroll.setWidget(body_widget)
        outer.addWidget(scroll, 1)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_copy = QPushButton("Copy Command")
        btn_copy.setCursor(Qt.CursorShape.PointingHandCursor)

        def _copy_cmd() -> None:
            QApplication.clipboard().setText(cmd_str)
            btn_copy.setText("Copied!")
            QTimer.singleShot(1500, lambda: btn_copy.setText("Copy Command"))

        btn_copy.clicked.connect(_copy_cmd)
        btn_row.addWidget(btn_copy)
        btn_row.addStretch()

        btn_cancel = QPushButton("Cancel")
        btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_cancel.clicked.connect(dlg.reject)
        btn_row.addWidget(btn_cancel)

        btn_confirm = QPushButton("Run Preview" if is_dry_run else "Start Execution")
        btn_confirm.setObjectName("BtnRun")
        btn_confirm.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_confirm.setDefault(True)
        btn_confirm.clicked.connect(dlg.accept)
        btn_row.addWidget(btn_confirm)

        outer.addLayout(btn_row)

        self._pending_confirm_dialog = dlg
        try:
            accepted = bool(dlg.exec())
        finally:
            if getattr(self, "_pending_confirm_dialog", None) is dlg:
                self._pending_confirm_dialog = None
        if accepted:
            if (
                getattr(self, "_is_closing", False)
                or preflight_gen != getattr(self, "_preflight_gen", preflight_gen)
                or self._current_confirm_profile() != initiating_profile
            ):
                return
            plan._initiating_profile = initiating_profile  # type: ignore[attr-defined]
            self.run_command(plan)
