"""Shared scrubbed subprocess probe helper for core modules."""

from __future__ import annotations

import subprocess
from collections.abc import Sequence

from .appimage_detect import restore_appimage_ld_library_path


def run_probe(
    cmd: Sequence[str],
    *,
    timeout: float = 5,
    encoding: str | None = None,
    errors: str | None = None,
    env: dict[str, str] | None = None,
    check: bool = False,
) -> subprocess.CompletedProcess[str]:
    """Run an external probe command with sensitive env vars scrubbed and AppImage LD restored."""
    from .binary_manager import scrub_sensitive_env

    effective_env = (
        env
        if env is not None
        else restore_appimage_ld_library_path(scrub_sensitive_env())
    )
    if encoding is not None:
        return subprocess.run(
            list(cmd),
            capture_output=True,
            text=True,
            timeout=timeout,
            env=effective_env,
            check=check,
            encoding=encoding,
            errors=errors,
        )
    if errors is not None:
        return subprocess.run(
            list(cmd),
            capture_output=True,
            text=True,
            timeout=timeout,
            env=effective_env,
            check=check,
            errors=errors,
        )
    return subprocess.run(
        list(cmd),
        capture_output=True,
        text=True,
        timeout=timeout,
        env=effective_env,
        check=check,
    )
