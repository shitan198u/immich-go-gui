"""Rotating file logger for the GUI. Qt-free."""

from __future__ import annotations

import logging
import os
from logging.handlers import RotatingFileHandler

from .config_manager import default_config_dir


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
                fd = os.open(
                    log_file,
                    os.O_WRONLY
                    | os.O_CREAT
                    | os.O_APPEND
                    | getattr(os, "O_NOFOLLOW", 0),
                    0o600,
                )
                try:
                    if hasattr(os, "fchmod"):
                        os.fchmod(fd, 0o600)
                finally:
                    os.close(fd)
            except OSError:
                pass
        handler = RotatingFileHandler(
            log_file, maxBytes=2_000_000, backupCount=3, encoding="utf-8"
        )
        handler.setFormatter(
            logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
        )
        logger.addHandler(handler)
    return logger
