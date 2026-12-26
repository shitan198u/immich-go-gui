"""Embedded PTY execution controller for interactive immich-go runs.

Pure Python, Qt-free module wrapping ``alacritty_pty.PtySession`` so the GUI
owns the child process tree directly and passes secrets strictly in memory.
"""

from __future__ import annotations

import logging
import os
import time
import uuid
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .appimage_detect import _APPIMAGE_LD_MARKERS, restore_appimage_ld_library_path
from .binary_manager import scrub_sensitive_env, strip_sensitive_env_keys
from .config_manager import resolve_profile_name
from .models import CommandPlan, RunRecord, RunStatus
from .run_history import (
    delete_run_record,
    process_start_time,
    save_run_log,
    upsert_run_record,
)

_log = logging.getLogger(__name__)


def prepare_pty_environment(plan_env: dict[str, str] | None = None) -> dict[str, str]:
    """Build an in-memory child env dict with scrubbed host tokens and AppImage LD fixes."""
    child_env = scrub_sensitive_env()
    caller_extra = dict(plan_env or {})

    # Merge caller/plan env first so AppImage LD_LIBRARY_PATH restoration overrides
    # any bundled AppImage path copied from os.environ by build_environment().
    unset_ld = caller_extra.pop(
        "IMMICH_GO_GUI_UNSET_LD_LIBRARY_PATH",
        child_env.pop("IMMICH_GO_GUI_UNSET_LD_LIBRARY_PATH", None),
    )
    orig_ld = caller_extra.pop(
        "IMMICH_GO_GUI_ORIG_LD_LIBRARY_PATH",
        child_env.pop("IMMICH_GO_GUI_ORIG_LD_LIBRARY_PATH", None),
    )
    for key, val in caller_extra.items():
        if key not in _APPIMAGE_LD_MARKERS:
            child_env[key] = val
    if unset_ld is not None:
        child_env["IMMICH_GO_GUI_UNSET_LD_LIBRARY_PATH"] = unset_ld
    if orig_ld is not None:
        child_env["IMMICH_GO_GUI_ORIG_LD_LIBRARY_PATH"] = orig_ld

    child_env = restore_appimage_ld_library_path(child_env)
    strip_sensitive_env_keys(child_env)

    child_env["TERM"] = "xterm-256color"
    child_env["COLORTERM"] = "truecolor"
    return child_env


def _value_has_url_credentials(value: str) -> bool:
    """Return True when *value* embeds URL userinfo credentials."""
    text = value.strip()
    if "@" not in text or ("://" not in text and not text.startswith("//")):
        return False
    try:
        parsed = urlsplit(text)
    except ValueError:
        return False
    return bool(parsed.username or parsed.password)


def is_secret_env_entry(key: str, value: str) -> bool:
    """Return True when an env var name or URL value carries credentials."""
    upper = key.upper()
    if "KEY" in upper or "TOKEN" in upper or "SECRET" in upper or "PASSWORD" in upper:
        return True
    return bool(value) and _value_has_url_credentials(value)


def extract_secret_env_values(env: dict[str, str] | None) -> list[str]:
    """Return unique non-empty secret values from *env* for transcript redaction."""
    if not env:
        return []
    seen: set[str] = set()
    values: list[str] = []
    for key, val in env.items():
        if not val:
            continue
        if is_secret_env_entry(key, val) and val not in seen:
            seen.add(val)
            values.append(val)
    return values


def redact_secrets(text: str, secret_values: Iterable[str]) -> str:
    """Replace any non-empty secret values in captured output before saving logs."""
    result = text
    for secret in sorted({s for s in secret_values if s}, key=len, reverse=True):
        result = result.replace(secret, "***REDACTED***")
    return result


_PREFIX_DELIMITERS = frozenset(" \t|│║┃…])}>\"',;")


def _url_credential_offset(secret: str) -> int | None:
    """Return the credential start offset for URL secrets, else ``None``."""
    if not _value_has_url_credentials(secret):
        return None
    stripped = secret.strip()
    leading = len(secret) - len(secret.lstrip())
    if "://" in stripped:
        return leading + stripped.find("://") + 3
    return leading + 2


def _mask_line_secret_prefixes(line: str, secrets: list[str], min_len: int) -> str:
    body = line.rstrip("\r\n")
    eol = line[len(body) :]
    stripped = body.rstrip()
    if not stripped:
        return line
    trailing_end = len(stripped)
    result = body
    for secret in secrets:
        if len(secret) - 1 < min_len:
            continue
        credential_offset = _url_credential_offset(secret)
        needle = secret[:min_len]
        pos = 0
        out_parts: list[str] = []
        changed = False
        while True:
            idx = result.find(needle, pos)
            if idx == -1:
                break
            max_p = min(len(secret) - 1, len(result) - idx)
            p = min_len
            while p < max_p and result[idx + p] == secret[p]:
                p += 1
            after_idx = idx + p
            at_boundary = (
                after_idx == len(result) or result[after_idx] in _PREFIX_DELIMITERS
            )
            at_line_tail = after_idx == trailing_end
            prev_ok = idx == 0 or not result[idx - 1].isalnum() or at_line_tail
            credentials_reached = credential_offset is None or p > credential_offset
            if (
                at_boundary
                and prev_ok
                and credentials_reached
                and not result[idx:].startswith(secret)
            ):
                out_parts.append(result[pos:idx])
                out_parts.append("***REDACTED***")
                pos = after_idx
                changed = True
            else:
                out_parts.append(result[pos : idx + 1])
                pos = idx + 1
        if changed:
            out_parts.append(result[pos:])
            result = "".join(out_parts)
            trailing_end = len(result.rstrip())
    return f"{result}{eol}"


def redact_trailing_secret_prefixes(
    text: str,
    secret_values: Iterable[str],
    *,
    min_prefix_len: int = 3,
) -> str:
    """Mask partial secret prefixes on each rendered line of a cached frame."""
    if not text:
        return text
    secrets = sorted({s for s in secret_values if s}, key=len, reverse=True)
    if not secrets:
        return text
    min_len = max(1, int(min_prefix_len))
    return "".join(
        _mask_line_secret_prefixes(line, secrets, min_len)
        for line in text.splitlines(keepends=True)
    )


_POST_EXIT_DRAIN_IDLE_SECONDS = 0.5
_CANCELLED_DRAIN_IDLE_SECONDS = 0.25


def _resolve_binary(binary_path: str) -> str:
    try:
        resolved = Path(binary_path).expanduser().resolve()
        if resolved.is_file():
            return str(resolved)
    except OSError:
        pass
    return binary_path


def _extract_destination_path(plan: CommandPlan) -> str:
    for arg in plan.argv:
        if arg.startswith("--write-to-folder="):
            return arg.split("=", 1)[1].strip()
    return ""


def load_alacritty_pty() -> Any:
    """Lazily import and return the compiled ``alacritty_pty`` extension module."""
    import importlib

    return importlib.import_module("alacritty_pty")


def _default_session_factory(
    *,
    argv: list[str],
    env: dict[str, str],
    cwd: str | None,
    cols: int,
    rows: int,
    scrollback: int,
) -> Any:
    pty_mod = load_alacritty_pty()
    session_cls = getattr(pty_mod, "PtySession")
    return session_cls.spawn(
        argv=argv,
        env=env,
        cwd=cwd,
        cols=cols,
        rows=rows,
        scrollback=scrollback,
    )


def _matches_process_identity(proc: Any, expected_start_time: float) -> bool:
    try:
        actual = float(proc.create_time())
    except Exception:
        return False
    return abs(actual - expected_start_time) <= 0.05


def _snapshot_process_tree(
    pid: int | None, expected_start_time: float | None
) -> list[tuple[Any, float]]:
    """Capture the original process and its descendants only if identity matches."""
    if not pid or pid <= 0 or expected_start_time is None:
        return []
    try:
        import psutil

        parent = psutil.Process(pid)
    except Exception:
        return []
    if not _matches_process_identity(parent, expected_start_time):
        return []

    captured: list[tuple[Any, float]] = []
    try:
        children = parent.children(recursive=True)
    except Exception:
        children = []
    for child in reversed(children):
        try:
            ct = float(child.create_time())
        except Exception:
            continue
        captured.append((child, ct))
    captured.append((parent, expected_start_time))
    return captured


def _kill_process_tree_fallback(
    pid: int | None,
    expected_start_time: float | None = None,
    *,
    captured_targets: list[tuple[Any, float]] | None = None,
) -> None:
    targets_with_ct = (
        list(captured_targets)
        if captured_targets is not None
        else _snapshot_process_tree(pid, expected_start_time)
    )
    if not targets_with_ct:
        return
    try:
        import psutil
    except Exception:
        return

    surviving_pairs: list[tuple[Any, float]] = []
    for proc, expected_ct in targets_with_ct:
        if not _matches_process_identity(proc, expected_ct):
            continue
        surviving_pairs.append((proc, expected_ct))
        try:
            proc.terminate()
        except Exception:
            pass

    if not surviving_pairs:
        return
    try:
        _, alive = psutil.wait_procs([proc for proc, _ in surviving_pairs], timeout=0.5)
        ct_by_pid = {
            getattr(proc, "pid", None): expected_ct
            for proc, expected_ct in surviving_pairs
        }
        killed: list[Any] = []
        for proc in alive:
            expected_ct = ct_by_pid.get(getattr(proc, "pid", None))
            if expected_ct is None or not _matches_process_identity(proc, expected_ct):
                continue
            try:
                proc.kill()
                killed.append(proc)
            except Exception:
                pass
        if killed:
            psutil.wait_procs(killed, timeout=0.5)
    except Exception:
        pass


class RunController:
    """Owns the active embedded PTY run, lifecycle transitions, and log capture."""

    def __init__(
        self,
        *,
        record: RunRecord,
        session: Any,
        secret_values: list[str],
        monotonic_start: float,
    ) -> None:
        self.record = record
        self.session = session
        self._secret_values = secret_values
        self._monotonic_start = monotonic_start
        self.cancelled = False
        self.finished = False
        self._last_alt_frame = ""
        self._last_alt_rev = 0
        self._exit_observed_code: int | None = None
        self._last_drain_rev: int | None = None
        self._last_drain_activity_at: float | None = None
        self._pending_completion: tuple[int, float, str, str] | None = None
        self._pending_final_status: RunStatus | None = None
        self._pending_log_path: str = ""
        self._child_pid: int | None = None
        self._child_start_time: float | None = None
        try:
            raw_pid = session.process_id()
        except Exception:
            raw_pid = None
        if raw_pid and int(raw_pid) > 0:
            self._child_pid = int(raw_pid)
            self._child_start_time = process_start_time(self._child_pid)

    @classmethod
    def start(
        cls,
        plan: CommandPlan,
        *,
        profile_name: str | None = None,
        cols: int = 100,
        rows: int = 30,
        scrollback: int = 10000,
        destination_path: str = "",
        working_dir: str | None = None,
        session_factory: Callable[..., Any] | None = None,
    ) -> RunController:
        """Spawn ``plan`` inside a new embedded PTY and persist a RUNNING record."""
        if not plan.binary_path or not plan.argv:
            raise ValueError("CommandPlan must specify binary_path and argv.")

        resolved_bin = _resolve_binary(plan.binary_path)
        argv = [resolved_bin, *plan.argv]
        child_env = prepare_pty_environment(plan.env)
        secret_values = extract_secret_env_values(plan.env)

        safe_cwd = working_dir
        if not safe_cwd:
            home = Path.home()
            safe_cwd = str(home) if home.is_dir() else os.getcwd()

        target_profile = resolve_profile_name(profile_name)
        run_id = uuid.uuid4().hex[:10]
        display_cmd = (
            " ".join(plan.display_argv)
            if plan.display_argv
            else f"{resolved_bin} {' '.join(plan.argv)}"
        )
        dest = destination_path or _extract_destination_path(plan)
        now_iso = datetime.now(UTC).isoformat()

        record = RunRecord(
            run_id=run_id,
            profile_name=target_profile,
            tab_key=plan.tab_key,
            dry_run=bool(plan.dry_run),
            status=RunStatus.RUNNING,
            display_command=display_cmd,
            started_at=now_iso,
            destination_path=dest,
            owner_pid=os.getpid(),
            owner_start_time=process_start_time(os.getpid()),
        )

        # Persist the RUNNING record before allowing the child to execute so a
        # history failure cannot strand a live process with no record. Defer
        # retention pruning until completion so a failed spawn cannot drop history.
        upsert_run_record(record, prune=False)
        factory = session_factory or _default_session_factory
        try:
            session = factory(
                argv=argv,
                env=child_env,
                cwd=safe_cwd,
                cols=max(1, int(cols)),
                rows=max(1, int(rows)),
                scrollback=max(100, int(scrollback)),
            )
        except BaseException:
            try:
                delete_run_record(run_id, target_profile)
            except Exception:
                pass
            raise
        return cls(
            record=record,
            session=session,
            secret_values=secret_values,
            monotonic_start=time.monotonic(),
        )

    @property
    def run_id(self) -> str:
        return self.record.run_id

    def elapsed_seconds(self) -> float:
        if self.finished:
            return self.record.duration_seconds
        return max(0.0, time.monotonic() - self._monotonic_start)

    def poll(self) -> RunRecord | None:
        """Advance completion state once the PTY child exits; returns RunRecord when done."""
        if self.finished:
            return self.record

        # Snapshot alternate-screen content only when revision advances so
        # cancel/crash inside Bubbletea retains the last rendered frame cleanly.
        rev: int | None = None
        try:
            rev = int(self.session.revision())
            if rev != self._last_alt_rev:
                self._last_alt_rev = rev
                if self.session.snapshot().alt_screen:
                    frame_text = self.session.viewport_plain_text()
                    if frame_text.strip():
                        self._last_alt_frame = frame_text
        except Exception:
            pass

        if self._pending_completion is None:
            if self._exit_observed_code is None:
                exit_code = self.session.poll_exit()
                if exit_code is None:
                    return None
                self._exit_observed_code = int(exit_code)
                self._pending_final_status = (
                    RunStatus.CANCELLED
                    if self.cancelled
                    else (
                        RunStatus.SUCCEEDED if int(exit_code) == 0 else RunStatus.FAILED
                    )
                )
                self._last_drain_rev = rev
                self._last_drain_activity_at = time.monotonic()

            try:
                drained_fn = getattr(self.session, "output_drained", None)
                output_drained = bool(drained_fn()) if callable(drained_fn) else True
            except Exception:
                output_drained = True

            if not output_drained:
                now = time.monotonic()
                if rev is not None and rev != self._last_drain_rev:
                    self._last_drain_rev = rev
                    self._last_drain_activity_at = now
                grace = (
                    _CANCELLED_DRAIN_IDLE_SECONDS
                    if self.cancelled
                    else _POST_EXIT_DRAIN_IDLE_SECONDS
                )
                last_activity = (
                    self._last_drain_activity_at
                    if self._last_drain_activity_at is not None
                    else now
                )
                if now - last_activity < grace:
                    return None

            exit_code = self._exit_observed_code
            duration = max(0.0, time.monotonic() - self._monotonic_start)
            raw_log = ""
            try:
                raw_log = self.session.export_plain_text(True)
            except Exception:
                raw_log = ""
            alt_frame = ""
            if self._last_alt_frame.strip():
                alt_frame = redact_trailing_secret_prefixes(
                    redact_secrets(self._last_alt_frame, self._secret_values),
                    self._secret_values,
                )
            if not raw_log.strip() and alt_frame.strip():
                raw_log = alt_frame
            elif (
                alt_frame.strip()
                and self._last_alt_frame.strip() not in raw_log
                and alt_frame.strip() not in raw_log
            ):
                raw_log = (
                    f"{raw_log.rstrip()}\n\n--- Last TUI screen ---\n{alt_frame}"
                    if raw_log.strip()
                    else alt_frame
                )

            clean_log = redact_secrets(raw_log, self._secret_values)
            finished_at = datetime.now(UTC).isoformat()
            if self._pending_final_status is None:
                self._pending_final_status = (
                    RunStatus.CANCELLED
                    if self.cancelled
                    else (
                        RunStatus.SUCCEEDED if int(exit_code) == 0 else RunStatus.FAILED
                    )
                )
            self._pending_completion = (
                int(exit_code),
                duration,
                finished_at,
                clean_log,
            )

        exit_code_i, duration, finished_at, clean_log = self._pending_completion
        if not self._pending_log_path:
            try:
                log_path = save_run_log(
                    self.record.run_id,
                    clean_log,
                    profile_name=self.record.profile_name,
                )
                self._pending_log_path = str(log_path)
            except OSError as exc:
                _log.warning(
                    "Transient error saving run log %s: %s", self.record.run_id, exc
                )
                return None

        final_status = self._pending_final_status or (
            RunStatus.CANCELLED
            if self.cancelled
            else (RunStatus.SUCCEEDED if exit_code_i == 0 else RunStatus.FAILED)
        )
        candidate = RunRecord(
            run_id=self.record.run_id,
            profile_name=self.record.profile_name,
            tab_key=self.record.tab_key,
            dry_run=self.record.dry_run,
            status=final_status,
            display_command=self.record.display_command,
            started_at=self.record.started_at,
            finished_at=finished_at,
            duration_seconds=duration,
            exit_code=exit_code_i,
            log_path=self._pending_log_path,
            destination_path=self.record.destination_path,
            owner_pid=self.record.owner_pid,
            owner_start_time=self.record.owner_start_time,
        )
        try:
            upsert_run_record(candidate)
        except OSError as exc:
            _log.warning(
                "Transient error saving run history %s: %s", self.record.run_id, exc
            )
            return None

        self.record = candidate
        self._secret_values.clear()
        self._last_alt_frame = ""
        self._exit_observed_code = None
        self._last_drain_rev = None
        self._last_drain_activity_at = None
        self._pending_completion = None
        self._pending_final_status = None
        self.finished = True
        return self.record

    def send_interrupt(self) -> None:
        if not self.finished:
            self.session.send_interrupt()

    def cancel(self, grace_ms: int = 1500) -> RunRecord | None:
        """Request termination of the active PTY child tree and finalize history."""
        if self.finished:
            return self.record
        self.cancelled = True
        pid = self._child_pid
        start_time = self._child_start_time
        if pid is None:
            try:
                raw_pid = self.session.process_id()
            except Exception:
                raw_pid = None
            if raw_pid and int(raw_pid) > 0:
                pid = int(raw_pid)
                start_time = process_start_time(pid)
        captured_targets = _snapshot_process_tree(pid, start_time)
        try:
            self.session.terminate(grace_ms)
        finally:
            if captured_targets:
                _kill_process_tree_fallback(
                    pid,
                    start_time,
                    captured_targets=captured_targets,
                )
        return self.poll()

    def write_bytes(self, data: bytes) -> None:
        if data and not self.finished:
            self.session.write_bytes(data)

    def resize(self, cols: int, rows: int) -> None:
        self.session.resize(max(1, int(cols)), max(1, int(rows)))

    def set_theme_colors(
        self,
        fg: tuple[int, int, int],
        bg: tuple[int, int, int],
        cursor: tuple[int, int, int],
    ) -> None:
        self.session.set_theme_colors(fg, bg, cursor)
