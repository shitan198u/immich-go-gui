from pathlib import PureWindowsPath

from core.process_tracker import (
    create_lock,
    is_lock_active,
    read_lock,
    release_lock,
    scan_locks,
)


def test_process_tracker_lifecycle(tmp_path, monkeypatch):
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(tmp_path / "config.toml"))

    lock_path = create_lock(
        tab_key="upload-folder",
        command_summary="upload from-folder",
        binary_path="./immich-go",
    )
    assert lock_path.exists()

    lock = read_lock(lock_path)
    assert lock is not None
    assert lock.tab_key == "upload-folder"

    assert is_lock_active(lock_path) is True
    assert len(scan_locks()) == 1

    release_lock(lock_path)
    assert lock_path.exists() is False
    assert len(scan_locks()) == 0


def test_windows_stale_lock_on_closed_terminal(tmp_path, monkeypatch):
    """Regression test: closing the process must mark the lock stale even when
    an orphan heartbeat file keeps updating."""
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(tmp_path / "config.toml"))
    monkeypatch.setattr("core.process_tracker.sys.platform", "win32")
    monkeypatch.setattr("core.process_tracker._is_process_alive", lambda pid: False)
    from core.process_tracker import update_lock

    l_path = create_lock("upload-folder", "upload", "./immich-go")
    update_lock(
        l_path,
        terminal_pid=999999,
        started_at="2020-01-01T00:00:00+00:00",
    )
    hb_path = l_path.with_suffix(".heartbeat")
    hb_path.write_text("", encoding="utf-8")

    assert is_lock_active(l_path) is False
    release_lock(l_path)


def test_is_process_alive_win32_still_active(monkeypatch):
    """Cover win32 ctypes OpenProcess / GetExitCodeProcess path in _is_process_alive."""
    monkeypatch.setattr("core.process_tracker.sys.platform", "win32")

    class FakeKernel32:
        STILL_ACTIVE = 259

        def OpenProcess(self, access, inherit, pid):
            return 42 if pid == 1234 else 0

        def GetExitCodeProcess(self, handle, exit_code_ref):
            exit_code_ref._obj.value = self.STILL_ACTIVE
            return 1

        def CloseHandle(self, handle):
            return 1

    import ctypes

    fake_windll = type("windll", (), {})()
    fake_windll.kernel32 = FakeKernel32()
    monkeypatch.setattr(ctypes, "windll", fake_windll, raising=False)

    from core.process_tracker import _is_process_alive

    assert _is_process_alive(1234) is True
    assert _is_process_alive(9999) is False
    assert _is_process_alive(None) is False


class TestWindowsPathParsing:
    """Pure path logic tests for Windows filenames and drives."""

    def test_binary_filename_win32(self):
        win_p = PureWindowsPath(r"C:\Users\me\.immich-go-gui\bin\0.32.0\immich-go.exe")
        assert win_p.name == "immich-go.exe"
        assert win_p.stem == "immich-go"
        assert win_p.suffix == ".exe"


def test_build_windows_startup_command_compiled_vs_source(tmp_path):
    from gui.main_window import build_windows_startup_command

    exe = r"C:\Program Files\Immich-Go GUI\Immich-Go-GUI.exe"
    compiled_cmd = build_windows_startup_command(executable=exe, is_compiled=True)
    assert compiled_cmd == f'"{exe}"'
    assert "app.py" not in compiled_cmd

    script = tmp_path / "app.py"
    source_cmd = build_windows_startup_command(
        executable=r"C:\Python313\python.exe",
        is_compiled=False,
        app_script=script,
    )
    assert source_cmd == f'"C:\\Python313\\python.exe" "{script}"'


def test_build_windows_startup_command_detects_module_compiled(monkeypatch):
    import gui.main_window as mw

    exe = r"C:\Program Files\Immich-Go GUI\Immich-Go-GUI.exe"
    monkeypatch.setitem(mw.__dict__, "__compiled__", True)
    assert mw.build_windows_startup_command(executable=exe) == f'"{exe}"'


def test_naive_started_at_timestamp_does_not_raise_in_is_lock_active(
    tmp_path, monkeypatch
):
    from datetime import UTC, datetime

    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(tmp_path / "config.toml"))
    monkeypatch.setattr("core.process_tracker._is_process_alive", lambda _pid: False)
    from core.process_tracker import update_lock

    l_path = create_lock("upload-folder", "upload", "./immich-go")
    update_lock(l_path, started_at=datetime.now(UTC).replace(tzinfo=None).isoformat())
    try:
        assert is_lock_active(l_path) is True
    finally:
        release_lock(l_path)
