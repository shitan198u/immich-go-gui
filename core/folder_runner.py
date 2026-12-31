"""Hidden immich-go process runner for the Monitor subsystem.

Runs immich-go upload commands as hidden subprocesses (no terminal popup),
captures stdout/stderr for logging, and supports cancellation.
"""

import logging
import os
import stat
import subprocess
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from .appimage_detect import restore_appimage_ld_library_path
from .binary_manager import _terminate_process, scrub_sensitive_env
from .folder_filters import should_skip_file
from .monitor_config import FolderFilter, MonitorConfig
from .run_engine import extract_secret_env_values

_log = logging.getLogger(__name__)


@dataclass
class UploadResult:
    """Result of a single folder upload attempt."""

    folder: str
    success: bool
    exit_code: int = 0
    message: str = ""
    log_file: str = ""
    files_uploaded: int = 0
    files_skipped: int = 0
    files_errored: int = 0
    duration_seconds: float = 0

    @property
    def ok(self) -> bool:
        return self.success


@dataclass
class RunnerState:
    """Mutable state for the current batch run (not persisted)."""

    running: bool = False
    paused: bool = False
    cancelled: bool = False
    pause_event: threading.Event = field(default_factory=threading.Event)
    cancel_event: threading.Event = field(default_factory=threading.Event)
    total_folders: int = 0
    completed_folders: int = 0
    current_folder: str = ""
    current_file: str = ""
    total_uploaded: int = 0
    total_skipped: int = 0
    total_errored: int = 0
    failed_folders: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def reset(self) -> None:
        with self._lock:
            self.running = True
            self.paused = False
            self.cancelled = False
            self.pause_event.set()  # not paused initially
            self.cancel_event.clear()
            self.total_folders = 0
            self.completed_folders = 0
            self.current_folder = ""
            self.current_file = ""
            self.total_uploaded = 0
            self.total_skipped = 0
            self.total_errored = 0
            self.failed_folders = 0

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "running": self.running,
                "paused": self.paused,
                "cancelled": self.cancelled,
                "total_folders": self.total_folders,
                "completed_folders": self.completed_folders,
                "current_folder": self.current_folder,
                "current_file": self.current_file,
                "total_uploaded": self.total_uploaded,
                "total_skipped": self.total_skipped,
                "total_errored": self.total_errored,
                "failed_folders": self.failed_folders,
            }

    def get_running(self) -> bool:
        with self._lock:
            return self.running

    def set_running(self, value: bool) -> None:
        with self._lock:
            self.running = value

    def get_paused(self) -> bool:
        with self._lock:
            return self.paused

    def set_paused(self, value: bool) -> None:
        with self._lock:
            self.paused = value

    def get_current_folder(self) -> str:
        with self._lock:
            return self.current_folder

    def set_current_folder(self, value: str) -> None:
        with self._lock:
            self.current_folder = value

    def get_current_file(self) -> str:
        with self._lock:
            return self.current_file

    def set_current_file(self, value: str) -> None:
        with self._lock:
            self.current_file = value

    def get_completed_folders(self) -> int:
        with self._lock:
            return self.completed_folders

    def set_completed_folders(self, value: int) -> None:
        with self._lock:
            self.completed_folders = value

    def get_total_folders(self) -> int:
        with self._lock:
            return self.total_folders

    def set_total_folders(self, value: int) -> None:
        with self._lock:
            self.total_folders = value

    def increment_counters(
        self,
        uploaded: int = 0,
        skipped: int = 0,
        errored: int = 0,
        failed_folders: int = 0,
    ) -> None:
        with self._lock:
            self.total_uploaded += uploaded
            self.total_skipped += skipped
            self.total_errored += errored
            self.failed_folders += failed_folders

    def set_aggregate_counters(
        self,
        total_uploaded: int,
        total_skipped: int,
        total_errored: int,
        failed_folders: int,
    ) -> None:
        with self._lock:
            self.total_uploaded = total_uploaded
            self.total_skipped = total_skipped
            self.total_errored = total_errored
            self.failed_folders = failed_folders

    def get_aggregate_counters(self) -> tuple[int, int, int, int]:
        with self._lock:
            return (
                self.total_uploaded,
                self.total_skipped,
                self.total_errored,
                self.failed_folders,
            )


def count_pending_files(
    folder: str,
    since_utc: datetime,
    filter_rules: FolderFilter,
) -> int:
    """Count how many files in a folder are newer than since_utc and pass filters."""
    import fnmatch

    count = 0
    if not os.path.isdir(folder):
        return 0

    start_boundary = since_utc.replace(hour=0, minute=0, second=0, microsecond=0)

    for root, dirs, files in os.walk(folder):
        # Filter directories in-place using FolderFilter semantics
        pruned = []
        for d in dirs:
            if filter_rules.skip_hidden and d.startswith("."):
                continue
            dir_path = os.path.join(root, d).replace("\\", "/")
            skip = False
            for pattern in filter_rules.exclude_patterns:
                if fnmatch.fnmatch(dir_path, pattern) or fnmatch.fnmatch(d, pattern):
                    skip = True
                    break
            if not skip:
                pruned.append(d)
        dirs[:] = pruned

        for f in files:
            fpath = os.path.join(root, f)
            try:
                mtime = datetime.fromtimestamp(os.path.getmtime(fpath), tz=UTC)
                if mtime >= start_boundary and not should_skip_file(
                    fpath, filter_rules
                ):
                    count += 1
            except OSError:
                continue
    return count


def _open_upload_log(log_dir: str, safe_folder_key: str) -> tuple[str, Any]:
    """Exclusively create a private (0o600) upload log without following symlinks."""
    if os.name == "posix" and os.path.islink(log_dir):
        raise OSError(f"Refusing symlinked monitor log directory: {log_dir}")
    os.makedirs(log_dir, mode=0o700, exist_ok=True)
    if os.name == "posix":
        try:
            st = os.lstat(log_dir)
            if not stat.S_ISDIR(st.st_mode):
                raise OSError(f"Monitor log path is not a directory: {log_dir}")
            os.chmod(log_dir, 0o700)
        except OSError:
            pass
    stamp = datetime.now(UTC).strftime("%Y-%m-%d-%H%M%S")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    for suffix in ("", *tuple(f"-{i}" for i in range(1, 100))):
        candidate = os.path.join(
            log_dir, f"upload-{stamp}-{safe_folder_key}{suffix}.log"
        )
        try:
            fd = os.open(candidate, flags, 0o600)
        except FileExistsError:
            continue
        try:
            return candidate, os.fdopen(fd, "w", encoding="utf-8")
        except BaseException:
            try:
                os.close(fd)
            except OSError:
                pass
            raise
    raise FileExistsError("Could not allocate unique upload log filename")


def run_folder_upload(
    folder: str,
    config: MonitorConfig,
    server_url: str,
    api_key: str,
    since_utc: datetime,
    log_dir: str,
    state: RunnerState,
    on_log: Callable[[str, str], None] | None = None,
    advanced_state: dict | None = None,
    skip_ssl: bool = False,
    client_timeout_minutes: int = 60,
) -> UploadResult:
    """Run immich-go upload for a single folder as a hidden subprocess.

    Args:
        folder: Source folder path.
        config: Monitor configuration.
        server_url: Immich server URL.
        api_key: Immich API key.
        since_utc: Only upload files modified since this timestamp.
        log_dir: Directory for log output.
        state: Shared runner state for pause/cancel coordination.
        on_log: Callback(folder_key, log_line) for live progress.
        advanced_state: Advanced upload-folder flag state.
        skip_ssl: Skip SSL verification (from application configuration).
        client_timeout_minutes: immich-go client timeout (from app config).

    Returns:
        UploadResult with success/failure details.
    """
    import time

    start_time = time.monotonic()
    folder_key = os.path.basename(folder) or "root"
    safe_folder_key = "".join(
        char if char.isalnum() or char in "-_" else "_" for char in folder_key
    )
    state.set_current_folder(folder_key)

    log_file = ""
    log_handle = None
    try:
        log_file, log_handle = _open_upload_log(log_dir, safe_folder_key)
        log_handle.write(f"Folder: {folder}\n")
        log_handle.write(f"Since: {since_utc.isoformat()}\n\n")
        log_handle.flush()
    except OSError:
        if log_handle is not None:
            try:
                log_handle.close()
            except OSError:
                pass
            log_handle = None
        log_file = ""

    result = UploadResult(folder=folder, success=False, log_file=log_file)

    secret_candidates: list[str] = [api_key]
    secrets = sorted(
        {s for s in secret_candidates if s and len(s) > 3},
        key=len,
        reverse=True,
    )

    def _mask_text(text: str) -> str:
        masked = text
        for sec in secrets:
            masked = masked.replace(sec, "********")
        return masked

    if on_log:
        on_log(folder_key, f"Starting upload: {folder}")
        on_log(folder_key, f"  Since: {since_utc.strftime('%Y-%m-%d %H:%M:%S')} UTC")

    try:
        # Resolve immich-go binary via the binary manager (the installed
        # build keeps it in BinaryManager's versioned directory).
        binary = _resolve_binary_path()

        # Build command (uses build_plan_from_state when advanced_state is set)
        plan = _build_upload_plan(
            folder,
            config,
            server_url,
            api_key,
            since_utc,
            advanced_state,
            binary_path=binary,
            skip_ssl=skip_ssl,
            client_timeout_minutes=client_timeout_minutes,
        )
        if plan.errors:
            raise ValueError("Invalid upload command: " + "; ".join(plan.errors))
        args = plan.argv

        # Scrub host secrets (GITHUB_TOKEN, etc.) from the child env and
        # restore pre-AppImage LD_LIBRARY_PATH when running inside an AppImage.
        env = restore_appimage_ld_library_path(scrub_sensitive_env(plan.env))

        secret_candidates.extend(extract_secret_env_values(plan.env))
        secrets = sorted(
            {s for s in secret_candidates if s and len(s) > 3},
            key=len,
            reverse=True,
        )

        with subprocess.Popen(
            [binary] + args,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            env=env,
        ) as proc:
            # ``select.select`` cannot be used with Windows pipe handles;
            # Windows raises WinError 10038 because only sockets are valid
            # there.  Use reader threads and a queue for both platforms.
            import queue

            output_queue: queue.Queue[tuple[str, str | None]] = queue.Queue()

            def _read_output(stream, name: str) -> None:
                try:
                    for output_line in iter(stream.readline, ""):
                        output_queue.put((name, output_line.rstrip("\n")))
                finally:
                    output_queue.put((name, None))

            readers = [
                threading.Thread(
                    target=_read_output,
                    args=(proc.stdout, "stdout"),
                    daemon=True,
                ),
                threading.Thread(
                    target=_read_output,
                    args=(proc.stderr, "stderr"),
                    daemon=True,
                ),
            ]
            for reader in readers:
                reader.start()

            try:
                closed_streams = 0
                cancelled = False
                child_suspended = False
                while proc.poll() is None or closed_streams < len(readers):
                    # Check cancel
                    if state.cancel_event.is_set():
                        if child_suspended:
                            _resume_process(proc.pid)
                            child_suspended = False
                        _terminate_process(proc)
                        result.success = False
                        result.message = "Cancelled"
                        if on_log:
                            on_log(folder_key, "[cancelled] Upload cancelled")
                        cancelled = True
                        break

                    # Check pause: actually suspend the child so no upload
                    # work happens while paused.
                    if not state.pause_event.is_set():
                        if not child_suspended:
                            _suspend_process(proc.pid)
                            child_suspended = True
                        state.pause_event.wait(timeout=0.5)
                        continue
                    if child_suspended:
                        _resume_process(proc.pid)
                        child_suspended = False

                    try:
                        stream_name, line = output_queue.get(timeout=0.2)
                    except queue.Empty:
                        continue
                    if line is None:
                        closed_streams += 1
                        continue
                    if line.strip():
                        masked_line = _mask_text(line)
                        formatted_log = (
                            masked_line
                            if stream_name == "stdout"
                            else f"[stderr] {masked_line}"
                        )
                        if on_log:
                            on_log(folder_key, formatted_log)
                        if log_handle:
                            try:
                                log_handle.write(formatted_log + "\n")
                                log_handle.flush()
                            except OSError:
                                pass
                        if "Uploaded" in line or "uploading" in line.lower():
                            state.set_current_file(masked_line.strip())
                        _tally_report_line(line, result)

                for reader in readers:
                    reader.join(timeout=2)

            except Exception:
                proc.kill()
                raise

            if not cancelled:
                result.exit_code = (
                    proc.returncode if proc.returncode is not None else -1
                )
                result.success = result.exit_code == 0

                # File counts are only reported when an explicit immich-go
                # summary parse is available; otherwise they stay 0 so the
                # GUI never shows wrong numbers.

                if result.success:
                    result.message = "Completed"
                else:
                    result.message = f"Exited with code {result.exit_code}"

    except FileNotFoundError:
        result.success = False
        result.message = "immich-go binary not found"
        if on_log:
            on_log(folder_key, f"[error] {result.message}")
    except Exception as exc:
        result.success = False
        result.message = _mask_text(str(exc))
        if on_log:
            on_log(folder_key, f"[error] {result.message}")

    if log_handle is not None:
        try:
            log_handle.write(
                f"\nResult: {'success' if result.success else 'failed'} "
                f"(exit {result.exit_code})\n"
            )
            log_handle.write(f"Message: {result.message}\n")
        except OSError:
            pass
        finally:
            try:
                log_handle.close()
            except OSError:
                pass

    result.duration_seconds = time.monotonic() - start_time
    return result


def _glob_to_immich_ban_dir_pattern(pattern: str) -> str | None:
    """Convert a directory-exclusion glob into a boundary-safe immich-go dir ban.

    immich-go's ``--ban-file`` translates globs to unanchored regexes, so file
    patterns like ``**/private/*.jpg`` would over-match ``a.jpg.heic``. Pure
    directory segment exclusions (e.g. ``**/@eaDir/**`` or ``@eaDir/``) map cleanly
    to ``/<segment>/`` (``dirOnly = true`` and anchored at ``(^|/)`` in
    immich-go). Non-directory globs return ``None`` rather than risking false
    file exclusions.
    """
    norm = pattern.strip().replace("\\", "/")
    if not norm:
        return None
    if norm.endswith("/**"):
        norm = norm[:-2]
    if not norm.endswith("/"):
        return None
    seg = norm[:-1]
    if seg.startswith("**/"):
        seg = seg[3:]
    elif seg.startswith("/"):
        seg = seg[1:]
    if not seg or any(ch in seg for ch in ("/", "*", "?", "[", "]")):
        return None
    escaped = "".join("\\" + ch if ch in ("+", "{", "}") else ch for ch in seg)
    return f"/{escaped}/"


def _build_upload_plan(
    folder: str,
    config: MonitorConfig,
    server_url: str,
    api_key: str,
    since_utc: datetime,
    advanced_state: dict | None = None,
    binary_path: str = "",
    skip_ssl: bool = False,
    client_timeout_minutes: int = 60,
):
    """Build the immich-go CommandPlan for an upload.

    Always uses build_plan_from_state() so that the same flag registry,
    validation system, and env-var secret delivery as the Upload tab applies.
    Advanced flags from the Monitor tab's Advanced Flags card are included
    when advanced_state is provided.

    Album/stacking choices are intentionally safe defaults (NoStack): monitor
    runs must not silently destroy or discard burst/RAW assets without
    explicit configuration.

    Raises:
        ValueError: when the plan contains validation errors, so no
            malformed command is ever launched.

    Returns:
        CommandPlan with .argv, .env, .errors, .warnings
    """
    from .command_builder import build_plan_from_state
    from .network import normalize_server_url
    from .validation import validate_server_url

    normalized_url = normalize_server_url(server_url)
    url_ok, url_err = validate_server_url(normalized_url)
    if not url_ok:
        msg = url_err or "Invalid server URL"
        _log.warning("Invalid monitor server URL: %s", msg)
        raise ValueError(msg)

    date_range = (
        f"{since_utc.strftime('%Y-%m-%d')},{datetime.now(UTC).strftime('%Y-%m-%d')}"
    )

    config_state = {
        "server": normalized_url,
        "api_key": api_key,
        "skip-ssl": skip_ssl,
        "client_timeout_minutes": client_timeout_minutes,
    }
    tab_state = {
        "path": folder,
        "folder-album": "NONE",
        "into-album": "",
        "manage-burst": "NoStack",
        "manage-raw-jpeg": "NoStack",
        "manage-heic-jpeg": "NoStack",
        "date-range": date_range,
    }

    effective_advanced = (
        dict(advanced_state) if isinstance(advanced_state, dict) else {}
    )
    folder_filter = config.get_folder_filter(folder)
    if folder_filter is not None:
        if folder_filter.include_extensions and not effective_advanced.get(
            "include-ext", {}
        ).get("enabled"):
            effective_advanced["include-ext"] = {
                "enabled": True,
                "value": ",".join(folder_filter.include_extensions),
            }
        if folder_filter.exclude_extensions and not effective_advanced.get(
            "exclude-ext", {}
        ).get("enabled"):
            effective_advanced["exclude-ext"] = {
                "enabled": True,
                "value": ",".join(folder_filter.exclude_extensions),
            }
        if folder_filter.exclude_patterns and not effective_advanced.get(
            "ban-file", {}
        ).get("enabled"):
            ban_dirs: list[str] = []
            unsupported: list[str] = []
            for p in folder_filter.exclude_patterns:
                converted = _glob_to_immich_ban_dir_pattern(p)
                if converted is None:
                    unsupported.append(p)
                else:
                    ban_dirs.append(converted)
            if unsupported:
                joined = ", ".join(unsupported)
                msg = (
                    "Unsupported folder exclude_patterns for immich-go --ban-file "
                    f"({joined}); use directory patterns ending in '/' or '/**', "
                    "exclude_extensions, or Advanced --ban-file."
                )
                _log.warning("Command plan errors: [%s]", msg)
                raise ValueError(msg)
            if ban_dirs:
                effective_advanced["ban-file"] = {
                    "enabled": True,
                    "value": "\n".join(ban_dirs),
                }

    plan = build_plan_from_state(
        tab_key="upload-folder",
        config_state=config_state,
        tab_state=tab_state,
        binary_path=binary_path or "./immich-go",
        dry_run=False,
        advanced_state=effective_advanced or None,
    )

    if plan.errors:
        _log.warning("Command plan errors: %s", plan.errors)
        raise ValueError("; ".join(plan.errors))
    if plan.warnings:
        _log.info("Command plan warnings: %s", plan.warnings)

    # The monitor runs immich-go as a hidden subprocess with piped stdout.
    # Without --no-ui the interactive TUI starts up and, because stdout is
    # not a terminal, never exits after the upload completes — leaving the
    # run stuck in "running" and the process lingering.  Force headless mode.
    # plan.argv is "cmd_parts + options + positional path"; Go's flag parser
    # stops at the first positional argument, so --no-ui must precede it.
    from .cli_schema import TAB_COMMANDS
    from .command_builder import mask_command_for_display

    cmd_count = len(TAB_COMMANDS.get("upload-folder", ()))
    plan.argv.insert(cmd_count, "--no-ui")
    plan.display_argv = mask_command_for_display(
        [binary_path or "./immich-go"] + plan.argv
    )

    return plan


def _resolve_binary_path() -> str:
    """Find the immich-go binary via the binary manager.

    Raises:
        FileNotFoundError: when no managed binary exists, so callers report
            a clear error instead of launching a bogus command.
    """
    from .binary_manager import get_binary_path

    path = get_binary_path()
    if not path:
        raise FileNotFoundError("immich-go binary not found")
    return path


def _tally_report_line(line: str, result: UploadResult) -> None:
    """Update UploadResult file counts from immich-go report output lines.

    immich-go emits a running summary line such as::

        Immich read 100%, Assets found: 8, Upload errors: 0, Uploaded 1

    and an Asset Tracking Report whose lifecycle lines look like::

        uploaded successfully              :       1  (4.2 MB)
        server has duplicate               :       7  (22.3 MB)

    These are parsed so the GUI can report accurate totals instead of 0.
    Regexes are anchored to the report fields so unrelated lines are ignored.
    """
    import re

    try:
        # The whole-run summary line can carry several fields at once, e.g.
        #   "Immich read 100%, Assets found: 8, Upload errors: 0, Uploaded 1"
        # so parse every field on the line rather than returning on the first.
        m = re.search(r"[Uu]pload errors?:\s*(\d+)", line)
        if m:
            result.files_errored = int(m.group(1))
        m = re.search(r"\bUploaded\s+(\d+)\s*$", line)
        if m:
            result.files_uploaded = int(m.group(1))
        # Asset Tracking Report lifecycle lines (count then size in parens).
        m = re.search(r"uploaded successfully(?:\s*:\s*|\s+)(\d+)", line)
        if m:
            result.files_uploaded = int(m.group(1))
        m = re.search(r"server has duplicate(?:\s*:\s*|\s+)(\d+)", line)
        if m:
            result.files_skipped = int(m.group(1))
        # Regular per-file progress like "Uploading file=..." is ignored;
        # only the whole-run summary and report tallies are captured.
    except (ValueError, TypeError):
        pass


def _suspend_process(pid: int) -> None:
    """Suspend a child process; best-effort, never raises."""
    try:
        import psutil
    except ImportError:
        return
    try:
        psutil.Process(pid).suspend()
    except psutil.Error:
        pass


def _resume_process(pid: int) -> None:
    """Resume a suspended child process; best-effort, never raises."""
    try:
        import psutil
    except ImportError:
        return
    try:
        psutil.Process(pid).resume()
    except psutil.Error:
        pass
