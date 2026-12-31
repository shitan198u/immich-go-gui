"""Shared cross-platform advisory file lock with symlink and re-entrancy safety."""

from __future__ import annotations

import contextlib
import os
import stat
import sys
import threading
from collections.abc import Generator
from pathlib import Path

_locks_guard = threading.Lock()
_thread_locks: dict[Path, threading.RLock] = {}
_lock_depths = threading.local()


def _thread_lock_for_path(lock_path: Path) -> threading.RLock:
    key = lock_path.resolve()
    with _locks_guard:
        lock = _thread_locks.get(key)
        if lock is None:
            lock = threading.RLock()
            _thread_locks[key] = lock
        return lock


@contextlib.contextmanager
def file_lock(
    lock_path: Path, *, thread_lock: threading.RLock | None = None
) -> Generator[None]:
    """Serialize read-modify-write access to *lock_path* across threads and processes.

    On POSIX, opens with ``O_NOFOLLOW | O_NONBLOCK``, rejects non-regular files,
    and forces mode ``0o600`` via ``fchmod``. Re-entrant per thread and path.
    """
    resolved = lock_path.resolve()
    tlock = thread_lock if thread_lock is not None else _thread_lock_for_path(lock_path)
    with tlock:
        depths: dict[Path, int] = getattr(_lock_depths, "map", None) or {}
        _lock_depths.map = depths
        depth = depths.get(resolved, 0)
        if depth:
            depths[resolved] = depth + 1
            try:
                yield
            finally:
                depths[resolved] = depth
            return

        lock_path.parent.mkdir(parents=True, exist_ok=True)
        open_flags = (
            os.O_RDWR
            | os.O_CREAT
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_NONBLOCK", 0)
            | getattr(os, "O_BINARY", 0)
        )
        fd = os.open(lock_path, open_flags, 0o600)
        try:
            if os.name == "posix":
                st = os.fstat(fd)
                if not stat.S_ISREG(st.st_mode):
                    raise OSError(f"Refusing non-regular lock file: {lock_path}")
                if hasattr(os, "fchmod"):
                    os.fchmod(fd, 0o600)
            fh = os.fdopen(fd, "a+b")
            fd = -1
        except BaseException:
            if fd != -1:
                os.close(fd)
            raise

        with fh:
            if sys.platform.startswith("win"):
                import msvcrt

                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl

                fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            depths[resolved] = 1
            try:
                yield
            finally:
                depths.pop(resolved, None)
                if sys.platform.startswith("win"):
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
