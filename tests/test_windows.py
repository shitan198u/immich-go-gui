from pathlib import PureWindowsPath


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
