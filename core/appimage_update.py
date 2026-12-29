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
import secrets
import shutil
import signal
import stat
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from core.app_update import (
    GITHUB_REPO,
    GuiReleaseAsset,
    GuiReleaseInfo,
    download_file,
    fetch_linux_checksum_manifest,
    find_appimage_asset,
    is_valid_release_tag,
    verify_sha256_file,
)
from core.appimage_detect import (
    appimage_update_capable,
    get_appimage_info,
    read_appimage_update_info,
    restore_appimage_ld_library_path,
)
from core.binary_manager import _terminate_process, scrub_sensitive_env

_log = logging.getLogger(__name__)


def _stop_delta_process(proc: subprocess.Popen[Any], *, force: bool = False) -> None:
    """Stop the delta update tool and any child processes it spawned."""
    pid = getattr(proc, "pid", None)
    if os.name == "posix" and isinstance(pid, int) and pid > 0:
        sig = signal.SIGKILL if force else signal.SIGTERM
        try:
            os.killpg(pid, sig)
        except ProcessLookupError:
            proc.wait()
            return
        except OSError:
            pass
        if force:
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            return
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(pid, signal.SIGKILL)
            except OSError:
                proc.kill()
            proc.wait()
        return
    if force:
        proc.kill()
        proc.wait()
    else:
        _terminate_process(proc)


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
    cancelled: bool = False


def _fresh_update_dir(version: str) -> Path:
    """Create a private, exclusively-owned update directory for *version*.

    ``tempfile.mkdtemp`` uses ``O_CREAT|O_EXCL`` with mode 0700 directly
    under the sticky temp root, so no shared, pre-creatable parent
    directory exists for another local user to own or rename entries in.
    The directory is fresh on every call; callers clean it up.
    """
    return Path(tempfile.mkdtemp(prefix=f"immich-go-gui-update-{version}-"))


def _remove_tree(path: Path) -> None:
    """Best-effort recursive removal of a fresh update directory.

    Uses ``lstat`` for every entry so symlinks (including a symlinked root
    or child) are unlinked, never followed. Errors are logged and ignored.
    """
    try:
        st = os.lstat(path)
        if not stat.S_ISDIR(st.st_mode):
            path.unlink(missing_ok=True)
            return
        for child in path.iterdir():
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
    if not is_valid_release_tag(release.tag):
        raise ValueError(f"Invalid release tag for delta update: {release.tag!r}")
    owner, repo = GITHUB_REPO.split("/", 1)
    return f"gh-releases-zsync|{owner}|{repo}|{release.tag}|{asset.name}.zsync"


def _run_delta_update(
    info_path: Path,
    tool: Path,
    *,
    cancel_check: Callable[[], bool] | None,
    update_info: str | None,
    expected_name: str | None,
) -> tuple[Path | None, Path | None]:
    """Run appimageupdatetool on a seed copy; return (staged, staging_dir).

    The tool runs against a copy of the input inside an exclusively-owned
    staging directory beside it (same filesystem, so the commit
    ``os.replace`` is atomic). Every file the run creates lives in that
    directory, so cleanup never infers ownership from directory
    differences in the AppImage's folder. On any failure or exception the
    staging directory is removed before returning; on success the caller
    owns both the staged file and the staging directory.
    """
    if expected_name is None:
        return None, None
    if cancel_check and cancel_check():
        return None, None
    args = [str(tool)]
    if update_info:
        args += ["--update-info", update_info]
    staging: Path | None = None
    proc = None
    readers: list[threading.Thread] = []
    success = False
    try:
        try:
            staging = Path(
                tempfile.mkdtemp(prefix=".immich-go-gui-update-", dir=info_path.parent)
            )
            seed = staging / info_path.name
            shutil.copyfile(info_path, seed)
            args.append(str(seed))
            # Binary mode: TextIOWrapper has no read1(), and the reader
            # threads below must drain both pipes without blocking.
            proc = subprocess.Popen(
                args,
                cwd=staging,
                env=restore_appimage_ld_library_path(scrub_sensitive_env()),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=(os.name == "posix"),
            )
        except OSError as exc:
            _log.warning("appimageupdatetool staging/run failed: %s", exc)
            return None, None
        # Drain both pipes concurrently: the pinned tool flushes progress
        # every 100 ms, so a blocked pipe would stall it while the poll
        # loop waits. stderr is retained (bounded) for the error log.
        stderr_tail: list[bytes] = []

        def _drain(stream, capture: list[bytes] | None) -> None:
            try:
                while True:
                    chunk = stream.read1(4096)
                    if not chunk:
                        break
                    if capture is not None:
                        capture.append(chunk)
                        if len(capture) > 4:
                            del capture[0]
            except (OSError, ValueError):
                pass

        readers = [
            threading.Thread(target=_drain, args=(proc.stdout, None), daemon=True),
            threading.Thread(
                target=_drain, args=(proc.stderr, stderr_tail), daemon=True
            ),
        ]
        for reader in readers:
            reader.start()
        deadline = time.monotonic() + APPIMAGEUPDATETOOL_TIMEOUT
        while True:
            rc = proc.poll()
            if rc is not None:
                break
            if cancel_check and cancel_check():
                _stop_delta_process(proc, force=False)
                _log.warning("appimageupdatetool cancelled by user")
                return None, None
            if time.monotonic() >= deadline:
                _stop_delta_process(proc, force=True)
                _log.warning("appimageupdatetool timed out")
                return None, None
            time.sleep(_DELTA_POLL_INTERVAL)
        for reader in readers:
            reader.join(timeout=1)
        if rc != 0:
            _log.warning(
                "appimageupdatetool exited %d: %s",
                rc,
                b"".join(stderr_tail).decode("utf-8", "replace").strip()[:500],
            )
            return None, None
        if cancel_check and cancel_check():
            return None, None
        candidate = staging / expected_name
        try:
            if not stat.S_ISREG(os.lstat(candidate).st_mode):
                raise OSError("staged output is not a regular file")
        except OSError:
            _log.warning("appimageupdatetool produced no staged output")
            return None, None
        success = True
        return candidate, staging
    finally:
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
                proc.wait()
            except OSError:
                pass
        for reader in readers:
            reader.join(timeout=1)
        if proc is not None:
            for stream in (proc.stdout, proc.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except (OSError, ValueError):
                        pass
        if not success and staging is not None:
            _remove_tree(staging)


def _commit_delta(
    release: GuiReleaseInfo,
    info_path: Path,
    staged: Path,
    *,
    cancel_check: Callable[[], bool] | None,
) -> AppImageUpdateResult:
    """Verify a delta-staged file, then atomically replace the input.

    *staged* lives inside an exclusively-owned staging directory, so it
    is safe to unlink on rejection; the caller removes the staging
    directory afterwards in all cases.
    """
    asset = find_appimage_asset(release, release.version)
    if asset is None or staged.name != asset.name:
        _log.warning(
            "Delta staged file %s does not match expected %s",
            staged.name,
            asset.name if asset else None,
        )
        return AppImageUpdateResult(
            False, "Delta update produced an unexpected file — update aborted."
        )
    checksums = fetch_linux_checksum_manifest(release)
    expected = checksums.get(asset.name)
    if not expected:
        return AppImageUpdateResult(
            False,
            f"Checksum manifest has no entry for {asset.name} — update aborted.",
        )
    if not verify_sha256_file(staged, expected):
        return AppImageUpdateResult(
            False, "Delta checksum verification failed — update aborted."
        )
    if cancel_check and cancel_check():
        return AppImageUpdateResult(False, "Update cancelled.", cancelled=True)
    staged.chmod(0o755)
    try:
        os.replace(staged, info_path)
    except OSError as exc:
        _log.warning("Delta replacement failed: %s", exc)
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
        return AppImageUpdateResult(False, "Update cancelled.", cancelled=True)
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
    # lookup can be redirected by a swap at the staging name. A random
    # suffix keeps concurrent updates in separate processes from
    # colliding on one staging file; the fixed prefix keeps the basename
    # well under 255-byte filesystem component limits.
    fd = -1
    tmp = info_path.parent / ".immich-go-gui-update.part"
    for _ in range(10):
        tmp = info_path.parent / f".immich-go-gui-update-{secrets.token_hex(8)}.part"
        try:
            fd = os.open(tmp, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600)
            break
        except FileExistsError:
            continue
        except OSError as exc:
            _log.warning("Update staging failed: %s", exc)
            return AppImageUpdateResult(
                False, "Update failed: could not stage download."
            )
    if fd < 0:
        return AppImageUpdateResult(
            False, "Update staging file already exists — update aborted."
        )
    result: AppImageUpdateResult | None = None
    ready_to_replace = False
    replaced = False
    try:
        with os.fdopen(fd, "wb") as wf:
            fd = -1  # ownership moved to the file object
            if not download_file(
                asset.browser_download_url,
                file_obj=wf,
                progress_cb=progress_cb,
                cancel_check=cancel_check,
            ):
                if cancel_check and cancel_check():
                    result = AppImageUpdateResult(
                        False, "Update cancelled.", cancelled=True
                    )
                else:
                    result = AppImageUpdateResult(False, "Download failed.")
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
                    result = AppImageUpdateResult(
                        False, "Update cancelled.", cancelled=True
                    )
                else:
                    if hasattr(os, "fchmod"):
                        os.fchmod(wf.fileno(), 0o755)
                    ready_to_replace = True
        if ready_to_replace:
            # The staging fd is closed now (with-block exited), so the
            # rename is legal on Windows too.
            os.replace(tmp, info_path)
            replaced = True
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
        if not replaced:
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
        if not appimage_update_capable(info=info):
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
                update_dir: Path | None = None
                try:
                    try:
                        update_dir = _fresh_update_dir(release.version)
                    except OSError as exc:
                        _log.warning(
                            "Delta update temp dir unavailable; "
                            "falling back to full download: %s",
                            exc,
                        )
                    else:
                        tool = _ensure_updatetool(
                            update_dir,
                            progress_cb=progress_cb,
                            cancel_check=cancel_check,
                            tool_url=tool_url,
                            tool_sha256=tool_sha256,
                        )
                        if tool is not None:
                            staged, staging = _run_delta_update(
                                info.path,
                                tool,
                                cancel_check=cancel_check,
                                update_info=_delta_update_info(release, asset),
                                expected_name=asset.name,
                            )
                            try:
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
                                        "Delta staged file rejected; "
                                        "falling back to full download"
                                    )
                            finally:
                                if staging is not None:
                                    _remove_tree(staging)
                finally:
                    if update_dir is not None:
                        _remove_tree(update_dir)
            else:
                _log.info("No AppImage asset; skipping delta update")
            if cancel_check and cancel_check():
                return AppImageUpdateResult(False, "Update cancelled.", cancelled=True)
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
