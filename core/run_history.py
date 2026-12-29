"""Per-profile run history and secret-free transcript persistence.

Pure Python, Qt-free module.
"""

from __future__ import annotations

import contextlib
import logging
import os
import sys
import threading
import tomllib
from collections.abc import Generator
from datetime import UTC, datetime
from pathlib import Path

import tomli_w

from .config_manager import _atomic_write_text
from .models import RunRecord, RunStatus
from .profile_manager import active_profile_name, profile_dir, validate_profile_name

_log = logging.getLogger(__name__)

DEFAULT_HISTORY_LIMIT = 50
_history_locks_guard = threading.Lock()
_history_thread_locks: dict[str, threading.RLock] = {}


def _thread_lock_for_path(lock_path: Path) -> threading.RLock:
    key = os.path.normcase(str(lock_path.resolve()))
    with _history_locks_guard:
        lock = _history_thread_locks.get(key)
        if lock is None:
            lock = threading.RLock()
            _history_thread_locks[key] = lock
        return lock


@contextlib.contextmanager
def _profile_history_lock(profile_name: str | None = None) -> Generator[None]:
    """Serialize per-profile history read-modify-write across threads and processes."""
    lock_path = ensure_profile_runs_dir(profile_name) / ".history.lock"
    thread_lock = _thread_lock_for_path(lock_path)
    open_flags = (
        os.O_RDWR
        | os.O_CREAT
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_BINARY", 0)
    )
    with thread_lock:
        fd = os.open(lock_path, open_flags, 0o600)
        try:
            fh = os.fdopen(fd, "a+b")
            fd = -1
        except BaseException:
            os.close(fd)
            raise
        with fh:
            if sys.platform.startswith("win"):
                import msvcrt

                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)
                try:
                    yield
                finally:
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def profile_runs_dir(profile_name: str | None = None) -> Path:
    """Return the per-profile runs storage directory (pure path helper)."""
    target = (profile_name or "").strip() or active_profile_name()
    return profile_dir(target) / "runs"


def ensure_profile_runs_dir(profile_name: str | None = None) -> Path:
    """Ensure and return the per-profile runs storage directory."""
    runs_dir = profile_runs_dir(profile_name)
    runs_dir.mkdir(parents=True, exist_ok=True)
    return runs_dir


def history_file_path(profile_name: str | None = None) -> Path:
    """Return the per-profile ``history.toml`` path."""
    return profile_runs_dir(profile_name) / "history.toml"


def _record_to_dict(record: RunRecord) -> dict[str, object]:
    data: dict[str, object] = {
        "run_id": record.run_id,
        "profile_name": record.profile_name,
        "tab_key": record.tab_key,
        "dry_run": bool(record.dry_run),
        "status": record.status.value,
        "display_command": record.display_command,
        "started_at": record.started_at,
        "finished_at": record.finished_at,
        "duration_seconds": round(float(record.duration_seconds), 3),
        "log_path": record.log_path,
        "destination_path": record.destination_path,
    }
    if record.exit_code is not None:
        data["exit_code"] = int(record.exit_code)
    if record.owner_pid is not None:
        data["owner_pid"] = int(record.owner_pid)
    if record.owner_start_time is not None:
        data["owner_start_time"] = float(record.owner_start_time)
    return data


def _dict_to_record(raw: dict) -> RunRecord | None:
    run_id = str(raw.get("run_id", "")).strip()
    if not run_id:
        return None
    status_raw = str(raw.get("status", RunStatus.INTERRUPTED.value)).strip().lower()
    try:
        status = RunStatus(status_raw)
    except ValueError:
        status = RunStatus.INTERRUPTED
    exit_raw = raw.get("exit_code")
    exit_code: int | None
    try:
        exit_code = int(exit_raw) if exit_raw is not None else None
    except (TypeError, ValueError):
        exit_code = None
    try:
        duration = float(raw.get("duration_seconds", 0.0) or 0.0)
    except (TypeError, ValueError):
        duration = 0.0
    pid_raw = raw.get("owner_pid")
    owner_pid: int | None
    try:
        owner_pid = int(pid_raw) if pid_raw is not None else None
    except (TypeError, ValueError):
        owner_pid = None
    start_raw = raw.get("owner_start_time")
    owner_start_time: float | None
    try:
        owner_start_time = float(start_raw) if start_raw is not None else None
    except (TypeError, ValueError):
        owner_start_time = None
    return RunRecord(
        run_id=run_id,
        profile_name=str(raw.get("profile_name", "default")),
        tab_key=str(raw.get("tab_key", "")),
        dry_run=bool(raw.get("dry_run", False)),
        status=status,
        display_command=str(raw.get("display_command", "")),
        started_at=str(raw.get("started_at", "")),
        finished_at=str(raw.get("finished_at", "")),
        duration_seconds=duration,
        exit_code=exit_code,
        log_path=str(raw.get("log_path", "")),
        destination_path=str(raw.get("destination_path", "")),
        owner_pid=owner_pid,
        owner_start_time=owner_start_time,
    )


def _save_history_list(
    records: list[RunRecord], profile_name: str | None = None
) -> None:
    ensure_profile_runs_dir(profile_name)
    path = history_file_path(profile_name)
    payload = {"schema_version": 1, "runs": [_record_to_dict(r) for r in records]}
    _atomic_write_text(path, tomli_w.dumps(payload), mode=0o600)


def load_run_history(
    profile_name: str | None = None, *, strict: bool = False
) -> list[RunRecord]:
    """Load persisted run records (newest first) for the given or active profile.

    When *strict* is true, an existing but unreadable history file raises
    ``OSError`` instead of being treated as empty.
    """
    path = history_file_path(profile_name)
    if not path.is_file():
        return []
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        _log.warning("Failed to read run history %s: %s", path, exc)
        if strict:
            raise OSError(f"Failed to read run history {path}: {exc}") from exc
        return []
    raw_runs = data.get("runs", [])
    if not isinstance(raw_runs, list):
        return []
    records: list[RunRecord] = []
    for item in raw_runs:
        if isinstance(item, dict):
            parsed = _dict_to_record(item)
            if parsed is not None:
                records.append(parsed)
    return records


def upsert_run_record(
    record: RunRecord,
    *,
    max_entries: int = DEFAULT_HISTORY_LIMIT,
    prune: bool = True,
) -> None:
    """Insert or update a run record at the head of history and optionally prune stale logs."""
    limit = max(1, int(max_entries))
    with _profile_history_lock(record.profile_name):
        existing = load_run_history(record.profile_name, strict=True)
        updated = [record] + [item for item in existing if item.run_id != record.run_id]
        if prune:
            kept = updated[:limit]
            pruned = updated[limit:]
        else:
            kept = updated
            pruned = []
        _save_history_list(kept, record.profile_name)
    for stale in pruned:
        _remove_log_file(stale.log_path, record.profile_name)


def save_run_log(
    run_id: str,
    content: str,
    profile_name: str | None = None,
) -> Path:
    """Atomically save a secret-free run log under the profile's runs directory."""
    safe_id = "".join(ch for ch in run_id if ch.isalnum() or ch in ("-", "_")) or "run"
    log_path = ensure_profile_runs_dir(profile_name) / f"{safe_id}.log"
    text = content.rstrip("\r\n") + ("\n" if content else "")
    _atomic_write_text(log_path, text, mode=0o600)
    return log_path


def is_inside_profile_runs_dir(path: Path, profile_name: str | None = None) -> bool:
    """True when *path* resolves inside the profile's runs directory.

    Pure path check: never creates the directory.
    """
    return _is_inside_profile_runs_dir(path, profile_name)


def _is_inside_profile_runs_dir(path: Path, profile_name: str | None = None) -> bool:
    """True when *path* resolves inside the profile's runs directory.

    Pure path check: never creates the directory.
    """
    try:
        target = (profile_name or "").strip() or active_profile_name()
        valid, _err = validate_profile_name(
            target, allow_reserved=not sys.platform.startswith("win")
        )
        if not valid:
            return False
        base = (profile_dir(target) / "runs").resolve()
        return path.resolve().is_relative_to(base)
    except (OSError, ValueError):
        return False


def read_run_log(record: RunRecord) -> str:
    """Read the persisted plain-text log for a RunRecord (empty if missing)."""
    if not record.log_path:
        return ""
    path = Path(record.log_path)
    if not _is_inside_profile_runs_dir(path, record.profile_name):
        return ""
    if not path.is_file():
        return ""
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def delete_run_record(run_id: str, profile_name: str | None = None) -> bool:
    """Remove a single run record and its saved log file."""
    target_profile = (profile_name or "").strip() or active_profile_name()
    if not history_file_path(target_profile).is_file():
        return False
    removed: list[RunRecord] = []
    with _profile_history_lock(target_profile):
        records = load_run_history(target_profile)
        removed = [r for r in records if r.run_id == run_id]
        if not removed:
            return False
        remaining = [r for r in records if r.run_id != run_id]
        _save_history_list(remaining, target_profile)
    for item in removed:
        _remove_log_file(item.log_path, target_profile)
    return True


def clear_run_history(profile_name: str | None = None) -> int:
    """Clear non-live run records and log files for the given or active profile."""
    target_profile = (profile_name or "").strip() or active_profile_name()
    if not history_file_path(target_profile).is_file():
        return 0
    with _profile_history_lock(target_profile):
        records = load_run_history(target_profile, strict=True)
        kept = [
            rec
            for rec in records
            if rec.status == RunStatus.RUNNING and _owner_is_alive(rec)
        ]
        removed = [
            rec
            for rec in records
            if not (rec.status == RunStatus.RUNNING and _owner_is_alive(rec))
        ]
        if removed or history_file_path(target_profile).is_file():
            _save_history_list(kept, target_profile)
    for item in removed:
        _remove_log_file(item.log_path, target_profile)
    return len(removed)


def _pid_is_running(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform.startswith("win"):
        try:
            import ctypes

            process_query_limited = 0x1000
            still_active = 259
            handle = ctypes.windll.kernel32.OpenProcess(
                process_query_limited, False, pid
            )
            if not handle:
                return False
            try:
                exit_code = ctypes.c_ulong(0)
                if ctypes.windll.kernel32.GetExitCodeProcess(
                    handle, ctypes.byref(exit_code)
                ):
                    return exit_code.value == still_active
                return False
            finally:
                ctypes.windll.kernel32.CloseHandle(handle)
        except Exception:
            return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def process_start_time(pid: int) -> float | None:
    """Return the OS process creation time for stable owner identity checks."""
    if pid <= 0:
        return None
    try:
        import psutil

        return float(psutil.Process(pid).create_time())
    except Exception:
        return None


def _owner_is_alive(record: RunRecord) -> bool:
    if record.owner_pid is None:
        return False
    if not _pid_is_running(record.owner_pid):
        return False
    if record.owner_start_time is not None:
        current = process_start_time(record.owner_pid)
        if current is None or abs(current - record.owner_start_time) > 0.05:
            return False
    # Legacy records without owner_start_time fall back to PID liveness.
    return True


def profile_has_live_run(profile_name: str | None = None) -> bool:
    """Return True when a persisted RUNNING record has a live owner process."""
    target_profile = (profile_name or "").strip() or active_profile_name()
    return any(
        rec.status == RunStatus.RUNNING and _owner_is_alive(rec)
        for rec in load_run_history(target_profile)
    )


def reconcile_interrupted_runs(profile_name: str | None = None) -> int:
    """Mark stale ``running`` entries whose owner GUI exited as ``interrupted``."""
    target_profile = (profile_name or "").strip() or active_profile_name()
    if not history_file_path(target_profile).is_file():
        return 0
    changed = 0
    with _profile_history_lock(target_profile):
        records = load_run_history(target_profile)
        if not records:
            return 0
        now_iso = datetime.now(UTC).isoformat()
        for rec in records:
            if rec.status == RunStatus.RUNNING:
                if _owner_is_alive(rec):
                    # Legacy records without an owner_start_time use PID liveness only.
                    continue
                rec.status = RunStatus.INTERRUPTED
                if not rec.finished_at:
                    rec.finished_at = now_iso
                changed += 1
        if changed:
            _save_history_list(records, target_profile)
    return changed


def rebase_run_history_profile(old_name: str, new_name: str) -> None:
    """Update ``profile_name`` and ``log_path`` inside renamed profile's history."""
    if not old_name or not new_name or old_name == new_name:
        return
    if not history_file_path(new_name).is_file():
        return
    with _profile_history_lock(new_name):
        records = load_run_history(new_name, strict=True)
        if not records:
            return
        new_runs = profile_runs_dir(new_name)
        changed = False
        for rec in records:
            if rec.profile_name == old_name:
                rec.profile_name = new_name
                changed = True
            if rec.log_path:
                candidate = new_runs / Path(rec.log_path).name
                if str(candidate) != rec.log_path and candidate.is_file():
                    rec.log_path = str(candidate)
                    changed = True
        if changed:
            _save_history_list(records, new_name)


def _remove_log_file(log_path: str, profile_name: str | None = None) -> None:
    if not log_path:
        return
    try:
        path = Path(log_path)
        if not _is_inside_profile_runs_dir(path, profile_name):
            return
        if path.is_file():
            path.unlink()
    except OSError:
        pass
