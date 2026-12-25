"""Unit tests for core.run_engine, core.run_history, and alacritty_pty."""

from __future__ import annotations

import sys
import time
from pathlib import Path

import alacritty_pty
import pytest

from core.config_manager import load_config
from core.models import CommandPlan, RunRecord, RunStatus
from core.run_engine import RunController, prepare_pty_environment
from core.run_history import (
    clear_run_history,
    delete_run_record,
    load_run_history,
    read_run_log,
    rebase_run_history_profile,
    reconcile_interrupted_runs,
    save_run_log,
    upsert_run_record,
)


def test_alacritty_pty_virtual_truecolor_search_and_export() -> None:
    session = alacritty_pty.PtySession.new_virtual(cols=60, rows=8, scrollback=100)
    session.feed_bytes(
        b"\x1b[38;2;79;179;164mTealText\x1b[0m plain\r\n"
        b"line2\r\nline3\r\nline4\r\nline5\r\nline6\r\nline7\r\nline8\r\nline9\r\n"
    )
    snap = session.snapshot()
    assert snap.cols == 60
    assert snap.rows == 8
    first_text = session.export_plain_text(True)
    assert "TealText plain" in first_text
    assert "line9" in first_text
    matches = session.search_text("tealtext")
    assert matches == [(0, 0, 8)]


def test_run_controller_executes_real_pty_and_persists_redacted_log(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(tmp_path / "config.toml"))
    secret = "super-secret-api-key-987"
    if sys.platform.startswith("win"):
        script = tmp_path / "emit.bat"
        script.write_text(
            "@echo hello %IMMICH_GO_UPLOAD_API_KEY%\r\n", encoding="utf-8"
        )
        bin_path = "cmd.exe"
        argv = ["/c", str(script)]
    else:
        script = tmp_path / "emit.sh"
        script.write_text(
            '#!/bin/sh\necho "token=$IMMICH_GO_UPLOAD_API_KEY"\n', encoding="utf-8"
        )
        script.chmod(0o755)
        bin_path = str(script)
        argv = ["--upload"]

    plan = CommandPlan(
        argv=argv,
        env={"IMMICH_GO_UPLOAD_API_KEY": secret},
        display_argv=[bin_path, *argv],
        tab_key="archive-folder",
        dry_run=False,
        binary_path=bin_path,
    )
    dest_dir = tmp_path / "archive-out"
    dest_dir.mkdir()
    ctrl = RunController.start(plan, destination_path=str(dest_dir))

    deadline = time.time() + 5.0
    finished = None
    while time.time() < deadline:
        finished = ctrl.poll()
        if finished is not None:
            break
        time.sleep(0.03)

    assert finished is not None
    assert finished.status == RunStatus.SUCCEEDED
    assert finished.exit_code == 0
    assert finished.destination_path == str(dest_dir)
    saved_log = read_run_log(finished)
    assert "token=***REDACTED***" in saved_log or "***REDACTED***" in saved_log
    assert secret not in saved_log


def test_run_controller_cancel_stops_running_pty(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(tmp_path / "config.toml"))
    if sys.platform.startswith("win"):
        bin_path = "cmd.exe"
        argv = ["/c", "ping -n 30 127.0.0.1 >nul"]
    else:
        bin_path = "/bin/sh"
        argv = ["-c", "echo STARTED; sleep 30"]

    plan = CommandPlan(
        argv=argv,
        env={},
        display_argv=[bin_path, *argv],
        tab_key="upload-folder",
        dry_run=True,
        binary_path=bin_path,
    )
    ctrl = RunController.start(plan)
    time.sleep(0.15)
    assert ctrl.session.is_running()
    finished = ctrl.cancel(grace_ms=400)
    assert finished is not None
    assert finished.status == RunStatus.CANCELLED
    assert ctrl.finished is True


def test_run_history_pruning_delete_clear_and_reconcile(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(tmp_path / "config.toml"))

    for idx in range(5):
        log_file = save_run_log(f"run_{idx}", f"log line {idx}", profile_name="default")
        rec = RunRecord(
            run_id=f"run_{idx}",
            profile_name="default",
            tab_key="upload-folder",
            dry_run=(idx % 2 == 0),
            status=RunStatus.RUNNING if idx == 4 else RunStatus.SUCCEEDED,
            display_command=f"immich-go upload {idx}",
            started_at=f"2026-01-0{idx + 1}T00:00:00+00:00",
            log_path=str(log_file),
        )
        upsert_run_record(rec, max_entries=3)

    history = load_run_history("default")
    assert [r.run_id for r in history] == ["run_4", "run_3", "run_2"]
    assert not (tmp_path / "profiles" / "default" / "runs" / "run_0.log").exists()
    assert not (tmp_path / "profiles" / "default" / "runs" / "run_1.log").exists()

    recovered = reconcile_interrupted_runs("default")
    assert recovered == 1
    assert load_run_history("default")[0].status == RunStatus.INTERRUPTED

    assert delete_run_record("run_3", "default") is True
    assert delete_run_record("does-not-exist", "default") is False
    assert [r.run_id for r in load_run_history("default")] == ["run_4", "run_2"]

    cleared = clear_run_history("default")
    assert cleared == 2
    assert load_run_history("default") == []


def test_legacy_preferred_terminal_config_is_safely_ignored(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(tmp_path / "config.toml"))
    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text(
        'schema_version = 3\n\n[general]\ntheme = "dark"\npreferred_terminal = "konsole"\n',
        encoding="utf-8",
    )
    cfg = load_config(path=cfg_path)
    assert cfg.theme_mode == "dark"
    assert not hasattr(cfg, "preferred_terminal")


def test_poll_preserves_alt_screen_on_normal_exit(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(tmp_path / "config.toml"))
    session = alacritty_pty.PtySession.new_virtual(cols=80, rows=12, scrollback=100)
    record = RunRecord(
        run_id="alt_norm_1",
        profile_name="default",
        tab_key="upload-folder",
        dry_run=False,
        status=RunStatus.RUNNING,
        display_command="immich-go upload from-folder /tmp",
        started_at="2026-01-01T00:00:00+00:00",
    )

    state: dict[str, int | None] = {"exit": None}

    class _SessionProxy:
        def __getattr__(self, name: str):
            return getattr(session, name)

        def poll_exit(self) -> int | None:
            return state["exit"]

    ctrl = RunController(
        record=record,
        session=_SessionProxy(),
        secret_values=[],
        monotonic_start=time.monotonic(),
    )

    # First poll sees Bubbletea alt-screen frame before child exits
    session.feed_bytes(b"\x1b[?1049h\x1b[2J\x1b[HUpload completed summary")
    assert ctrl.poll() is None

    # Child leaves alt-screen and prints final report before exiting cleanly
    session.feed_bytes(b"\x1b[?1049lAsset Tracking Report")
    state["exit"] = 0
    done = ctrl.poll()
    assert done is not None and done.status == RunStatus.SUCCEEDED
    saved = read_run_log(done)
    assert "Asset Tracking Report" in saved
    assert "Upload completed summary" in saved


def test_prepare_pty_environment_restores_ld_library_path_after_plan_env(
    monkeypatch,
) -> None:
    monkeypatch.setenv("LD_LIBRARY_PATH", "/tmp/appimage/usr/lib")
    monkeypatch.setenv("IMMICH_GO_GUI_ORIG_LD_LIBRARY_PATH", "/usr/lib/orig")
    env = prepare_pty_environment(
        {"LD_LIBRARY_PATH": "/tmp/appimage/usr/lib", "CUSTOM_KEY": "val"}
    )
    assert env["LD_LIBRARY_PATH"] == "/usr/lib/orig"
    assert "IMMICH_GO_GUI_ORIG_LD_LIBRARY_PATH" not in env
    assert env["CUSTOM_KEY"] == "val"


def test_poll_retries_persistence_without_losing_secrets(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(tmp_path / "config.toml"))
    session = alacritty_pty.PtySession.new_virtual(cols=80, rows=10, scrollback=100)
    session.feed_bytes(b"key=super_secret_value\r\n")
    record = RunRecord(
        run_id="retry_1",
        profile_name="default",
        tab_key="upload-folder",
        dry_run=False,
        status=RunStatus.RUNNING,
        display_command="immich-go upload from-folder /tmp",
        started_at="2026-01-01T00:00:00+00:00",
    )

    class _DoneProxy:
        def __getattr__(self, name: str):
            return getattr(session, name)

        def poll_exit(self) -> int:
            return 0

    ctrl = RunController(
        record=record,
        session=_DoneProxy(),
        secret_values=["super_secret_value"],
        monotonic_start=time.monotonic(),
    )

    calls = {"fail": True}
    orig_save = save_run_log

    def flaky_save(run_id: str, content: str, profile_name: str | None = None):
        if calls["fail"]:
            calls["fail"] = False
            raise OSError("disk full")
        return orig_save(run_id, content, profile_name=profile_name)

    monkeypatch.setattr("core.run_engine.save_run_log", flaky_save)

    assert ctrl.poll() is None
    assert not ctrl.finished

    done = ctrl.poll()
    assert done is not None and ctrl.finished
    assert done.status == RunStatus.SUCCEEDED
    saved = read_run_log(done)
    assert "super_secret_value" not in saved
    assert "***REDACTED***" in saved


def test_reconcile_skips_live_owner_pid_and_rebase_updates_renamed_profile(
    tmp_path: Path, monkeypatch
) -> None:
    import os

    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(tmp_path / "config.toml"))
    live = RunRecord(
        run_id="live_other",
        profile_name="alpha",
        tab_key="stack",
        dry_run=True,
        status=RunStatus.RUNNING,
        display_command="immich-go stack",
        started_at="2026-01-01T00:00:00+00:00",
        owner_pid=os.getpid(),
    )
    dead = RunRecord(
        run_id="dead_other",
        profile_name="alpha",
        tab_key="stack",
        dry_run=True,
        status=RunStatus.RUNNING,
        display_command="immich-go stack",
        started_at="2026-01-01T00:00:00+00:00",
        owner_pid=9999999,
    )
    log_file = save_run_log("live_other", "hello", profile_name="alpha")
    live.log_path = str(log_file)
    upsert_run_record(live)
    upsert_run_record(dead)

    changed = reconcile_interrupted_runs("alpha")
    assert changed == 1
    reloaded = {r.run_id: r for r in load_run_history("alpha")}
    assert reloaded["live_other"].status == RunStatus.RUNNING
    assert reloaded["dead_other"].status == RunStatus.INTERRUPTED

    from core.profile_manager import profile_dir

    profile_dir("alpha").rename(profile_dir("beta"))
    rebase_run_history_profile("alpha", "beta")
    rebased = {r.run_id: r for r in load_run_history("beta")}
    assert rebased["live_other"].profile_name == "beta"
    assert "beta" in rebased["live_other"].log_path
    assert Path(rebased["live_other"].log_path).is_file()


def test_read_paths_do_not_create_runs_directory(tmp_path: Path, monkeypatch) -> None:
    from core.run_history import history_file_path, profile_runs_dir

    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(tmp_path / "config.toml"))

    runs_dir = profile_runs_dir("ghost")
    assert not runs_dir.exists()
    assert not history_file_path("ghost").exists()

    assert load_run_history("ghost") == []
    assert (
        read_run_log(
            RunRecord(
                run_id="r0",
                profile_name="ghost",
                tab_key="stack",
                dry_run=True,
                status=RunStatus.SUCCEEDED,
                display_command="immich-go stack",
                started_at="2026-01-01T00:00:00+00:00",
            )
        )
        == ""
    )
    assert reconcile_interrupted_runs("ghost") == 0
    rebase_run_history_profile("ghost", "ghost_new")
    assert delete_run_record("r0", "ghost") is False
    assert clear_run_history("ghost") == 0

    assert not runs_dir.exists()
    assert not profile_runs_dir("ghost_new").exists()

    log_path = save_run_log("r1", "line 1", profile_name="ghost")
    assert runs_dir.is_dir()
    assert log_path.is_file()
    upsert_run_record(
        RunRecord(
            run_id="r1",
            profile_name="ghost",
            tab_key="stack",
            dry_run=True,
            status=RunStatus.SUCCEEDED,
            display_command="immich-go stack",
            started_at="2026-01-01T00:00:00+00:00",
            log_path=str(log_path),
        )
    )
    hist_path = history_file_path("ghost")
    assert hist_path.is_file()
    if not sys.platform.startswith("win"):
        assert (log_path.stat().st_mode & 0o777) == 0o600
        assert (hist_path.stat().st_mode & 0o777) == 0o600


def test_start_reserves_history_before_spawn_and_rolls_back_on_error(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(tmp_path / "config.toml"))
    plan = CommandPlan(
        argv=["--dry-run", "stack"],
        env={},
        display_argv=["immich-go", "--dry-run", "stack"],
        tab_key="stack",
        dry_run=True,
        binary_path="./immich-go",
    )

    def _boom_save(_record: RunRecord, **_kwargs) -> None:
        raise OSError("history unwritable")

    spawned = {"count": 0}

    def _fake_factory(**_kwargs):
        spawned["count"] += 1
        raise RuntimeError("spawn failed")

    monkeypatch.setattr("core.run_engine.upsert_run_record", _boom_save)
    with pytest.raises(OSError, match="history unwritable"):
        RunController.start(plan, session_factory=_fake_factory)
    assert spawned["count"] == 0

    monkeypatch.undo()
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(tmp_path / "config.toml"))
    with pytest.raises(RuntimeError, match="spawn failed"):
        RunController.start(plan, session_factory=_fake_factory)
    assert load_run_history() == []


def test_poll_stages_final_status_across_retry_even_after_cancel(
    tmp_path: Path, monkeypatch
) -> None:
    import time

    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(tmp_path / "config.toml"))
    session = alacritty_pty.PtySession.new_virtual(cols=80, rows=10, scrollback=100)
    session.feed_bytes(b"done\r\n")

    class _DoneSession:
        def __getattr__(self, name: str):
            return getattr(session, name)

        def poll_exit(self) -> int:
            return 0

        def process_id(self):
            return None

        def terminate(self, _grace_ms: int = 1500) -> None:
            return None

    record = RunRecord(
        run_id="stage_retry_1",
        profile_name="default",
        tab_key="stack",
        dry_run=True,
        status=RunStatus.RUNNING,
        display_command="immich-go stack",
        started_at="2026-01-01T00:00:00+00:00",
    )
    ctrl = RunController(
        record=record,
        session=_DoneSession(),
        secret_values=[],
        monotonic_start=time.monotonic(),
    )

    fail_save = {"flag": True}
    orig_save = save_run_log

    def _flaky_save(run_id: str, content: str, profile_name: str | None = None):
        if fail_save["flag"]:
            fail_save["flag"] = False
            raise OSError("temporary write error")
        return orig_save(run_id, content, profile_name=profile_name)

    monkeypatch.setattr("core.run_engine.save_run_log", _flaky_save)

    assert ctrl.poll() is None
    finished = ctrl.cancel()
    assert finished is not None
    assert finished.status == RunStatus.SUCCEEDED
    assert finished.exit_code == 0


def test_reconcile_rejects_reused_pid_with_mismatched_start_time(
    tmp_path: Path, monkeypatch
) -> None:
    import os

    from core.run_history import process_start_time

    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(tmp_path / "config.toml"))
    real_start = process_start_time(os.getpid())
    if real_start is None:
        pytest.skip("psutil process creation time unavailable")

    reused = RunRecord(
        run_id="reused_pid",
        profile_name="alpha",
        tab_key="stack",
        dry_run=True,
        status=RunStatus.RUNNING,
        display_command="immich-go stack",
        started_at="2026-01-01T00:00:00+00:00",
        owner_pid=os.getpid(),
        owner_start_time=real_start - 120.0,
    )
    same = RunRecord(
        run_id="same_owner",
        profile_name="alpha",
        tab_key="stack",
        dry_run=True,
        status=RunStatus.RUNNING,
        display_command="immich-go stack",
        started_at="2026-01-01T00:00:00+00:00",
        owner_pid=os.getpid(),
        owner_start_time=real_start,
    )
    upsert_run_record(reused)
    upsert_run_record(same)

    changed = reconcile_interrupted_runs("alpha")
    assert changed == 1
    by_id = {r.run_id: r for r in load_run_history("alpha")}
    assert by_id["reused_pid"].status == RunStatus.INTERRUPTED
    assert by_id["same_owner"].status == RunStatus.RUNNING


def test_clear_run_history_saves_before_deleting_logs(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(tmp_path / "config.toml"))
    log_path = save_run_log("keep_me", "transcript", profile_name="default")
    upsert_run_record(
        RunRecord(
            run_id="keep_me",
            profile_name="default",
            tab_key="stack",
            dry_run=True,
            status=RunStatus.SUCCEEDED,
            display_command="immich-go stack",
            started_at="2026-01-01T00:00:00+00:00",
            log_path=str(log_path),
        )
    )

    def _boom_save(_records, _profile=None):
        raise OSError("cannot save history")

    monkeypatch.setattr("core.run_history._save_history_list", _boom_save)
    with pytest.raises(OSError, match="cannot save history"):
        clear_run_history("default")
    assert log_path.is_file()


def test_rename_profile_blocks_live_run_and_strict_rebase_error(
    tmp_path: Path, monkeypatch
) -> None:
    import os

    from core.profile_manager import create_profile, rename_profile
    from core.run_history import history_file_path, process_start_time

    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(tmp_path / "config.toml"))
    create_profile("alpha")
    live = RunRecord(
        run_id="live_rename",
        profile_name="alpha",
        tab_key="stack",
        dry_run=True,
        status=RunStatus.RUNNING,
        display_command="immich-go stack",
        started_at="2026-01-01T00:00:00+00:00",
        owner_pid=os.getpid(),
        owner_start_time=process_start_time(os.getpid()),
    )
    upsert_run_record(live)
    with pytest.raises(RuntimeError, match="still active"):
        rename_profile("alpha", "beta")

    # Strict load raises on corrupt existing history file
    hist = history_file_path("alpha")
    hist.write_text("{{not toml", encoding="utf-8")
    with pytest.raises(OSError, match="Failed to read run history"):
        load_run_history("alpha", strict=True)


def test_upsert_run_record_uses_strict_read_and_preserves_existing_history(
    tmp_path: Path, monkeypatch
) -> None:
    from core.run_history import history_file_path

    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(tmp_path / "config.toml"))
    first = RunRecord(
        run_id="keep_history",
        profile_name="default",
        tab_key="stack",
        dry_run=True,
        status=RunStatus.SUCCEEDED,
        display_command="immich-go stack",
        started_at="2026-01-01T00:00:00+00:00",
    )
    upsert_run_record(first)
    hist_path = history_file_path("default")
    original_bytes = hist_path.read_bytes()

    monkeypatch.setattr(
        "tomllib.loads", lambda _s: (_ for _ in ()).throw(OSError("EIO"))
    )
    second = RunRecord(
        run_id="new_run",
        profile_name="default",
        tab_key="stack",
        dry_run=True,
        status=RunStatus.RUNNING,
        display_command="immich-go stack",
        started_at="2026-01-01T00:01:00+00:00",
    )
    with pytest.raises(OSError, match="Failed to read run history"):
        upsert_run_record(second)
    assert hist_path.read_bytes() == original_bytes


def test_cancel_skips_fallback_kill_when_child_pid_identity_mismatched(
    monkeypatch,
) -> None:
    from types import SimpleNamespace

    terminated_pids: list[int] = []

    class _FakeChild:
        def __init__(self, pid: int, create_time_val: float) -> None:
            self.pid = pid
            self._ct = create_time_val

        def create_time(self) -> float:
            return self._ct

        def terminate(self) -> None:
            terminated_pids.append(self.pid)

        def kill(self) -> None:
            terminated_pids.append(self.pid)

    class _FakeParent:
        def __init__(self, pid: int) -> None:
            self.pid = pid

        def create_time(self) -> float:
            return 2000.0  # Recycled PID has newer create_time than captured 1000.0

        def children(self, recursive: bool = True) -> list[object]:
            return [_FakeChild(9999, 2001.0)]

        def terminate(self) -> None:
            terminated_pids.append(self.pid)

        def kill(self) -> None:
            terminated_pids.append(self.pid)

    fake_psutil = SimpleNamespace(
        Process=lambda pid: _FakeParent(pid),
        wait_procs=lambda procs, timeout=0.5: ([], []),
    )
    monkeypatch.setitem(__import__("sys").modules, "psutil", fake_psutil)
    monkeypatch.setattr("core.run_engine.process_start_time", lambda _pid: 1000.0)

    class _ExitedSession:
        def process_id(self) -> int:
            return 42424

        def terminate(self, _grace_ms: int = 1500) -> None:
            return None

        def poll_exit(self) -> int:
            return 0

        def export_plain_text(self, _trim: bool = True) -> str:
            return ""

        def revision(self) -> int:
            return 1

        def snapshot(self) -> object:
            return SimpleNamespace(alt_screen=False)

    record = RunRecord(
        run_id="pid_reuse",
        profile_name="default",
        tab_key="stack",
        dry_run=True,
        status=RunStatus.RUNNING,
        display_command="immich-go stack",
        started_at="2026-01-01T00:00:00+00:00",
    )
    ctrl = RunController(
        record=record,
        session=_ExitedSession(),
        secret_values=[],
        monotonic_start=time.monotonic(),
    )
    # Prevent upsert/save side effects during cancel
    monkeypatch.setattr("core.run_engine.upsert_run_record", lambda _rec: None)
    ctrl.cancel()
    assert terminated_pids == []


def test_extract_secret_env_values_and_sensitive_key_predicate() -> None:
    from core.binary_manager import is_sensitive_child_env_key, strip_sensitive_env_keys
    from core.run_engine import extract_secret_env_values, load_alacritty_pty

    assert is_sensitive_child_env_key("GITHUB_TOKEN") is True
    assert is_sensitive_child_env_key("IMMICH_GO_GUI_API_KEY") is True
    assert is_sensitive_child_env_key("PATH") is False

    env = {"GITHUB_TOKEN": "tok", "IMMICH_GO_SERVER": "http://localhost:2283"}
    strip_sensitive_env_keys(env)
    assert "GITHUB_TOKEN" not in env
    assert env["IMMICH_GO_SERVER"] == "http://localhost:2283"

    secrets = extract_secret_env_values(
        {
            "IMMICH_GO_UPLOAD_FROM_FOLDER_API_KEY": "dummy-placeholder-1",
            "CUSTOM_TOKEN": "dummy-placeholder-1",
            "OTHER_SECRET": "dummy-placeholder-2",
            "EXAMPLE_PASSWORD": "dummy-placeholder-3",
            "IMMICH_GO_SERVER": "http://127.0.0.1:2283",
            "EMPTY_KEY": "",
        }
    )
    assert secrets == [
        "dummy-placeholder-1",
        "dummy-placeholder-2",
        "dummy-placeholder-3",
    ]
    assert hasattr(load_alacritty_pty(), "PtySession")


def test_extract_secret_env_values_includes_url_credentials() -> None:
    from core.run_engine import extract_secret_env_values

    proxy_url = "http://user:pass@proxy.example:8080"
    values = extract_secret_env_values(
        {
            "HTTP_PROXY": proxy_url,
            "IMMICH_GO_SERVER": "http://127.0.0.1:2283",
            "NO_PROXY": "localhost,127.0.0.1",
        }
    )
    assert values == [proxy_url]


def test_alt_screen_frame_masks_trailing_secret_prefix(monkeypatch) -> None:
    from types import SimpleNamespace

    from core.run_engine import RunController, redact_trailing_secret_prefixes

    dummy_val = "DUMMY_MARKER_98765"
    assert (
        redact_trailing_secret_prefixes("value=DUMMY_MAR\n", [dummy_val])
        == "value=***REDACTED***\n"
    )
    assert (
        redact_trailing_secret_prefixes("token=DUMMY_MARK\nstatus=ready", [dummy_val])
        == "token=***REDACTED***\nstatus=ready"
    )
    assert (
        redact_trailing_secret_prefixes(
            "token=DUMMY_MARK | ok\nfooter=clean", [dummy_val]
        )
        == "token=***REDACTED*** | ok\nfooter=clean"
    )
    assert (
        redact_trailing_secret_prefixes("│ token=DUMMY_MARK│", [dummy_val])
        == "│ token=***REDACTED***│"
    )
    assert (
        redact_trailing_secret_prefixes("plain text ok", [dummy_val]) == "plain text ok"
    )

    proxy_url = "http://user:pass@proxy.example:8080"
    assert (
        redact_trailing_secret_prefixes("transport=http\n", [proxy_url])
        == "transport=http\n"
    )
    assert (
        redact_trailing_secret_prefixes("proxy=http://user:pa\n", [proxy_url])
        == "proxy=***REDACTED***\n"
    )

    saved_logs: list[str] = []
    monkeypatch.setattr(
        "core.run_engine.save_run_log",
        lambda run_id, content, profile_name=None: (
            saved_logs.append(content) or Path(f"/tmp/{run_id}.log")
        ),
    )
    monkeypatch.setattr("core.run_engine.upsert_run_record", lambda _rec: None)

    state = {"rev": 1, "exit": None, "alt": True, "vp": "token=DUMMY_MARK"}

    class _AltSession:
        def process_id(self) -> None:
            return None

        def revision(self) -> int:
            return int(state["rev"])

        def snapshot(self) -> object:
            return SimpleNamespace(alt_screen=bool(state["alt"]))

        def viewport_plain_text(self) -> str:
            return str(state["vp"])

        def poll_exit(self) -> int | None:
            return state["exit"]

        def output_drained(self) -> bool:
            return True

        def export_plain_text(self, _include_history: bool = True) -> str:
            return "exited\n"

    rec = RunRecord(
        run_id="alt_prefix",
        profile_name="default",
        tab_key="upload-folder",
        dry_run=True,
        status=RunStatus.RUNNING,
        display_command="immich-go upload",
        started_at="2026-01-01T00:00:00+00:00",
    )
    ctrl = RunController(
        record=rec,
        session=_AltSession(),
        secret_values=[dummy_val],
        monotonic_start=0.0,
    )
    assert ctrl.poll() is None
    state["rev"] = 2
    state["alt"] = False
    state["exit"] = 0
    finished = ctrl.poll()
    assert finished is not None
    assert len(saved_logs) == 1
    assert "DUMMY_MARK" not in saved_logs[0]
    assert "***REDACTED***" in saved_logs[0]


def test_run_controller_waits_for_output_drain_after_exit(monkeypatch) -> None:
    from types import SimpleNamespace

    from core.run_engine import RunController

    saved_logs: list[str] = []
    monkeypatch.setattr(
        "core.run_engine.save_run_log",
        lambda run_id, content, profile_name=None: (
            saved_logs.append(content) or Path(f"/tmp/{run_id}.log")
        ),
    )
    monkeypatch.setattr("core.run_engine.upsert_run_record", lambda _rec: None)

    state = {"rev": 1, "exit": 0, "drained": False, "text": "partial\n"}

    class _DrainingSession:
        def process_id(self) -> None:
            return None

        def revision(self) -> int:
            return int(state["rev"])

        def snapshot(self) -> object:
            return SimpleNamespace(alt_screen=False)

        def poll_exit(self) -> int | None:
            return int(state["exit"])

        def output_drained(self) -> bool:
            return bool(state["drained"])

        def export_plain_text(self, _include_history: bool = True) -> str:
            return str(state["text"])

    rec = RunRecord(
        run_id="drain_wait",
        profile_name="default",
        tab_key="stack",
        dry_run=True,
        status=RunStatus.RUNNING,
        display_command="immich-go stack",
        started_at="2026-01-01T00:00:00+00:00",
    )
    ctrl = RunController(
        record=rec,
        session=_DrainingSession(),
        secret_values=[],
        monotonic_start=0.0,
    )
    assert ctrl.poll() is None
    assert saved_logs == []

    state["rev"] = 2
    state["text"] = "partial\nfinal line\n"
    state["drained"] = True
    finished = ctrl.poll()
    assert finished is not None
    assert saved_logs == ["partial\nfinal line\n"]


def test_run_history_upsert_concurrent_processes_do_not_drop_records(
    tmp_path, monkeypatch
) -> None:
    import os
    import subprocess
    import sys

    cfg_path = tmp_path / "config.toml"
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(cfg_path))
    script = (
        "import os, sys\n"
        "from core.models import RunRecord, RunStatus\n"
        "from core.run_history import upsert_run_record\n"
        "worker = sys.argv[1]\n"
        "for i in range(10):\n"
        "    upsert_run_record(RunRecord(\n"
        "        run_id=f'{worker}_{i}', profile_name='default', tab_key='stack',\n"
        "        dry_run=True, status=RunStatus.SUCCEEDED, display_command='cmd',\n"
        "        started_at='2026-01-01T00:00:00+00:00',\n"
        "    ), max_entries=50)\n"
    )
    env = dict(os.environ)
    env["IMMICH_GO_GUI_CONFIG"] = str(cfg_path)
    procs = [
        subprocess.Popen([sys.executable, "-c", script, f"p{w}"], env=env)
        for w in range(3)
    ]
    for proc in procs:
        assert proc.wait(timeout=15) == 0

    records = load_run_history("default", strict=True)
    ids = {r.run_id for r in records}
    expected = {f"p{w}_{i}" for w in range(3) for i in range(10)}
    assert ids == expected


def test_start_reservation_does_not_prune_existing_history_on_spawn_error(
    tmp_path: Path, monkeypatch
) -> None:
    from core.run_history import DEFAULT_HISTORY_LIMIT

    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(tmp_path / "config.toml"))
    log_paths: list[Path] = []
    for idx in range(DEFAULT_HISTORY_LIMIT):
        run_id = f"existing_{idx:02d}"
        lp = save_run_log(run_id, f"log {idx}", profile_name="default")
        log_paths.append(lp)
        upsert_run_record(
            RunRecord(
                run_id=run_id,
                profile_name="default",
                tab_key="stack",
                dry_run=True,
                status=RunStatus.SUCCEEDED,
                display_command="immich-go stack",
                started_at="2026-01-01T00:00:00+00:00",
                log_path=str(lp),
            )
        )

    plan = CommandPlan(
        tab_key="stack",
        binary_path="immich-go",
        argv=["stack"],
        display_argv=["immich-go", "stack"],
        env={},
        dry_run=True,
    )

    def _fail_spawn(**_kwargs):
        raise RuntimeError("boom spawn")

    with pytest.raises(RuntimeError, match="boom spawn"):
        RunController.start(plan, session_factory=_fail_spawn)

    after = load_run_history("default", strict=True)
    assert len(after) == DEFAULT_HISTORY_LIMIT
    assert {r.run_id for r in after} == {
        f"existing_{idx:02d}" for idx in range(DEFAULT_HISTORY_LIMIT)
    }
    assert all(lp.is_file() for lp in log_paths)


def test_poll_freezes_exit_status_before_drain_cancel(monkeypatch) -> None:
    from types import SimpleNamespace

    saved_logs: list[str] = []
    monkeypatch.setattr(
        "core.run_engine.save_run_log",
        lambda run_id, content, profile_name=None: (
            saved_logs.append(content) or Path(f"/tmp/{run_id}.log")
        ),
    )
    monkeypatch.setattr("core.run_engine.upsert_run_record", lambda _rec: None)

    state = {"exit": 0, "drained": False}

    class _FreezeSession:
        def process_id(self) -> None:
            return None

        def revision(self) -> int:
            return 1

        def snapshot(self) -> object:
            return SimpleNamespace(alt_screen=False)

        def poll_exit(self) -> int | None:
            return state["exit"]

        def output_drained(self) -> bool:
            return bool(state["drained"])

        def export_plain_text(self, _include_history: bool = True) -> str:
            return "finished\n"

        def terminate(self, _grace_ms: int = 1500) -> None:
            return None

    rec = RunRecord(
        run_id="freeze_after_exit",
        profile_name="default",
        tab_key="stack",
        dry_run=True,
        status=RunStatus.RUNNING,
        display_command="immich-go stack",
        started_at="2026-01-01T00:00:00+00:00",
    )
    ctrl = RunController(
        record=rec,
        session=_FreezeSession(),
        secret_values=[],
        monotonic_start=0.0,
    )
    assert ctrl.poll() is None
    assert ctrl.cancel() is None
    state["drained"] = True
    finished = ctrl.poll()
    assert finished is not None
    assert finished.status == RunStatus.SUCCEEDED

    # Cancel before exit is observed still yields CANCELLED.
    state2 = {"exit": None, "drained": False}

    class _CancelFirstSession(_FreezeSession):
        def poll_exit(self) -> int | None:
            return state2["exit"]

    rec2 = RunRecord(
        run_id="cancel_before_exit",
        profile_name="default",
        tab_key="stack",
        dry_run=True,
        status=RunStatus.RUNNING,
        display_command="immich-go stack",
        started_at="2026-01-01T00:00:00+00:00",
    )
    ctrl2 = RunController(
        record=rec2,
        session=_CancelFirstSession(),
        secret_values=[],
        monotonic_start=0.0,
    )
    assert ctrl2.cancel() is None
    state2["exit"] = 0
    state2["drained"] = True
    finished2 = ctrl2.poll()
    assert finished2 is not None
    assert finished2.status == RunStatus.CANCELLED


def test_clear_run_history_preserves_live_running_record(
    tmp_path: Path, monkeypatch
) -> None:
    import os

    from core.run_history import process_start_time

    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(tmp_path / "config.toml"))
    done_log = save_run_log("done_1", "done", profile_name="default")
    live_log = save_run_log("live_1", "running", profile_name="default")
    upsert_run_record(
        RunRecord(
            run_id="done_1",
            profile_name="default",
            tab_key="stack",
            dry_run=True,
            status=RunStatus.SUCCEEDED,
            display_command="immich-go stack",
            started_at="2026-01-01T00:00:00+00:00",
            log_path=str(done_log),
        )
    )
    upsert_run_record(
        RunRecord(
            run_id="live_1",
            profile_name="default",
            tab_key="stack",
            dry_run=True,
            status=RunStatus.RUNNING,
            display_command="immich-go stack",
            started_at="2026-01-01T00:00:01+00:00",
            log_path=str(live_log),
            owner_pid=os.getpid(),
            owner_start_time=process_start_time(os.getpid()),
        )
    )

    removed = clear_run_history("default")
    assert removed == 1
    assert not done_log.exists()
    assert live_log.is_file()
    remaining = load_run_history("default")
    assert [r.run_id for r in remaining] == ["live_1"]


def test_read_run_log_refuses_path_outside_runs_dir(
    tmp_path: Path, monkeypatch
) -> None:
    from core.run_history import _is_inside_profile_runs_dir, _remove_log_file

    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(tmp_path / "config.toml"))
    secret = tmp_path / "secret.txt"
    secret.write_text("top secret", encoding="utf-8")

    record = RunRecord(
        run_id="evil",
        profile_name="default",
        tab_key="stack",
        dry_run=True,
        status=RunStatus.SUCCEEDED,
        display_command="immich-go stack",
        started_at="2026-01-01T00:00:00+00:00",
        log_path=str(secret),
    )
    assert read_run_log(record) == ""

    _remove_log_file(str(secret), "default")
    assert secret.is_file()
    assert _is_inside_profile_runs_dir(secret, "default") is False

    # A legitimate in-dir log still reads and deletes.
    good = save_run_log("ok1", "hello", profile_name="default")
    legit = RunRecord(
        run_id="ok1",
        profile_name="default",
        tab_key="stack",
        dry_run=True,
        status=RunStatus.SUCCEEDED,
        display_command="immich-go stack",
        started_at="2026-01-01T00:00:00+00:00",
        log_path=str(good),
    )
    assert read_run_log(legit) == "hello\n"
    _remove_log_file(str(good), "default")
    assert not good.exists()


def test_history_delete_clear_prune_ignore_poisoned_profile_name(
    tmp_path: Path, monkeypatch
) -> None:
    from core.run_history import _is_inside_profile_runs_dir

    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(tmp_path / "config.toml"))
    victim_log = save_run_log("v1", "victim secret", profile_name="personal")

    # Poisoned record stored under "work" claiming profile_name="personal".
    poisoned = RunRecord(
        run_id="p1",
        profile_name="personal",
        tab_key="stack",
        dry_run=True,
        status=RunStatus.SUCCEEDED,
        display_command="immich-go stack",
        started_at="2026-01-01T00:00:00+00:00",
        log_path=str(victim_log),
    )
    from core.run_history import _save_history_list

    _save_history_list([poisoned], "work")
    assert delete_run_record("p1", "work") is True
    assert victim_log.is_file()

    _save_history_list([poisoned], "work")
    assert clear_run_history("work") == 1
    assert victim_log.is_file()

    # Pruning under "work" must not delete personal's log either.
    _save_history_list([poisoned], "work")
    upsert_run_record(
        RunRecord(
            run_id="w_new",
            profile_name="work",
            tab_key="stack",
            dry_run=True,
            status=RunStatus.SUCCEEDED,
            display_command="immich-go stack",
            started_at="2026-01-02T00:00:00+00:00",
        ),
        max_entries=1,
        prune=True,
    )
    assert victim_log.is_file()

    # Invalid profile names and null-byte paths return False instead of raising.
    assert _is_inside_profile_runs_dir(victim_log, "../escape") is False
    assert _is_inside_profile_runs_dir(Path("/tmp/a\x00b"), "default") is False


def test_profile_history_lock_rejects_symlink(tmp_path: Path, monkeypatch) -> None:
    import os

    from core.run_history import _profile_history_lock, ensure_profile_runs_dir

    if os.name != "posix":
        pytest.skip("POSIX O_NOFOLLOW test")
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(tmp_path / "config.toml"))
    runs_dir = ensure_profile_runs_dir("default")
    victim = tmp_path / "victim.txt"
    victim.write_text("keep", encoding="utf-8")
    (runs_dir / ".history.lock").symlink_to(victim)

    with pytest.raises(OSError):
        with _profile_history_lock("default"):
            pass
    assert victim.read_text(encoding="utf-8") == "keep"
