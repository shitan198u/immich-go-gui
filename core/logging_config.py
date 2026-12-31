"""Rotating file logger for the GUI. Qt-free."""

from __future__ import annotations

import logging
import os
import stat
import sys
from logging.handlers import RotatingFileHandler

from .config_manager import default_config_dir


def _open_private_log_stream(path: str, mode: str, encoding: str | None):
    """Open a POSIX log file without following symlinks or blocking on FIFOs."""
    flags = (
        os.O_WRONLY
        | os.O_CREAT
        | (os.O_TRUNC if "w" in mode else os.O_APPEND)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    fd = os.open(path, flags, 0o600)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise OSError(f"Refusing to log to non-regular file: {path}")
        if hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)
        return os.fdopen(fd, mode, encoding=encoding)
    except BaseException:
        os.close(fd)
        raise


class _PrivateRotatingFileHandler(RotatingFileHandler):
    """RotatingFileHandler that keeps POSIX log files private and symlink-safe."""

    def _open(self):
        if os.name == "posix":
            return _open_private_log_stream(self.baseFilename, self.mode, self.encoding)
        return super()._open()


def setup_logging(level: int = logging.INFO) -> logging.Logger:
    log_dir = default_config_dir() / "logs"
    if not log_dir.exists():
        log_dir.mkdir(parents=True, exist_ok=True)
        if os.name == "posix":
            try:
                os.chmod(log_dir, 0o700)
            except OSError:
                pass
    log_file = log_dir / "immich-go-gui.log"

    logger = logging.getLogger("immich_go_gui")
    logger.setLevel(level)
    if not logger.handlers:
        if os.name == "posix":
            try:
                stream = _open_private_log_stream(str(log_file), "a", "utf-8")
                stream.close()
            except OSError as exc:
                print(
                    f"immich-go-gui: refusing unsafe log file {log_file}: {exc}",
                    file=sys.stderr,
                )
                return logger
        handler = _PrivateRotatingFileHandler(
            log_file, maxBytes=2_000_000, backupCount=3, encoding="utf-8"
        )
        handler.setFormatter(
            logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
        )
        logger.addHandler(handler)
    return logger
