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

All downloads go through a private, exclusively-created directory directly
under ``$TMPDIR`` (see ``_fresh_update_dir``), so no shared, pre-creatable
parent directory exists for another local user to own.
"""

import hashlib
import logging
import os
import stat
import subprocess
import tempfile
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from core.app_update import (
    GITHUB_REPO,
    GuiReleaseAsset,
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
_DELTA_POLL_INTERVAL = 0.1


@dataclass
class AppImageUpdateResult:
    ok: bool
    message: str
    relaunch_command: list[str] | None = None  # GUI quits, then relaunches


def _fresh_update_dir(version: str) -> Path:
    """Create a private, exclusively-owned update directory for *version*.

    ``tempfile.mkdtemp`` uses ``O_CREAT|O_EXCL`` with mode 0700 directly
    under the sticky temp root, so no shared, pre-creatable parent
    directory exists for another local user to own or rename entries in.
    The directory is fresh on every call; callers clean it up.
    """
    return Path(tempfile.mkdtemp(prefix=f"immich-go-gui-update-{version}-"))


def _remove_tree(path: Path) -> None:
    """Best-effort removal of a fresh update dir (files + dir).

    Never follow a symlinked root: unlink it instead of iterating into
    whatever it points at.
    """
    try:
        try:
            st = os.lstat(path)
        except OSError:
            return
        if not stat.S_ISDIR(st.st_mode):
            path.unlink(missing_ok=True)
            return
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
        tool.unlink(missing_ok=True)
        return None
    if not verify_sha256_file(tool, tool_sha256):
        _log.warning("appimageupdatetool checksum mismatch — discarding")
        tool.unlink(missing_ok=True)
        return None
    tool.chmod(0o755)
    return tool


def _delta_update_info(release: GuiReleaseInfo, asset: GuiReleaseAsset) -> str:
    """Update info pinning *release* and its exact ``.zsync`` asset.

    The delta targets the release the user chose instead of whatever the
    embedded info resolves to. Callers must resolve the asset first and
    skip the delta path entirely when it is absent (fail-closed).
    """
    owner, repo = GITHUB_REPO.split("/", 1)
    return f"gh-releases-zsync|{owner}|{repo}|{release.tag}|{asset.name}.zsync"


def _snapshot_dir(parent: Path) -> dict[str, tuple[int, int, int]]:
    """Map entry name to (st_ino, st_size, st_mtime_ns) via ``os.lstat``.

    Entries that vanish mid-scan are skipped. Used to detect exactly what
    a delta run created or replaced, independent of file mtimes.
    """
    snapshot: dict[str, tuple[int, int, int]] = {}
    try:
        with os.scandir(parent) as entries:
            for entry in entries:
                try:
                    st = os.lstat(entry.path)
                except OSError:
                    continue
                snapshot[entry.name] = (st.st_ino, st.st_size, st.st_mtime_ns)
    except OSError:
        _log.debug("directory snapshot failed for %s", parent, exc_info=True)
    return snapshot


def _remove_created(parent: Path, names: set[str]) -> None:
    """Unlink only files/symlinks in *names*; leave directories untouched."""
    for name in names:
        try:
            st = os.lstat(parent / name)
        except OSError:
            continue
        if stat.S_ISDIR(st.st_mode):
            continue
        try:
            (parent / name).unlink()
        except OSError:
            _log.debug("created-entry cleanup failed for %s", name, exc_info=True)


def _run_delta_update(
    info_path: Path,
    tool: Path,
    *,
    cancel_check: Callable[[], bool] | None,
    update_info: str | None,
    expected_name: str | None,
) -> tuple[Path | None, set[str]]:
    """Run appimageupdatetool; return (staged new file, created names).

    Without ``--overwrite`` the tool leaves the input untouched and
    writes the new AppImage beside it (named after the filename in the
    ``.zsync`` header). The caller verifies that staged file before
    replacing the input. The returned set names every entry the run
    created or changed in the AppImage's directory, so cleanup can be
    scoped to exactly those entries. Cleanup of any created entries
    happens inside before returning ``(None, set())`` on failure, so
    callers never delete anything except a successfully returned
    staged path.
    """
    if expected_name is None:
        return None, set()
    if cancel_check and cancel_check():
        return None, set()
    args = [str(tool)]
    if update_info:
        args += ["--update-info", update_info]
    args.append(str(info_path))
    before = _snapshot_dir(info_path.parent)
    try:
        proc = subprocess.Popen(
            args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
        )
    except OSError as exc:
        _log.warning("appimageupdatetool run failed: %s", exc)
        return None, set()
    deadline = time.monotonic() + APPIMAGEUPDATETOOL_TIMEOUT
    while True:
        rc = proc.poll()
        if rc is not None:
            break
        if cancel_check and cancel_check():
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            _log.warning("appimageupdatetool cancelled by user")
            _remove_created(
                info_path.parent, set(_snapshot_dir(info_path.parent)) - set(before)
            )
            return None, set()
        if time.monotonic() >= deadline:
            proc.kill()
            proc.wait()
            _log.warning("appimageupdatetool timed out")
            _remove_created(
                info_path.parent, set(_snapshot_dir(info_path.parent)) - set(before)
            )
            return None, set()
        time.sleep(_DELTA_POLL_INTERVAL)
    if rc != 0:
        stdout, stderr = proc.communicate()
        _log.warning(
            "appimageupdatetool exited %d: %s",
            rc,
            ((stderr or "") or (stdout or "")).strip()[:500],
        )
        _remove_created(
            info_path.parent, set(_snapshot_dir(info_path.parent)) - set(before)
        )
        return None, set()
    if cancel_check and cancel_check():
        _remove_created(
            info_path.parent, set(_snapshot_dir(info_path.parent)) - set(before)
        )
        return None, set()
    after = _snapshot_dir(info_path.parent)
    created = {
        name
        for name, signature in after.items()
        if name not in before or before[name] != signature
    }
    candidate = None
    if expected_name in created:
        try:
            if stat.S_ISREG(os.lstat(info_path.parent / expected_name).st_mode):
                candidate = info_path.parent / expected_name
        except OSError:
            candidate = None
    if candidate is None:
        _log.warning("appimageupdatetool produced no staged output")
        _remove_created(info_path.parent, created)
        return None, set()
    return candidate, created


def _commit_delta(
    release: GuiReleaseInfo,
    info_path: Path,
    staged: Path,
    *,
    cancel_check: Callable[[], bool] | None,
    created_names: set[str],
) -> AppImageUpdateResult:
    """Verify a delta-staged file, then atomically replace the input.

    Only a staged file the delta run itself created (``staged.name`` in
    *created_names*) may be unlinked on rejection; a pre-existing file
    with a colliding name is never touched.
    """

    def _discard() -> None:
        if staged.name in created_names:
            staged.unlink(missing_ok=True)

    asset = find_appimage_asset(release, release.version)
    if asset is None or staged.name != asset.name:
        _log.warning(
            "Delta staged file %s does not match expected %s",
            staged.name,
            asset.name if asset else None,
        )
        _discard()
        return AppImageUpdateResult(
            False, "Delta update produced an unexpected file — update aborted."
        )
    checksums = fetch_linux_checksum_manifest(release)
    expected = checksums.get(asset.name)
    if not expected:
        _discard()
        return AppImageUpdateResult(
            False,
            f"Checksum manifest has no entry for {asset.name} — update aborted.",
        )
    if not verify_sha256_file(staged, expected):
        _discard()
        return AppImageUpdateResult(
            False, "Delta checksum verification failed — update aborted."
        )
    if cancel_check and cancel_check():
        _discard()
        return AppImageUpdateResult(False, "Update cancelled.")
    staged.chmod(0o755)
    try:
        os.replace(staged, info_path)
    except OSError as exc:
        _log.warning("Delta replacement failed: %s", exc)
        _discard()
        return AppImageUpdateResult(False, f"Update failed: {exc}")
    return AppImageUpdateResult(
        True,
        f"AppImage updated to v{release.version}.",
        relaunch_command=[str(info_path)],
    )


def _verify_fd(fd: int, expected: str) -> bool:
    """Streamed SHA-256 check of an open fd; empty expected is False."""
    if not expected:
        return False
    try:
        os.lseek(fd, 0, os.SEEK_SET)
        digest = hashlib.sha256()
        while True:
            chunk = os.read(fd, 1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    except OSError:
        return False
    return digest.hexdigest().lower() == expected.lower()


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
    if cancel_check and cancel_check():
        return AppImageUpdateResult(False, "Update cancelled.")
    checksums = fetch_linux_checksum_manifest(release)
    expected = checksums.get(asset.name)
    if not expected:
        return AppImageUpdateResult(
            False,
            f"Checksum manifest has no entry for {asset.name} — update aborted.",
        )
    # Stage beside the target so os.replace stays on one filesystem
    # (a $TMPDIR on another mount would raise EXDEV). Exclusive creation
    # via O_EXCL blocks a pre-planted symlink at the staging path, and
    # the fd stays open through download and verification so no path
    # lookup can be redirected by a swap at the staging name.
    tmp = info_path.parent / f".{info_path.name}.update-{os.getpid()}.part"
    try:
        fd = os.open(tmp, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o755)
    except FileExistsError:
        return AppImageUpdateResult(
            False, "Update staging file already exists — update aborted."
        )
    except OSError as exc:
        _log.warning("Update staging failed: %s", exc)
        return AppImageUpdateResult(False, "Update failed: could not stage download.")
    result: AppImageUpdateResult | None = None
    ready_to_replace = False
    try:
        with os.fdopen(fd, "wb") as wf:
            fd = -1  # ownership moved to the file object
            if not download_file(
                asset.browser_download_url,
                file_obj=wf,
                progress_cb=progress_cb,
                cancel_check=cancel_check,
            ):
                result = AppImageUpdateResult(
                    False, "Download failed or was cancelled."
                )
            else:
                wf.flush()
                dup = os.dup(wf.fileno())
                try:
                    verified = _verify_fd(dup, expected)
                finally:
                    os.close(dup)
                if not verified:
                    result = AppImageUpdateResult(
                        False, "Checksum verification failed — update aborted."
                    )
                elif cancel_check and cancel_check():
                    result = AppImageUpdateResult(False, "Update cancelled.")
                else:
                    if hasattr(os, "fchmod"):
                        os.fchmod(wf.fileno(), 0o755)
                    ready_to_replace = True
        if ready_to_replace:
            # The staging fd is closed now (with-block exited), so the
            # rename is legal on Windows too.
            os.replace(tmp, info_path)
            result = AppImageUpdateResult(
                True,
                f"AppImage updated to v{release.version}.",
                relaunch_command=[str(info_path)],
            )
    except OSError as exc:
        _log.warning("Update replacement failed: %s", exc)
        result = AppImageUpdateResult(False, f"Update failed: {exc}")
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        tmp.unlink(missing_ok=True)
    if result is None:
        return AppImageUpdateResult(False, "Update failed: could not stage download.")
    return result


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
            # Resolve the asset before any delta work: a missing asset is
            # fail-closed in _full_download_update, never an open-ended
            # candidate scan.
            asset = find_appimage_asset(release, release.version)
            if asset is not None:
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
                        staged, created_names = _run_delta_update(
                            info.path,
                            tool,
                            cancel_check=cancel_check,
                            update_info=_delta_update_info(release, asset),
                            expected_name=asset.name,
                        )
                        if staged is not None:
                            result = _commit_delta(
                                release,
                                info.path,
                                staged,
                                cancel_check=cancel_check,
                                created_names=created_names,
                            )
                            if result.ok:
                                return result
                            if cancel_check and cancel_check():
                                return result
                            _log.info(
                                "Delta staged file rejected; "
                                "falling back to full download"
                            )
                finally:
                    _remove_tree(update_dir)
            else:
                _log.info("No AppImage asset; skipping delta update")
            if cancel_check and cancel_check():
                return AppImageUpdateResult(False, "Update cancelled.")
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
