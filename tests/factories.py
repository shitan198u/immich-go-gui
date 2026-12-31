"""Shared test factories and lightweight fakes for Immich-Go GUI tests."""

from __future__ import annotations

import io
import json
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from core.models import RunRecord, RunStatus

IMMICH_SOURCE_TABS = ("upload-immich", "archive-immich")
ARCHIVE_TABS = (
    "archive-folder",
    "archive-gp",
    "archive-icloud",
    "archive-picasa",
    "archive-immich",
)


def make_run_record(**overrides: Any) -> RunRecord:
    """Create a RunRecord with sensible defaults, allowing per-test field overrides."""
    defaults: dict[str, Any] = {
        "run_id": "run_1",
        "profile_name": "default",
        "tab_key": "upload-folder",
        "dry_run": False,
        "status": RunStatus.SUCCEEDED,
        "display_command": "immich-go upload from-folder /photos",
        "started_at": "2026-01-01T00:00:00+00:00",
    }
    defaults.update(overrides)
    return RunRecord(**defaults)


def make_config_state(
    *,
    api_key: str = "k",
    admin_api_key: str = "a",
    server: str = "http://localhost:2283",
    skip_ssl: bool = False,
    client_timeout_minutes: int = 60,
    **extra: Any,
) -> dict[str, Any]:
    """Build standard command-builder config_state (admin key avoids pause-jobs override)."""
    state: dict[str, Any] = {
        "server": server,
        "api_key": api_key,
        "admin_api_key": admin_api_key,
        "skip-ssl": skip_ssl,
        "client_timeout_minutes": client_timeout_minutes,
    }
    state.update(extra)
    return state


def make_tab_state(
    tab_key: str,
    tmp_path: Path,
    *,
    include_stack_path: bool = False,
    from_server: str = "http://src:2283",
    from_api_key: str = "fk",
    from_admin_api_key: str | None = None,
) -> dict[str, Any]:
    """Build representative tab_state for command-builder invariant tests."""
    state: dict[str, Any] = {}
    if tab_key != "archive-immich" and (tab_key != "stack" or include_stack_path):
        state["path"] = str(tmp_path / "src")
    if tab_key in ARCHIVE_TABS:
        state["write-to"] = str(tmp_path / "out")
    if tab_key in IMMICH_SOURCE_TABS:
        state["from-server"] = from_server
        state["from-api-key"] = from_api_key
        if from_admin_api_key is not None:
            state["from-admin-api-key"] = from_admin_api_key
    return state


class MockKeyring:
    """In-memory keyring backend fake with optional lock and write hook."""

    def __init__(
        self,
        store: dict[str, str] | None = None,
        *,
        lock: threading.Lock | None = None,
        set_hook: Callable[[str, str], None] | None = None,
        default: str = "",
    ) -> None:
        self.store = store if store is not None else {}
        self._lock = lock
        self._set_hook = set_hook
        self._default = default

    def get_password(self, _svc: str, user: str) -> str:
        if self._lock is not None:
            with self._lock:
                return self.store.get(user, self._default)
        return self.store.get(user, self._default)

    def set_password(self, _svc: str, user: str, val: str) -> None:
        if self._set_hook is not None:
            self._set_hook(user, val)
        if self._lock is not None:
            with self._lock:
                self.store[user] = val
        else:
            self.store[user] = val

    def delete_password(self, _svc: str, user: str) -> None:
        if self._lock is not None:
            with self._lock:
                self.store.pop(user, None)
        else:
            self.store.pop(user, None)


class FakeProc:
    """Minimal subprocess.Popen fake returning empty stdout/stderr and exit code 0."""

    def __init__(
        self,
        *args: Any,
        captured: dict[str, Any] | None = None,
        pid: int = 12345,
        returncode: int = 0,
        stdout_text: str = "",
        stderr_text: str = "",
        **kwargs: Any,
    ) -> None:
        if captured is not None:
            captured.update(kwargs)
        self.pid = pid
        self.returncode = returncode
        self.stdout = io.StringIO(stdout_text)
        self.stderr = io.StringIO(stderr_text)

    def __enter__(self) -> FakeProc:
        return self

    def __exit__(self, *_exc: object) -> bool:
        return False

    def poll(self) -> int:
        return self.returncode

    def wait(self, timeout: float | None = None) -> int:
        return self.returncode


class MockStreamResponse:
    """Minimal context-managed streaming HTTP response fake."""

    def __init__(
        self,
        payload: dict[str, Any] | bytes,
        *,
        status_code: int = 200,
        headers: dict[str, str] | None = None,
    ) -> None:
        self._payload = (
            payload
            if isinstance(payload, bytes)
            else json.dumps(payload).encode("utf-8")
        )
        self.status_code = status_code
        self.headers = headers if headers is not None else {}

    def __enter__(self) -> MockStreamResponse:
        return self

    def __exit__(self, *_args: object) -> bool:
        return False

    def iter_content(self, chunk_size: int = 65536):
        yield self._payload


class FakeSignal:
    """Lightweight signal recorder for Qt-free mixin unit tests."""

    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []

    def emit(self, *args: Any) -> None:
        self.calls.append(args)


class FakeMonitorSignals:
    """Signal bundle stub matching MonitorMixin expectations."""

    def __init__(self) -> None:
        self.log_entry = FakeSignal()
        self.run_requested = FakeSignal()


def setup_profile_env(
    cfg_dir: Path, monkeypatch: Any, *, no_keyring: bool | None = None
) -> Path:
    """Point config env at cfg_dir/config.toml, optionally toggle keyring, and clear cache."""
    from core.profile_manager import clear_profiles_cache

    cfg_path = cfg_dir / "config.toml"
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(cfg_path))
    if no_keyring is True:
        monkeypatch.setenv("IMMICH_GO_GUI_NO_KEYRING", "1")
    elif no_keyring is False:
        monkeypatch.delenv("IMMICH_GO_GUI_NO_KEYRING", raising=False)
    clear_profiles_cache()
    return cfg_path
