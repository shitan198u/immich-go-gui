"""In-place AppImage self-update executor (Qt-free).

Two paths, fail-closed, running AppImage untouched on any failure:

1. Delta: ``appimageupdatetool`` (AppImageUpdate) reads the embedded
   ``gh-releases-zsync|...`` update info, resolves the latest release via
   the GitHub API, downloads only the changed blocks from the published
   ``.zsync`` file, and writes a staged new AppImage beside the input
   (default, no ``--overwrite``). The staged file is SHA-256 verified
   against the requested release's checksum manifest before an atomic
   ``os.replace`` commits it.
2. Fallback: full download of the new AppImage asset, SHA-256 verified
   against the published ``*-linux-SHA256SUMS.txt`` manifest, staged in
   the AppImage's own directory (same filesystem), then an atomic
   ``os.replace``. Pre-this-feature AppImages have no embedded update
   info and always take this path.

The upstream tool publishes per-asset SHA-256 digests via the GitHub API
(verified 2026-12-20 for ``appimageupdatetool-x86_64.AppImage`` at tag
``2.0.0-alpha-1-20251018``); the pinned digest below is verified before
the tool runs, so a tampered tool download fails closed too.

All downloads go through a private, exclusively-created directory under
``$TMPDIR`` (see ``_fresh_update_dir``) so a pre-created shared
directory cannot redirect a ``.part`` write at another user's file.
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
    GITHUB_REPO,
    GuiReleaseInfo,
    appimage_zsync_update_info,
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


def _fresh_update_dir(version: str) -> Path:
    """Create a private, exclusively-owned update directory for *version*.

    ``tempfile.mkdtemp`` uses ``O_CREAT|O_EXCL`` with mode 0700, so a
    pre-created ``$TMPDIR/immich-go-gui-update/<version>`` owned by another
    local user is never reused (that would let its owner plant a ``.part``
    symlink that ``download_file`` truncates before checksum verification).
    The directory is fresh on every call; callers clean it up.
    """
    base = Path(tempfile.gettempdir()) / UPDATE_CACHE_DIR
    try:
        base.mkdir(parents=True, exist_ok=True)
        # A pre-existing base owned by someone else is harmless: mkdtemp
        # still creates an exclusive 0700 leaf inside it.
        return Path(tempfile.mkdtemp(prefix=f"{version}-", dir=base, suffix=".update"))
    except OSError:
        return Path(tempfile.mkdtemp(prefix=f"immich-go-gui-update-{version}-"))


def _remove_tree(path: Path) -> None:
    """Best-effort removal of a fresh update dir (files + dir)."""
    try:
        for child in path.iterdir():
            if child.is_symlink() or not child.is_dir():
                child.unlink(missing_ok=True)
            else:
                _remove_tree(child)
        path.rmdir()
    except OSError:
        _log.debug("update dir cleanup failed for %s", path, exc_info=True)


def _ensure_updatetool(
    dest_dir: Path,
    *,
    progress_cb: Callable[[int], None] | None,
    cancel_check: Callable[[], bool] | None,
    tool_url: str,
    tool_sha256: str,
) -> Path | None:
    """Download and verify appimageupdatetool; None on failure.

    ``dest_dir`` must be a fresh private directory from
    ``_fresh_update_dir`` — the tool is re-downloaded every update, never
    trusted from a shared cache.
    """
    tool = dest_dir / APPIMAGEUPDATETOOL_NAME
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


def _delta_update_info(release: GuiReleaseInfo) -> str:
    """Update info targeting *release* for ``--update-info``.

    Pins the selected tag (and exact ``.zsync`` asset) when the release
    lists the AppImage asset, so the delta targets the release the user
    chose instead of whatever the embedded info resolves to. Falls back
    to the latest-release discovery info.
    """
    asset = find_appimage_asset(release, release.version)
    if asset is not None:
        owner, repo = GITHUB_REPO.split("/", 1)
        return f"gh-releases-zsync|{owner}|{repo}|{release.tag}|{asset.name}.zsync"
    return appimage_zsync_update_info()


def _run_delta_update(
    info_path: Path,
    tool: Path,
    *,
    cancel_check: Callable[[], bool] | None,
    update_info: str | None,
    expected_name: str | None,
) -> Path | None:
    """Run appimageupdatetool; return the staged new file, else None.

    Without ``--overwrite`` the tool leaves the input untouched and
    writes the new AppImage beside it (named after the filename in the
    ``.zsync`` header). The caller verifies that staged file before
    replacing the input.
    """
    if cancel_check and cancel_check():
        return None
    args = [str(tool)]
    if update_info:
        args += ["--update-info", update_info]
    args.append(str(info_path))
    try:
        completed = subprocess.run(
            args,
            check=False,
            capture_output=True,
            text=True,
            timeout=APPIMAGEUPDATETOOL_TIMEOUT,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        _log.warning("appimageupdatetool run failed: %s", exc)
        return None
    if completed.returncode != 0:
        _log.warning(
            "appimageupdatetool exited %d: %s",
            completed.returncode,
            (completed.stderr or completed.stdout or "").strip()[:500],
        )
        return None
    if cancel_check and cancel_check():
        return None
    try:
        before = info_path.stat().st_mtime_ns
        candidates = [
            p
            for p in info_path.parent.iterdir()
            if p.is_file()
            and p.name != info_path.name
            and not p.name.endswith((".part", ".zs-old", ".zsync"))
            and p.stat().st_mtime_ns > before
            and (expected_name is None or p.name == expected_name)
        ]
    except OSError:
        return None
    if not candidates:
        _log.warning("appimageupdatetool produced no staged output")
        return None
    candidates.sort(key=lambda p: p.stat().st_mtime_ns, reverse=True)
    return candidates[0]


def _commit_delta(
    release: GuiReleaseInfo,
    info_path: Path,
    staged: Path,
    *,
    cancel_check: Callable[[], bool] | None,
) -> AppImageUpdateResult:
    """Verify a delta-staged file, then atomically replace the input."""
    asset = find_appimage_asset(release, release.version)
    if asset is None or staged.name != asset.name:
        _log.warning(
            "Delta staged file %s does not match expected %s",
            staged.name,
            asset.name if asset else None,
        )
        staged.unlink(missing_ok=True)
        return AppImageUpdateResult(
            False, "Delta update produced an unexpected file — update aborted."
        )
    checksums = fetch_linux_checksum_manifest(release)
    expected = checksums.get(asset.name)
    if not expected:
        staged.unlink(missing_ok=True)
        return AppImageUpdateResult(
            False,
            f"Checksum manifest has no entry for {asset.name} — update aborted.",
        )
    if not verify_sha256_file(staged, expected):
        staged.unlink(missing_ok=True)
        return AppImageUpdateResult(
            False, "Delta checksum verification failed — update aborted."
        )
    if cancel_check and cancel_check():
        staged.unlink(missing_ok=True)
        return AppImageUpdateResult(False, "Update cancelled.")
    staged.chmod(0o755)
    try:
        os.replace(staged, info_path)
    except OSError as exc:
        _log.warning("Delta replacement failed: %s", exc)
        staged.unlink(missing_ok=True)
        return AppImageUpdateResult(False, f"Update failed: {exc}")
    return AppImageUpdateResult(
        True,
        f"AppImage updated to v{release.version}.",
        relaunch_command=[str(info_path)],
    )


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
    if cancel_check and cancel_check():
        return AppImageUpdateResult(False, "Update cancelled.")
    # Stage beside the target so os.replace stays on one filesystem
    # (a $TMPDIR on another mount would raise EXDEV). Exclusive creation
    # via O_EXCL blocks a pre-planted symlink at the staging path; the
    # placeholder is then truncated by download_file's open("wb").
    tmp = info_path.parent / f".{info_path.name}.update-{os.getpid()}.part"
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o755)
        os.close(fd)
    except FileExistsError:
        return AppImageUpdateResult(
            False, "Update staging file already exists — update aborted."
        )
    except OSError as exc:
        _log.warning("Update staging failed: %s", exc)
        return AppImageUpdateResult(False, "Update failed: could not stage download.")
    try:
        if not download_file(
            asset.browser_download_url,
            tmp,
            progress_cb=progress_cb,
            cancel_check=cancel_check,
        ):
            return AppImageUpdateResult(False, "Download failed or was cancelled.")
        if not verify_sha256_file(tmp, expected):
            return AppImageUpdateResult(
                False, "Checksum verification failed — update aborted."
            )
        if cancel_check and cancel_check():
            return AppImageUpdateResult(False, "Update cancelled.")
        tmp.chmod(0o755)
        os.replace(tmp, info_path)
    except OSError as exc:
        _log.warning("Update replacement failed: %s", exc)
        return AppImageUpdateResult(False, f"Update failed: {exc}")
    finally:
        tmp.unlink(missing_ok=True)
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
            update_dir = _fresh_update_dir(release.version)
            try:
                tool = _ensure_updatetool(
                    update_dir,
                    progress_cb=progress_cb,
                    cancel_check=cancel_check,
                    tool_url=tool_url,
                    tool_sha256=tool_sha256,
                )
                if tool is not None:
                    asset = find_appimage_asset(release, release.version)
                    staged = _run_delta_update(
                        info.path,
                        tool,
                        cancel_check=cancel_check,
                        update_info=_delta_update_info(release),
                        expected_name=asset.name if asset is not None else None,
                    )
                    if staged is not None:
                        result = _commit_delta(
                            release,
                            info.path,
                            staged,
                            cancel_check=cancel_check,
                        )
                        if result.ok:
                            return result
                        if cancel_check and cancel_check():
                            return result
                        _log.info(
                            "Delta staged file rejected; falling back to full download"
                        )
            finally:
                _remove_tree(update_dir)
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
