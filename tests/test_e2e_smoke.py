"""Unit tests for core.e2e_smoke and app.--smoke-test-e2e entrypoint."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import requests

import app as app_module
from core.command_builder import build_plan_from_state
from core.e2e_smoke import (
    create_sample_png,
    ensure_real_immich_go,
    execute_plan_via_pty_env,
    execute_plan_via_run_controller,
    run_real_e2e_smoke,
    verify_immich_has_assets,
)
from core.models import CommandPlan, RunStatus
from core.profile_manager import profile_dir
from core.run_engine import _default_session_factory as _real_pty_session_factory


class _FakeResponse:
    def __init__(self, status_code: int, payload: dict) -> None:
        self.status_code = status_code
        self._payload = payload

    def json(self) -> dict:
        return self._payload

    def iter_content(self, chunk_size: int = 16384):
        yield json.dumps(self._payload).encode("utf-8")

    def close(self) -> None:
        return None


def _write_executable_py(path_no_ext: Path, py_body: str) -> Path:
    """Write a cross-platform test executable (shebang script on POSIX, .cmd wrapper on Windows)."""
    if os.name == "nt":
        py_path = path_no_ext.with_suffix(".py")
        cmd_path = path_no_ext.with_suffix(".cmd")
        py_path.write_text(py_body, encoding="utf-8")
        cmd_path.write_text(
            f'@echo off\r\n"{sys.executable}" "{py_path}" %*\r\n',
            encoding="utf-8",
        )
        return cmd_path

    path_no_ext.write_text(f"#!{sys.executable}\n{py_body}", encoding="utf-8")
    os.chmod(path_no_ext, 0o755)
    return path_no_ext


def _write_fake_immich_go(tmp_path: Path, expected_key: str) -> Path:
    receipt = tmp_path / "calls.jsonl"
    body = f"""import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
receipt = Path({str(receipt)!r})
if args == ["version"]:
    print("immich-go version 0.32.0")
    sys.exit(0)

api_keys = [
    v for k, v in os.environ.items()
    if k.startswith("IMMICH_GO_") and k.endswith("_API_KEY") and v
]
if {expected_key!r} not in api_keys:
    print("missing or invalid IMMICH_GO_*_API_KEY", file=sys.stderr)
    sys.exit(2)

if any({expected_key!r} in a for a in args):
    print("API key leaked into argv", file=sys.stderr)
    sys.exit(3)

with receipt.open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({{"args": args}}) + "\\n")

if "upload" in args and "--dry-run" not in args:
    flag = Path({str(tmp_path / "uploaded.count")!r})
    prev = int(flag.read_text(encoding="utf-8")) if flag.exists() else 0
    flag.write_text(str(prev + 1), encoding="utf-8")

sys.exit(0)
"""
    return _write_executable_py(tmp_path / "immich-go", body)


def test_create_sample_png(tmp_path: Path) -> None:
    png_path = create_sample_png(tmp_path, "sample.png")
    data = png_path.read_bytes()
    assert data.startswith(b"\x89PNG\r\n\x1a\n")
    assert len(data) > 20
    second_path = create_sample_png(tmp_path, "sample2.png")
    assert second_path.read_bytes() != data


def test_execute_plan_via_pty_env_injects_secret(tmp_path: Path, monkeypatch) -> None:
    secret = "secret-e2e-token-123"
    monkeypatch.setenv("GITHUB_TOKEN", "ghs_must_not_leak")
    monkeypatch.setenv("GH_TOKEN", "ghp_must_not_leak")
    exe = _write_executable_py(
        tmp_path / "echo-check",
        f"""import os, sys
assert os.environ.get("IMMICH_GO_UPLOAD_API_KEY") == {secret!r}
assert "GITHUB_TOKEN" not in os.environ
assert "GH_TOKEN" not in os.environ
assert {secret!r} not in " ".join(sys.argv)
print("ok")
""",
    )

    media_dir = tmp_path / "media"
    media_dir.mkdir()
    plan = build_plan_from_state(
        tab_key="upload-folder",
        config_state={"server": "http://127.0.0.1:2283", "api_key": secret},
        tab_state={"path": str(media_dir)},
        binary_path=str(exe),
        dry_run=True,
    )
    code, stdout, stderr = execute_plan_via_pty_env(plan, timeout=15)
    assert code == 0, stderr
    assert "ok" in stdout


def test_run_real_e2e_smoke_end_to_end(tmp_path: Path, monkeypatch) -> None:
    expected_key = "e2e-test-key-999"
    url = "http://127.0.0.1:2283"
    fake_bin = _write_fake_immich_go(tmp_path, expected_key)

    def _fake_get(req_url: str, headers: dict | None = None, **_kwargs):
        key = (headers or {}).get("x-api-key")
        if key != expected_key:
            return _FakeResponse(401, {"message": "Invalid API key"})
        if req_url.endswith("/api/server/about"):
            return _FakeResponse(200, {"version": "v1.132.0"})
        return _FakeResponse(404, {"message": "Not found"})

    def _fake_post(req_url: str, headers: dict | None = None, **_kwargs):
        key = (headers or {}).get("x-api-key")
        if key != expected_key:
            return _FakeResponse(401, {"message": "Invalid API key"})
        if req_url.endswith("/api/search/metadata"):
            count_file = tmp_path / "uploaded.count"
            count = (
                int(count_file.read_text(encoding="utf-8"))
                if count_file.exists()
                else 0
            )
            items = [{"id": f"asset-{i}"} for i in range(count)]
            return _FakeResponse(200, {"assets": {"items": items}})
        return _FakeResponse(404, {"message": "Not found"})

    def _fake_session_request(self, method, req_url, headers=None, **_kwargs):
        if method.upper() == "POST":
            return _fake_post(req_url, headers=headers, **_kwargs)
        return _fake_get(req_url, headers=headers, **_kwargs)

    monkeypatch.setattr(requests, "get", _fake_get)
    monkeypatch.setattr(requests, "post", _fake_post)
    monkeypatch.setattr(requests.Session, "request", _fake_session_request)

    cfg_path = tmp_path / "cfg" / "config.toml"
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(cfg_path))
    monkeypatch.setenv("IMMICH_E2E_URL", url)
    monkeypatch.setenv("IMMICH_E2E_API_KEY", expected_key)
    monkeypatch.setenv("IMMICH_E2E_BINARY", str(fake_bin))

    if os.name == "nt":
        # Windows ConPTY requires cmd.exe /c to launch .cmd fake-binary wrappers.
        def _win_cmd_session_factory(**kwargs):
            argv = list(kwargs["argv"])
            if argv and argv[0].lower().endswith((".cmd", ".bat")):
                kwargs["argv"] = ["cmd.exe", "/c", *argv]
            return _real_pty_session_factory(**kwargs)

        monkeypatch.setattr(
            "core.run_engine._default_session_factory", _win_cmd_session_factory
        )

    run_real_e2e_smoke(
        server_url=url,
        api_key=expected_key,
        binary_path=str(fake_bin),
    )
    assert app_module.run_e2e_smoke_test() == 0

    calls = [
        json.loads(line)["args"]
        for line in (tmp_path / "calls.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert len(calls) >= 5
    assert any(
        "--concurrent-tasks=2" in " ".join(c)
        or ("--concurrent-tasks" in c and "2" in c)
        for c in calls
    )
    expected_profile_dir = profile_dir(f"immich-e2e-smoke-{os.getpid()}")
    assert not expected_profile_dir.exists()


def test_run_real_e2e_smoke_rejects_empty_media_dir(
    tmp_path: Path, monkeypatch
) -> None:
    import pytest

    expected_key = "e2e-test-key-999"
    url = "http://127.0.0.1:2283"
    fake_bin = _write_fake_immich_go(tmp_path, expected_key)
    empty_dir = tmp_path / "empty_media"
    empty_dir.mkdir()

    def _fake_get(req_url, headers=None, **_kwargs):
        return _FakeResponse(
            200 if (headers or {}).get("x-api-key") == expected_key else 401,
            {"version": "v1.132.0"},
        )

    monkeypatch.setattr(requests, "get", _fake_get)
    monkeypatch.setattr(
        requests.Session,
        "request",
        lambda self, method, req_url, headers=None, **_kwargs: _fake_get(
            req_url, headers=headers, **_kwargs
        ),
    )
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(tmp_path / "cfg" / "config.toml"))

    with pytest.raises(RuntimeError, match="non-empty directory"):
        run_real_e2e_smoke(
            server_url=url,
            api_key=expected_key,
            binary_path=str(fake_bin),
            media_dir=empty_dir,
        )


def test_run_e2e_smoke_test_fails_when_env_missing(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(tmp_path / "config.toml"))
    monkeypatch.delenv("IMMICH_E2E_URL", raising=False)
    monkeypatch.delenv("IMMICH_E2E_API_KEY", raising=False)
    monkeypatch.delenv("IMMICH_E2E_BINARY", raising=False)

    rc = app_module.run_e2e_smoke_test()
    assert rc == 1
    captured = capsys.readouterr()
    assert "smoke-test-e2e failed:" in captured.err


def test_ensure_real_immich_go_uses_binary_manager(tmp_path: Path, monkeypatch) -> None:
    import pytest

    from core.binary_manager import BinaryManager

    installed_bin = tmp_path / "0.32.0" / "immich-go"

    def _fake_download_and_install(self, version: str):
        installed_bin.parent.mkdir(parents=True, exist_ok=True)
        installed_bin.write_text("#!/bin/sh\necho 0.32.0\n", encoding="utf-8")
        os.chmod(installed_bin, 0o755)
        self.save_metadata(
            {
                "selected_version": version,
                "versions": {version: {"path": str(installed_bin)}},
            }
        )
        return True, "ok"

    monkeypatch.setattr(
        BinaryManager, "download_and_install", _fake_download_and_install
    )
    resolved = ensure_real_immich_go(tmp_path, version="0.32.0")
    assert resolved == installed_bin

    monkeypatch.setattr(
        BinaryManager,
        "download_and_install",
        lambda self, version: (False, "checksum mismatch"),
    )
    with pytest.raises(RuntimeError, match="checksum mismatch"):
        ensure_real_immich_go(tmp_path, version="0.32.0")


def test_verify_immich_has_assets_paginates_all_pages(monkeypatch) -> None:
    seen_pages: list[int] = []

    def _fake_post(_url: str, json: dict | None = None, **_kwargs):
        page = (json or {}).get("page", 1)
        size = (json or {}).get("size", 100)
        seen_pages.append(page)
        if page == 1:
            return _FakeResponse(
                200,
                {
                    "assets": {
                        "items": [{"id": f"a-{i}"} for i in range(size)],
                        "nextPage": "2",
                    }
                },
            )
        return _FakeResponse(
            200,
            {
                "assets": {
                    "items": [{"id": "last-1"}, {"id": "last-2"}],
                    "nextPage": None,
                }
            },
        )

    monkeypatch.setattr(requests, "post", _fake_post)
    total = verify_immich_has_assets("http://127.0.0.1:2283", "k")
    assert seen_pages == [1, 2]
    assert total == 102


def test_run_e2e_smoke_test_preserves_caller_config_file(
    tmp_path: Path, monkeypatch
) -> None:
    caller_cfg = tmp_path / "desktop" / "config.toml"
    caller_cfg.parent.mkdir(parents=True)
    original_text = 'server_url = "https://prod.example.com"\n'
    caller_cfg.write_text(original_text, encoding="utf-8")
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(caller_cfg))

    monkeypatch.setattr(
        "core.e2e_smoke.run_real_e2e_smoke",
        lambda **_kwargs: None,
    )
    assert app_module.run_e2e_smoke_test() == 0
    assert os.environ.get("IMMICH_GO_GUI_CONFIG") == str(caller_cfg)
    assert caller_cfg.read_text(encoding="utf-8") == original_text


def test_scrub_sensitive_env_strips_sensitive_keys_from_extra() -> None:
    from core.binary_manager import scrub_sensitive_env

    env = scrub_sensitive_env(
        {"GITHUB_TOKEN": "leak", "GH_TOKEN": "leak2", "IMMICH_GO_API_KEY": "ok"}
    )
    assert "GITHUB_TOKEN" not in env
    assert "GH_TOKEN" not in env
    assert env["IMMICH_GO_API_KEY"] == "ok"


def test_execute_plan_via_run_controller_runs_pty_and_redacts_secret(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(tmp_path / "cfg" / "config.toml"))
    secret = "super-secret-pty-key-42"
    script = (
        "import os; "
        "print('key=' + os.environ['IMMICH_GO_UPLOAD_API_KEY']); "
        "print('pty-ok')"
    )
    plan = CommandPlan(
        argv=["-c", script],
        env={"IMMICH_GO_UPLOAD_API_KEY": secret},
        display_argv=[sys.executable, "-c", "<check>"],
        tab_key="upload-folder",
        dry_run=True,
        binary_path=sys.executable,
    )

    record, log_text = execute_plan_via_run_controller(
        plan,
        profile_name="immich-pty-test",
        timeout=15.0,
    )
    assert record.status == RunStatus.SUCCEEDED
    assert record.exit_code == 0
    assert Path(record.log_path).is_file()
    assert "pty-ok" in log_text
    assert secret not in log_text
    assert "***REDACTED***" in log_text


def test_execute_plan_via_run_controller_reports_failure_redacted(
    tmp_path: Path, monkeypatch
) -> None:
    import pytest

    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(tmp_path / "cfg" / "config.toml"))
    secret = "super-secret-fail-key-99"
    script = (
        "import os, sys; "
        "print('boom=' + os.environ['IMMICH_GO_UPLOAD_API_KEY']); "
        "sys.exit(7)"
    )
    plan = CommandPlan(
        argv=["-c", script],
        env={"IMMICH_GO_UPLOAD_API_KEY": secret},
        display_argv=[sys.executable, "-c", "<fail>"],
        tab_key="upload-folder",
        dry_run=True,
        binary_path=sys.executable,
    )

    with pytest.raises(RuntimeError) as exc_info:
        execute_plan_via_run_controller(
            plan,
            profile_name="immich-pty-fail-test",
            timeout=15.0,
        )
    msg = str(exc_info.value)
    assert "status=failed" in msg
    assert "exit_code=7" in msg
    assert "boom=" in msg
    assert secret not in msg
    assert "***REDACTED***" in msg


def test_execute_plan_via_run_controller_times_out_and_cancels(
    tmp_path: Path, monkeypatch
) -> None:
    import pytest

    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(tmp_path / "cfg" / "config.toml"))
    plan = CommandPlan(
        argv=["-c", "import time; time.sleep(30)"],
        env={},
        display_argv=[sys.executable, "-c", "<sleep>"],
        tab_key="upload-folder",
        dry_run=True,
        binary_path=sys.executable,
    )

    with pytest.raises(RuntimeError, match="timed out"):
        execute_plan_via_run_controller(
            plan,
            profile_name="immich-pty-timeout-test",
            timeout=0.3,
        )
