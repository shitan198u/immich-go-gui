"""Entry-point tests for app.py."""

from dataclasses import replace
from types import SimpleNamespace

import app as app_module
import core.flag_registry as flag_registry_module


def test_exception_hook_installed(monkeypatch):
    logged = []

    class FakeLogger:
        def critical(self, msg, exc_info=None):
            logged.append((msg, exc_info))

    monkeypatch.setattr(app_module.QTimer, "singleShot", lambda *_a, **_k: None)
    monkeypatch.setattr(app_module.sys, "excepthook", lambda *a, **k: None)
    app_module._install_exception_hook(FakeLogger())
    app_module.sys.excepthook(ValueError, ValueError("boom"), None)
    assert logged
    assert logged[0][0] == "Unhandled exception"


def test_run_self_test_success(tmp_path, monkeypatch):
    monkeypatch.setattr(app_module, "default_config_dir", lambda: tmp_path)
    code = app_module.run_self_test()
    assert code == 0
    assert not (tmp_path / ".self-test-write").exists()


def test_run_self_test_failure(monkeypatch):
    def fake_build(*args, **kwargs):
        raise RuntimeError("simulated plan failure")

    monkeypatch.setattr(app_module, "build_plan_from_state", fake_build)
    code = app_module.run_self_test()
    assert code == 1


def test_run_self_test_prints_ok_on_success(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(app_module, "default_config_dir", lambda: tmp_path)
    code = app_module.run_self_test()
    captured = capsys.readouterr()
    assert code == 0
    assert "self-test: ok" in captured.out


def test_run_self_test_empty_registry_fails(monkeypatch, capsys):
    empty_registry = replace(flag_registry_module.REGISTRY, tabs={})
    monkeypatch.setattr(flag_registry_module, "REGISTRY", empty_registry)
    code = app_module.run_self_test()
    captured = capsys.readouterr()
    assert code == 1
    assert "self-test: flag registry empty" in captured.err


def test_run_self_test_plan_with_errors_fails(monkeypatch, capsys):
    fake_plan = SimpleNamespace(errors=["binary path is required"])
    monkeypatch.setattr(app_module, "build_plan_from_state", lambda **kwargs: fake_plan)
    code = app_module.run_self_test()
    captured = capsys.readouterr()
    assert code == 1
    assert "self-test: plan errors:" in captured.err
    assert "binary path is required" in captured.err


def test_run_self_test_config_dir_write_failure(tmp_path, monkeypatch, capsys):
    """default_config_dir pointing at an unwritable location should be caught."""
    blocked_file = tmp_path / "blocked"
    blocked_file.write_text("not a directory", encoding="utf-8")
    monkeypatch.setattr(
        app_module, "default_config_dir", lambda: blocked_file / "config"
    )
    code = app_module.run_self_test()
    captured = capsys.readouterr()
    assert code == 1
    assert "self-test failed:" in captured.err


def test_run_self_test_creates_and_cleans_up_config_dir(tmp_path, monkeypatch):
    cfg_dir = tmp_path / "nested" / "config"
    monkeypatch.setattr(app_module, "default_config_dir", lambda: cfg_dir)
    code = app_module.run_self_test()
    assert code == 0
    assert cfg_dir.is_dir()
    assert not (cfg_dir / ".self-test-write").exists()


def test_run_terminal_smoke_test_success(monkeypatch, capsys):
    from core.terminal_launcher import LaunchResult

    monkeypatch.setenv("SMOKE_INHERITED_ENV", "kept")
    seen_env: dict[str, str] = {}

    def fake_launch(command, env, lock_path):
        import subprocess

        seen_env.update(env)
        # Directly run the helper script to simulate terminal execution
        subprocess.run(command, check=True)
        return LaunchResult(ok=True, message="mocked launch", pid=999999)

    monkeypatch.setattr("core.terminal_launcher.launch_external_terminal", fake_launch)
    code = app_module.run_terminal_smoke_test(timeout_seconds=5.0)
    captured = capsys.readouterr()
    assert code == 0
    assert "smoke-test-terminal: ok" in captured.out
    assert seen_env.get("IMMICH_GO_GUI_HEADLESS") == "1"
    assert seen_env.get("SMOKE_INHERITED_ENV") == "kept"


def test_run_terminal_smoke_test_launch_failure(tmp_path, monkeypatch, capsys):
    from core.terminal_launcher import LaunchResult

    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(tmp_path / "config.toml"))
    monkeypatch.setattr(
        "core.terminal_launcher.launch_external_terminal",
        lambda command, env, lock_path: LaunchResult(
            ok=False, message="terminal not found"
        ),
    )
    code = app_module.run_terminal_smoke_test(timeout_seconds=1.0)
    captured = capsys.readouterr()
    assert code == 1
    assert "failed to launch terminal: terminal not found" in captured.err
    assert not list((tmp_path / "locks").glob("*.lock"))


def test_run_terminal_smoke_test_timeout(monkeypatch, capsys):
    from core.terminal_launcher import LaunchResult

    # Simulate terminal launch that never executes the command
    monkeypatch.setattr(
        "core.terminal_launcher.launch_external_terminal",
        lambda command, env, lock_path: LaunchResult(
            ok=True, message="mocked launch", pid=999999
        ),
    )
    code = app_module.run_terminal_smoke_test(timeout_seconds=0.1)
    captured = capsys.readouterr()
    assert code == 1
    assert "timed out after" in captured.err


def test_run_terminal_smoke_test_darwin_closes_only_new_windows(
    tmp_path, monkeypatch, capsys
):
    from core.terminal_launcher import LaunchResult

    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(tmp_path / "config.toml"))
    monkeypatch.setattr(app_module.sys, "platform", "darwin")
    window_snapshots = iter([{101}, {101, 202}])
    closed_calls: list[set[int]] = []

    monkeypatch.setattr(
        app_module, "_get_macos_terminal_window_ids", lambda: next(window_snapshots)
    )
    monkeypatch.setattr(
        app_module,
        "_close_macos_terminal_windows",
        lambda ids: closed_calls.append(ids),
    )

    def fake_launch(command, env, lock_path):
        helper = app_module.Path(command[0])
        sentinel = helper.parent / "sentinel.txt"
        content = helper.read_text(encoding="utf-8")
        token = content.split('"')[1]
        sentinel.write_text(f"{token}\n", encoding="utf-8")
        return LaunchResult(ok=True, message="mocked darwin", pid=None)

    monkeypatch.setattr("core.terminal_launcher.launch_external_terminal", fake_launch)
    code = app_module.run_terminal_smoke_test(timeout_seconds=2.0)
    captured = capsys.readouterr()
    assert code == 0
    assert "smoke-test-terminal: ok" in captured.out
    assert closed_calls == [{202}]


def test_close_macos_terminal_windows_uses_argv_and_never_quits(monkeypatch):
    import subprocess

    monkeypatch.setattr(app_module.sys, "platform", "darwin")
    calls: list[list[str]] = []

    def fake_run(cmd, **_kwargs):
        calls.append(cmd)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    app_module._close_macos_terminal_windows({202})
    assert len(calls) == 1
    assert calls[0][0] == "osascript"
    assert calls[0][-1] == "202"
    joined = " ".join(calls[0])
    assert "to quit" not in joined
    assert "close (every window whose id" in joined


def test_run_gui_smoke_test_success(qapp, monkeypatch, capsys, tmp_path):
    import os

    monkeypatch.delenv("IMMICH_GO_GUI_CONFIG", raising=False)
    monkeypatch.delenv("IMMICH_GO_GUI_HEADLESS", raising=False)

    shot_path = tmp_path / "smoke.png"
    code = app_module.run_gui_smoke_test(duration_ms=10, screenshot_path=shot_path)
    captured = capsys.readouterr()
    assert code == 0
    assert "smoke-test-gui: ok" in captured.out
    assert shot_path.is_file()
    assert shot_path.stat().st_size > 0
    assert "IMMICH_GO_GUI_CONFIG" not in os.environ
    assert "IMMICH_GO_GUI_HEADLESS" not in os.environ


def test_run_gui_smoke_test_failure(qapp, monkeypatch, capsys):
    import os

    monkeypatch.delenv("IMMICH_GO_GUI_CONFIG", raising=False)
    monkeypatch.setattr(
        app_module,
        "ImmichGoGUI",
        lambda: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    code = app_module.run_gui_smoke_test(duration_ms=10)
    captured = capsys.readouterr()
    assert code == 1
    assert "smoke-test-gui failed: boom" in captured.err
    assert "IMMICH_GO_GUI_CONFIG" not in os.environ


class _DummySmokeWindow:
    """Lightweight window stub for testing smoke error/excepthook handling quickly."""

    def __init__(self) -> None:
        self._force_close = False

    def show(self) -> None:
        pass

    def close(self) -> None:
        pass

    def deleteLater(self) -> None:
        pass


def test_run_gui_smoke_test_fails_on_qt_critical_msg(qapp, monkeypatch, capsys):
    from PySide6.QtCore import qCritical

    monkeypatch.setattr(app_module, "ImmichGoGUI", _DummySmokeWindow)

    def fake_exercise(_window, _app, screenshot_path=None):
        qCritical("synthetic critical qt failure")

    monkeypatch.setattr(app_module, "_exercise_gui_smoke", fake_exercise)
    code = app_module.run_gui_smoke_test(duration_ms=10)
    captured = capsys.readouterr()
    assert code == 1
    assert "synthetic critical qt failure" in captured.err


def test_run_gui_smoke_test_fails_on_uncaught_excepthook(qapp, monkeypatch):
    import sys

    prev_hook = sys.excepthook
    seen_forwarded: list[str] = []
    monkeypatch.setattr(app_module, "ImmichGoGUI", _DummySmokeWindow)
    monkeypatch.setattr(
        sys,
        "excepthook",
        lambda exc_type, exc_val, _tb: seen_forwarded.append(str(exc_val)),
    )

    def fake_exercise(_window, _app, screenshot_path=None):
        try:
            raise ValueError("slot boom")
        except ValueError as exc:
            sys.excepthook(type(exc), exc, exc.__traceback__)

    monkeypatch.setattr(app_module, "_exercise_gui_smoke", fake_exercise)
    code = app_module.run_gui_smoke_test(duration_ms=10)
    assert code == 1
    assert seen_forwarded == ["slot boom"]
    monkeypatch.setattr(sys, "excepthook", prev_hook)


def test_parse_smoke_screenshot_arg(monkeypatch):
    monkeypatch.delenv("IMMICH_GO_GUI_SMOKE_SCREENSHOT", raising=False)
    assert (
        app_module._parse_smoke_screenshot_arg(["app.py", "--smoke-test-gui"]) is None
    )
    assert (
        app_module._parse_smoke_screenshot_arg(
            ["app.py", "--smoke-test-gui", "--smoke-screenshot", "/tmp/a.png"]
        )
        == "/tmp/a.png"
    )
    assert (
        app_module._parse_smoke_screenshot_arg(
            ["app.py", "--smoke-screenshot=/tmp/b.png"]
        )
        == "/tmp/b.png"
    )


def test_run_gui_smoke_test_waits_for_threadpool_before_cleanup(qapp, monkeypatch):
    import os
    import time

    from PySide6.QtCore import QRunnable, QThreadPool

    monkeypatch.delenv("IMMICH_GO_GUI_CONFIG", raising=False)
    monkeypatch.setattr(app_module, "ImmichGoGUI", _DummySmokeWindow)

    dir_existed_at_task_end: list[bool] = []

    class _DelayedTask(QRunnable):
        def run(self) -> None:
            cfg_env = os.environ.get("IMMICH_GO_GUI_CONFIG", "")
            cfg_dir = app_module.Path(cfg_env).parent if cfg_env else None
            time.sleep(0.08)
            dir_existed_at_task_end.append(bool(cfg_dir and cfg_dir.is_dir()))

    def fake_exercise(_window, _app, screenshot_path=None):
        QThreadPool.globalInstance().start(_DelayedTask())

    monkeypatch.setattr(app_module, "_exercise_gui_smoke", fake_exercise)
    code = app_module.run_gui_smoke_test(duration_ms=5)
    assert code == 0
    assert dir_existed_at_task_end == [True]
