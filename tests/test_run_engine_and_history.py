"""Unit tests for core.run_engine, core.run_history, and alacritty_pty."""

from __future__ import annotations

import sys
import time
from pathlib import Path

import alacritty_pty

from core.config_manager import load_config
from core.models import CommandPlan, RunRecord, RunStatus
from core.run_engine import RunController
from core.run_history import (
    clear_run_history,
    delete_run_record,
    load_run_history,
    read_run_log,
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
        script.write_text(f"@echo hello %IMMICH_GO_UPLOAD_API_KEY%\r\n", encoding="utf-8")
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
