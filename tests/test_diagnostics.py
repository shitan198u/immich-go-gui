from unittest.mock import MagicMock

from core.binary_manager import TESTED_IMMICH_GO_VERSION
from gui import ImmichGoGUI


def test_keyring_probe_warning(qapp, monkeypatch):
    """Probe failure during init should surface a warning when keyring is selected."""

    warn = MagicMock()
    monkeypatch.setattr("PySide6.QtWidgets.QMessageBox.warning", warn)
    monkeypatch.setattr(ImmichGoGUI, "check_binary_version", lambda self: None)
    monkeypatch.setattr(ImmichGoGUI, "load_configuration", lambda self: None)
    monkeypatch.setattr(ImmichGoGUI, "_probe_keyring", lambda self: False)

    from PySide6.QtCore import QCoreApplication, QEvent

    gui = ImmichGoGUI()
    gui._conn_test_debounce.stop()
    gui._force_close = True
    gui.close()
    gui.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qapp.processEvents()
    assert warn.called
    assert "keyring" in warn.call_args[0][2].lower()


def test_about_dialog_version_dynamic(gui, monkeypatch):
    captured = {}

    def fake_about(parent, title, text):
        captured["text"] = text

    monkeypatch.setattr("PySide6.QtWidgets.QMessageBox.about", fake_about)
    monkeypatch.setattr("gui.mixins.menu._gui_version", lambda: "9.9.9-test")
    gui.show_about_dialog()
    assert "9.9.9-test" in captured["text"]
    assert f"v{TESTED_IMMICH_GO_VERSION}" in captured["text"]


def test_export_diagnostics_uses_active_profile_and_redacts_log(tmp_path, monkeypatch):
    import os
    import zipfile

    from core.config_manager import save_secrets
    from core.profile_manager import profile_config_path, profile_secrets_path
    from gui.mixins.diagnostics import DiagnosticsMixin

    cfg_root = tmp_path / "cfg"
    monkeypatch.delenv("IMMICH_GO_GUI_CONFIG", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(cfg_root))
    app_dir = cfg_root / "immich-go-gui"
    log_dir = app_dir / "logs"
    log_dir.mkdir(parents=True)

    # Write distinct default vs work profile configs.
    default_cfg = profile_config_path("default")
    default_cfg.parent.mkdir(parents=True, exist_ok=True)
    default_cfg.write_text(
        '[server]\nurl = "https://default.example"\n', encoding="utf-8"
    )
    work_cfg = profile_config_path("work")
    work_cfg.parent.mkdir(parents=True, exist_ok=True)
    work_cfg.write_text(
        '[server]\nurl = "https://bob:pass@work.example"\nmy_key = "leak-me"\n',
        encoding="utf-8",
    )
    save_secrets({"api_key": "super-secret-profile-key"}, profile_secrets_path("work"))

    gui_log = log_dir / "immich-go-gui.log"
    gui_log.write_text(
        "INFO key=super-secret-profile-key url=https://u:p@host.example/x\n",
        encoding="utf-8",
    )
    # Create a newer upload-*.log that must NOT be exported.
    upload_log = log_dir / "upload-2026-01-01-000000-photos.log"
    upload_log.write_text("MONITOR_ONLY_MARKER\n", encoding="utf-8")
    os.utime(gui_log, (1000, 1000))
    os.utime(upload_log, (2000, 2000))

    zip_path = tmp_path / "diag.zip"

    class _Host(DiagnosticsMixin):
        def _session_profile_name(self):
            return "work"

    monkeypatch.setattr(
        "gui.mixins.diagnostics.QFileDialog.getSaveFileName",
        lambda *a, **k: (str(zip_path), "Zip Archives (*.zip)"),
    )
    monkeypatch.setattr("gui.mixins.diagnostics.QMessageBox.information", MagicMock())
    monkeypatch.setattr("gui.mixins.diagnostics.QMessageBox.critical", MagicMock())

    _Host().export_diagnostics()
    assert zip_path.is_file()
    with zipfile.ZipFile(zip_path) as zf:
        exported_cfg = zf.read("config.toml").decode("utf-8")
        exported_log = zf.read("log_tail.txt").decode("utf-8")

    assert "work.example" in exported_cfg
    assert "default.example" not in exported_cfg
    assert "leak-me" not in exported_cfg
    assert "pass" not in exported_cfg
    assert "MONITOR_ONLY_MARKER" not in exported_log
    assert "super-secret-profile-key" not in exported_log
    assert "u:p@" not in exported_log
    assert "***REDACTED***" in exported_log
