"""Activity-based auto-pause detection for the Monitor subsystem.

Detects high-activity states (gaming, video editing, fullscreen apps)
using process name matching, CPU/GPU thresholds, and fullscreen detection.
"""

import logging
import sys
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from enum import Enum

from .appimage_detect import restore_appimage_ld_library_path
from .binary_manager import scrub_sensitive_env
from .monitor_config import ActivityConfig, ActivityPauseMethod

_log = logging.getLogger(__name__)


class ActivityState(str, Enum):
    IDLE = "idle"
    ACTIVE = "active"


class ActivityMonitor:
    """Monitors system activity and signals when to auto-pause uploads."""

    def __init__(
        self,
        config: ActivityConfig,
        on_activity_start: Callable[[str], None] | None = None,
        on_activity_end: Callable[[], None] | None = None,
    ):
        self._config = config
        self._on_activity_start = on_activity_start
        self._on_activity_end = on_activity_end
        self._current_state = ActivityState.IDLE
        self._active_since: float | None = None
        self._idle_since: float | None = None
        self._running = False
        self._lock = threading.Lock()
        self._timer: threading.Timer | None = None
        self._check_interval = 5  # seconds

    @property
    def is_active(self) -> bool:
        return self._current_state == ActivityState.ACTIVE

    def start(self) -> None:
        """Start periodic activity monitoring."""
        with self._lock:
            if self._running:
                return
            if not self._config.enabled:
                _log.info("Activity monitor disabled by config")
                return

            self._running = True
            self._schedule_next_check_unlocked()
        _log.info(
            "Activity monitor started (methods: %s)",
            [m.value for m in self._config.detection_methods],
        )

    def stop(self) -> None:
        """Stop monitoring."""
        with self._lock:
            self._running = False
            timer = self._timer
            self._timer = None
        if timer:
            timer.cancel()
        _log.info("Activity monitor stopped")

    def _schedule_next_check_unlocked(self) -> None:
        """Schedule the next activity check (caller must hold self._lock)."""
        if not self._running:
            return
        if self._timer is not None:
            self._timer.cancel()
        timer = threading.Timer(self._check_interval, self._check_activity)
        timer.daemon = True
        self._timer = timer
        timer.start()

    def _schedule_next_check(self) -> None:
        """Schedule the next activity check."""
        with self._lock:
            self._schedule_next_check_unlocked()

    def _check_activity(self) -> None:
        """Run all enabled detection methods and update state."""
        with self._lock:
            if not self._running:
                return

        try:
            active = False
            reason = ""

            for method in self._config.detection_methods:
                if method == ActivityPauseMethod.PROCESS_LIST:
                    proc_result = self._check_processes()
                    if proc_result:
                        active = True
                        reason = proc_result
                        break

                elif method == ActivityPauseMethod.CPU_THRESHOLD:
                    if self._check_cpu():
                        active = True
                        reason = f"CPU above {self._config.cpu_threshold_percent}%"
                        break

                elif method == ActivityPauseMethod.GPU_THRESHOLD:
                    if self._check_gpu():
                        active = True
                        reason = f"GPU above {self._config.gpu_threshold_percent}%"
                        break

                elif method == ActivityPauseMethod.FULLSCREEN:
                    if self._check_fullscreen():
                        active = True
                        reason = "Fullscreen application detected"
                        break

            now = datetime.now(UTC).timestamp()
            start_callback: Callable[[str], None] | None = None
            end_callback: Callable[[], None] | None = None
            with self._lock:
                if not self._running:
                    return
                if active:
                    # Measure the resume grace period from the END of
                    # activity, not from before it started.
                    self._idle_since = None
                    if self._active_since is None:
                        self._active_since = now
                    elapsed = now - self._active_since
                    if elapsed >= self._config.activity_grace_seconds:
                        if self._current_state != ActivityState.ACTIVE:
                            self._current_state = ActivityState.ACTIVE
                            _log.info("Activity detected: %s", reason)
                            start_callback = self._on_activity_start
                else:
                    self._active_since = None
                    if self._idle_since is None:
                        self._idle_since = now
                    elapsed_idle = now - self._idle_since
                    if elapsed_idle >= self._config.resume_grace_seconds:
                        if self._current_state == ActivityState.ACTIVE:
                            self._current_state = ActivityState.IDLE
                            _log.info("Activity ended — resuming uploads")
                            end_callback = self._on_activity_end

            if start_callback:
                start_callback(reason)
            elif end_callback:
                end_callback()

        except Exception:
            _log.debug("Activity check error", exc_info=True)
        finally:
            self._schedule_next_check()

    def _check_processes(self) -> str | None:
        """Check if any monitored processes are running."""
        try:
            import psutil

            names_lower = {p.lower() for p in self._config.monitored_processes}
            for proc in psutil.process_iter(["name"]):
                try:
                    name = proc.info["name"] or ""
                    if name.lower() in names_lower:
                        return f"Process running: {name}"
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue
        except ImportError:
            # Fallback: use tasklist on Windows
            if sys.platform.startswith("win"):
                return self._check_processes_windows()
        return None

    def _check_processes_windows(self) -> str | None:
        """Fallback process check using tasklist on Windows."""
        try:
            import subprocess

            result = subprocess.run(
                ["tasklist", "/FO", "CSV", "/NH"],
                env=restore_appimage_ld_library_path(scrub_sensitive_env()),
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            running = set()
            for line in result.stdout.lower().splitlines():
                parts = line.replace('"', "").split(",")
                if parts:
                    running.add(parts[0].strip())
            for proc_name in self._config.monitored_processes:
                if proc_name.lower() in running:
                    return f"Process running: {proc_name}"
        except Exception:
            pass
        return None

    def _check_cpu(self) -> bool:
        """Check if CPU usage exceeds threshold."""
        try:
            import psutil

            cpu = psutil.cpu_percent(interval=1)
            return cpu >= self._config.cpu_threshold_percent
        except ImportError:
            return False

    def _check_gpu(self) -> bool:
        """Check GPU usage (platform-specific)."""
        if not sys.platform.startswith("win"):
            return False

        # Try nvidia-smi
        try:
            import subprocess

            result = subprocess.run(
                [
                    "nvidia-smi",
                    "--query-gpu=utilization.gpu",
                    "--format=csv,noheader,nounits",
                ],
                env=restore_appimage_ld_library_path(scrub_sensitive_env()),
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            for line in result.stdout.strip().splitlines():
                try:
                    gpu_pct = int(line.strip())
                    if gpu_pct >= self._config.gpu_threshold_percent:
                        return True
                except ValueError:
                    continue
        except Exception:
            pass

        return False

    def _check_fullscreen(self) -> bool:
        """Detect if a fullscreen application is active."""
        if sys.platform.startswith("win"):
            try:
                import ctypes

                windll = getattr(ctypes, "windll", None)
                if not windll:
                    return False
                user32 = getattr(windll, "user32", None)
                if not user32:
                    return False

                from ctypes.wintypes import HWND

                user32.GetForegroundWindow.restype = HWND
                user32.GetForegroundWindow.argtypes = []

                hwnd = user32.GetForegroundWindow()
                if not hwnd:
                    return False

                screen_width = user32.GetSystemMetrics(0)  # SM_CXSCREEN
                screen_height = user32.GetSystemMetrics(1)  # SM_CYSCREEN

                class RECT(ctypes.Structure):
                    _fields_ = [
                        ("left", ctypes.c_long),
                        ("top", ctypes.c_long),
                        ("right", ctypes.c_long),
                        ("bottom", ctypes.c_long),
                    ]

                user32.GetWindowRect.restype = ctypes.c_bool
                user32.GetWindowRect.argtypes = [HWND, ctypes.POINTER(RECT)]

                rect = RECT()
                if user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                    width = rect.right - rect.left
                    height = rect.bottom - rect.top
                    if width >= screen_width and height >= screen_height:
                        return True

            except Exception:
                pass

        return False


def check_processes_running(process_names: list[str]) -> set[str]:
    """Quick one-shot check: which processes from the list are running.

    Args:
        process_names: List of process names (e.g., ['obs64.exe', 'blender.exe']).

    Returns:
        Set of process names that are currently running.
    """
    running = set()
    names_lower = {p.lower() for p in process_names}
    try:
        import psutil

        for proc in psutil.process_iter(["name"]):
            try:
                name = proc.info["name"] or ""
                if name.lower() in names_lower:
                    running.add(name)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
    except ImportError:
        pass
    return running
