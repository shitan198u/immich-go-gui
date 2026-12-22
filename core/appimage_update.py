"""In-place AppImage self-update executor (Qt-free).

Two paths, fail-closed, running AppImage untouched on any failure:

1. Delta: ``appimageupdatetool`` (AppImageUpdate) reads the embedded
   ``zsync|...`` update info, downloads only the changed blocks from the
   published ``.zsync`` file, and replaces the AppImage in place.
2. Fallback: full download of the new AppImage asset, SHA-256 verified
   against the published ``*-linux-SHA256SUMS.txt`` manifest, then an
   atomic ``os.replace``. Pre-this-feature AppImages have no embedded
   update info and always take this path.

The upstream tool publishes per-asset SHA-256 digests via the GitHub API
(verified 2026-12-20 for ``appimageupdatetool-x86_64.AppImage`` at tag
``2.0.0-alpha-1-20251018``); the pinned digest below is verified before
the tool runs, so a tampered tool download fails closed too.
"""

from __future__ import annotations

import logging
import os
import subprocess
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from core.app_update import (
    GuiReleaseInfo,
    download_file,
    fetch_linux_checksum_manifest,
    find_appimage_asset,
    verify_sha256_file,
)
from core.appimage_detect import (
    appimage_update_capable,
    get_appimage_info,
    read_appimage_update_info,
)

_log = logging.getLogger(__name__)

# Pinned upstream appimageupdatetool release (AppImage/AppImageUpdate).
APPIMAGEUPDATE_VERSION = "2.0.0-alpha-1-20251018"
APPIMAGEUPDATETOOL_NAME = "appimageupdatetool-x86_64.AppImage"
APPIMAGEUPDATETOOL_URL = (
    "https://github.com/AppImage/AppImageUpdate/releases/download/"
    f"{APPIMAGEUPDATE_VERSION}/{APPIMAGEUPDATETOOL_NAME}"
)
# SHA-256 of appimageupdatetool-x86_64.AppImage at the pinned tag, from
# the GitHub release API digest field (verified 2026-12-20).
APPIMAGEUPDATETOOL_SHA256 = (
    "d976cdac667b03dee8cb23fb95ef74b042c406c5cbab3ff294d2b16efeaff84f"
)
APPIMAGEUPDATETOOL_TIMEOUT = 300
UPDATE_CACHE_DIR = "immich-go-gui-update"


@dataclass
class AppImageUpdateResult:
    ok: bool
    message: str
    relaunch_command: list[str] | None = None  # GUI quits, then relaunches


def _update_dir(version: str) -> Path:
    return Path(tempfile.gettempdir()) / UPDATE_CACHE_DIR / version


def _ensure_updatetool(
    dest_dir: Path,
    *,
    progress_cb: Callable[[int], None] | None,
    cancel_check: Callable[[], bool] | None,
    tool_url: str,
    tool_sha256: str,
) -> Path | None:
    """Download (once) and verify appimageupdatetool; None on failure."""
    tool = dest_dir / APPIMAGEUPDATETOOL_NAME
    if tool.is_file() and verify_sha256_file(tool, tool_sha256):
        return tool
    if tool.is_file():
        tool.unlink()
    dest_dir.mkdir(parents=True, exist_ok=True)
    if not download_file(
        tool_url, tool, progress_cb=progress_cb, cancel_check=cancel_check
    ):
        _log.warning("appimageupdatetool download failed")
        return None
    if not verify_sha256_file(tool, tool_sha256):
        _log.warning("appimageupdatetool checksum mismatch — discarding")
        tool.unlink(missing_ok=True)
        return None
    tool.chmod(0o755)
    return tool


def _run_delta_update(info_path: Path, tool: Path) -> bool:
    """Run appimageupdatetool; True only if the target file changed."""
    try:
        before = info_path.stat().st_mtime_ns
    except OSError:
        return False
    try:
        completed = subprocess.run(
            [str(tool), str(info_path)],
            check=False,
            capture_output=True,
            text=True,
            timeout=APPIMAGEUPDATETOOL_TIMEOUT,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        _log.warning("appimageupdatetool run failed: %s", exc)
        return False
    if completed.returncode != 0:
        _log.warning(
            "appimageupdatetool exited %d: %s",
            completed.returncode,
            (completed.stderr or completed.stdout or "").strip()[:500],
        )
        return False
    try:
        return info_path.stat().st_mtime_ns != before
    except OSError:
        return False


def _full_download_update(
    release: GuiReleaseInfo,
    info_path: Path,
    *,
    progress_cb: Callable[[int], None] | None,
    cancel_check: Callable[[], bool] | None,
) -> AppImageUpdateResult:
    """Fallback: full download + SHA-256 verify + atomic replace."""
    asset = find_appimage_asset(release, release.version)
    if asset is None:
        return AppImageUpdateResult(
            False, f"No AppImage asset found for v{release.version}."
        )
    checksums = fetch_linux_checksum_manifest(release)
    expected = checksums.get(asset.name)
    if not expected:
        return AppImageUpdateResult(
            False,
            f"Checksum manifest has no entry for {asset.name} — update aborted.",
        )
    dest_dir = _update_dir(release.version)
    dest_dir.mkdir(parents=True, exist_ok=True)
    tmp = dest_dir / f"{asset.name}.part"
    if not download_file(
        asset.browser_download_url,
        tmp,
        progress_cb=progress_cb,
        cancel_check=cancel_check,
    ):
        tmp.unlink(missing_ok=True)
        return AppImageUpdateResult(False, "Download failed or was cancelled.")
    if not verify_sha256_file(tmp, expected):
        tmp.unlink(missing_ok=True)
        return AppImageUpdateResult(
            False, "Checksum verification failed — update aborted."
        )
    tmp.chmod(0o755)
    os.replace(tmp, info_path)
    return AppImageUpdateResult(
        True,
        f"AppImage updated to v{release.version}.",
        relaunch_command=[str(info_path)],
    )


def update_appimage(
    release: GuiReleaseInfo,
    *,
    progress_cb: Callable[[int], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
    environ: Mapping[str, str] | None = None,
    proc_exe: str | None = None,
    tool_url: str = APPIMAGEUPDATETOOL_URL,
    tool_sha256: str = APPIMAGEUPDATETOOL_SHA256,
) -> AppImageUpdateResult:
    """Update the running AppImage in place. Never raises; fail-closed."""
    try:
        info = get_appimage_info(environ, proc_exe=proc_exe)
        if info is None:
            return AppImageUpdateResult(
                False,
                "This build is not running as an AppImage; "
                "download the new AppImage manually.",
            )
        if not appimage_update_capable(environ, proc_exe=proc_exe):
            return AppImageUpdateResult(
                False,
                "The AppImage file or its folder is not writable; "
                "download the new AppImage manually.",
            )

        # Delta path only when the current AppImage carries update info
        # (AppImages built after this change). Pre-existing AppImages go
        # straight to the full-download fallback.
        if read_appimage_update_info(info.path):
            tool = _ensure_updatetool(
                _update_dir(release.version),
                progress_cb=progress_cb,
                cancel_check=cancel_check,
                tool_url=tool_url,
                tool_sha256=tool_sha256,
            )
            if tool is not None and _run_delta_update(info.path, tool):
                return AppImageUpdateResult(
                    True,
                    f"AppImage updated to v{release.version}.",
                    relaunch_command=[str(info.path)],
                )
            _log.info("Delta update unavailable; falling back to full download")

        return _full_download_update(
            release,
            info.path,
            progress_cb=progress_cb,
            cancel_check=cancel_check,
        )
    except Exception as exc:  # never break the caller; leave install untouched
        _log.exception("AppImage update failed unexpectedly")
        return AppImageUpdateResult(False, f"Update failed: {exc}")
