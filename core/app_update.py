"""GitHub release lookup for the Immich-Go GUI application itself."""

from __future__ import annotations

import contextlib
import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO

from core.binary_manager import (
    GITHUB_API_HOSTS,
    GITHUB_DOWNLOAD_HOSTS,
    GITHUB_HTML_HOSTS,
    MAX_CHECKSUM_MANIFEST_BYTES,
    MAX_GITHUB_API_BYTES,
    clean_version,
    github_safe_get,
    is_allowed_github_url,
    read_response_bytes_capped,
    sha256_file,
)


def __getattr__(name: str):
    if name == "requests":
        import requests

        globals()["requests"] = requests
        return requests
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


_log = logging.getLogger(__name__)

_GUI_RELEASE_PREFIXES = ("immich-go-gui-v", "immich-go-gui-", "v")
_SEMVER_PATTERN = re.compile(
    r"(\d+\.\d+\.\d+(?:-[A-Za-z0-9.-]+)?(?:\+[A-Za-z0-9.-]+)?)"
)

# Maximum accepted GUI update download size (512 MiB).
MAX_GUI_UPDATE_BYTES = 512 * 1024 * 1024


def clean_gui_release_version(tag: str) -> str:
    """Extract semver from Release Please tags like ``immich-go-gui-v1.2.0``."""
    tag = tag.strip()
    if not tag:
        return ""
    lowered = tag.lower()
    for prefix in _GUI_RELEASE_PREFIXES:
        if lowered.startswith(prefix):
            tag = tag[len(prefix) :]
            break
    if "/" in tag or "\\" in tag or ".." in tag:
        return ""
    match = _SEMVER_PATTERN.search(tag)
    if match:
        return match.group(1)
    cleaned = clean_version(tag)
    if not cleaned:
        first = tag.split(",")[0].strip().split()
        if first and first[0].lower() == "dev":
            return first[0]
        return ""
    return cleaned


def is_parseable_semver(version: str) -> bool:
    """Return True when *version* is a valid PEP 440 semver after GUI tag cleanup."""
    from packaging.version import InvalidVersion, Version

    cleaned = clean_gui_release_version(version)
    if not cleaned:
        return False
    try:
        Version(cleaned)
    except InvalidVersion:
        return False
    return True


GITHUB_REPO = "shitan198u/immich-go-gui"
LATEST_RELEASE_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"

APPIMAGE_ASSET_GLOB = "Immich-Go-GUI-*-x86_64.AppImage"


def appimage_zsync_update_info() -> str:
    """Update info embedded in built AppImages for ``appimageupdatetool``.

    ``gh-releases-zsync`` (not a pinned ``zsync|<url>``) makes the tool
    resolve ``/releases/latest`` and pick the newest matching asset, so an
    image built as 1.7.0 can delta-update to 1.8.0. The filename is a
    glob (``*`` + pattern, sorted newest-first upstream); the ``.zsync``
    asset name is derived by appending ``.zsync`` to the AppImage name.
    Upstream splits ``owner/repo`` into separate components.
    """
    owner, repo = GITHUB_REPO.split("/", 1)
    return f"gh-releases-zsync|{owner}|{repo}|latest|{APPIMAGE_ASSET_GLOB}.zsync"


@dataclass
class GuiReleaseAsset:
    name: str
    browser_download_url: str


@dataclass
class GuiReleaseInfo:
    tag: str
    version: str
    html_url: str
    assets: list[GuiReleaseAsset] = field(default_factory=list)


_SAFE_TAG_RE = re.compile(r"[A-Za-z0-9._+-]+", re.ASCII)


def is_valid_release_tag(tag: str) -> bool:
    """Return True when *tag* is safe for URLs and ``appimageupdatetool --update-info``."""
    if not isinstance(tag, str) or not tag or ".." in tag:
        return False
    return _SAFE_TAG_RE.fullmatch(tag) is not None


def get_latest_gui_release() -> GuiReleaseInfo | None:
    """Fetch the latest stable GUI release from GitHub (/releases/latest)."""
    try:
        req = globals().get("requests")
        if req is None:
            import requests as req

            globals()["requests"] = req

        with github_safe_get(
            LATEST_RELEASE_URL,
            allowed_hosts=GITHUB_API_HOSTS,
            redirect_hosts=GITHUB_API_HOSTS,
            http_get=req.get,
            timeout=15,
            stream=True,
        ) as res:
            res.raise_for_status()
            raw = read_response_bytes_capped(res, MAX_GITHUB_API_BYTES)
        data = json.loads(raw.decode("utf-8"))
        tag = str(data.get("tag_name", "")).strip()
        html_url = str(data.get("html_url", "")).strip()
        if not tag or not is_valid_release_tag(tag):
            if tag:
                _log.warning("Rejected invalid release tag: %r", tag)
            return None
        version = clean_gui_release_version(tag)
        if not version:
            return None
        if not html_url:
            html_url = f"https://github.com/{GITHUB_REPO}/releases/latest"
        elif not is_allowed_github_url(html_url, allowed_hosts=GITHUB_HTML_HOSTS):
            _log.warning("Rejected untrusted release html_url: %r", html_url)
            return None
        return GuiReleaseInfo(
            tag=tag,
            version=version,
            html_url=html_url,
            assets=_parse_release_assets(data.get("assets")),
        )
    except Exception as exc:
        _log.warning("Failed to fetch latest GUI release: %s", exc)
        return None


def extract_base_semver(version: str) -> str:
    """Extract the base major.minor.patch numeric version without pre/dev suffixes."""
    cleaned = clean_gui_release_version(version)
    match = re.match(r"^(\d+\.\d+\.\d+)", cleaned)
    return match.group(1) if match else cleaned


def is_update_available(installed_version: str, latest_version: str) -> bool:
    """Return True when latest_version is newer than installed_version."""
    from packaging.version import InvalidVersion, Version

    if not is_parseable_semver(installed_version):
        return False
    installed = extract_base_semver(installed_version)
    latest = clean_gui_release_version(latest_version)
    if not installed or not latest:
        return False
    try:
        return Version(latest) > Version(installed)
    except InvalidVersion:
        return False


_SHA256_LINE_RE = re.compile(r"^([0-9a-fA-F]{64})\s+\*?(.+?)\s*$")


def _parse_release_assets(raw: Any) -> list[GuiReleaseAsset]:
    """Parse the GitHub API ``assets`` array; tolerate missing/odd entries."""
    if not isinstance(raw, list):
        return []
    assets: list[GuiReleaseAsset] = []
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name", "")).strip()
        url = str(entry.get("browser_download_url", "")).strip()
        if not name or not url:
            continue
        if not is_allowed_github_url(url, allowed_hosts=GITHUB_DOWNLOAD_HOSTS):
            _log.warning("Skipping release asset %r with disallowed URL: %r", name, url)
            continue
        assets.append(GuiReleaseAsset(name=name, browser_download_url=url))
    return assets


def find_appimage_asset(
    release: GuiReleaseInfo, version: str
) -> GuiReleaseAsset | None:
    """Return the x86_64 AppImage asset for *version*, or None."""
    pattern = re.compile(rf"^Immich-Go-GUI-{re.escape(version)}-x86_64\.AppImage$")
    for asset in release.assets:
        if pattern.match(asset.name):
            return asset
    return None


def find_checksum_manifest_asset(
    release: GuiReleaseInfo, version: str
) -> GuiReleaseAsset | None:
    """Return the Linux SHA256SUMS manifest asset for *version*, or None."""
    name = f"Immich-Go-GUI-{version}-linux-SHA256SUMS.txt"
    for asset in release.assets:
        if asset.name == name:
            return asset
    return None


def parse_sha256_manifest(
    content: str, *, basename_only: bool = True
) -> dict[str, str]:
    """Parse ``sha256sum`` output into ``entry_or_basename -> lowercase_hex``.

    When *basename_only* is True (AppImage default), directory prefixes are
    stripped via ``Path(...).name``. When False, full entry paths are preserved
    (leading ``./`` removed) so distinct path-qualified entries cannot shadow
    exact archive filenames. Duplicate entries with conflicting digests are
    rejected for both modes.

    Mirrors scripts/verify_release_assets.py:parse_sha256_manifest (kept
    separate: scripts must not be imported from core/).
    """
    entries: dict[str, str] = {}
    ambiguous: set[str] = set()
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        match = _SHA256_LINE_RE.match(line)
        if not match:
            continue
        digest = match.group(1).lower()
        raw_name = match.group(2).strip()
        key = Path(raw_name).name if basename_only else raw_name.removeprefix("./")
        if key in ambiguous:
            continue
        if key in entries:
            if entries[key] != digest:
                _log.warning(
                    "Conflicting SHA-256 entries for %r in manifest — rejecting key",
                    key,
                )
                del entries[key]
                ambiguous.add(key)
            continue
        entries[key] = digest
    return entries


def fetch_linux_checksum_manifest(release: GuiReleaseInfo) -> dict[str, str]:
    """Fetch and parse the Linux SHA256SUMS manifest; {} on any failure."""
    asset = find_checksum_manifest_asset(release, release.version)
    if asset is None:
        _log.warning("No linux SHA256SUMS asset for v%s", release.version)
        return {}
    try:
        req = globals().get("requests")
        if req is None:
            import requests as req

            globals()["requests"] = req
        with github_safe_get(
            asset.browser_download_url,
            allowed_hosts=GITHUB_DOWNLOAD_HOSTS,
            redirect_hosts=GITHUB_DOWNLOAD_HOSTS,
            http_get=req.get,
            timeout=15,
            stream=True,
        ) as res:
            res.raise_for_status()
            text = read_response_bytes_capped(res, MAX_CHECKSUM_MANIFEST_BYTES).decode(
                "utf-8", errors="replace"
            )
        return parse_sha256_manifest(text)
    except Exception as exc:
        _log.warning("Failed to fetch linux checksum manifest: %s", exc)
        return {}


def _download_file_with_reason(
    url: str,
    dest: Path | None = None,
    *,
    progress_cb: Callable[[int], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
    timeout: int = 60,
    file_obj: BinaryIO | None = None,
    max_bytes: int = MAX_GUI_UPDATE_BYTES,
    safe_get: Callable[..., Any] | None = None,
) -> tuple[bool, str]:
    """Stream *url* to *dest* (or *file_obj*) returning ``(ok, reason)``.

    ``reason`` is ``""`` on success, ``"cancelled"``, ``"size_limit"``, or the
    stringified error on failure.
    """
    try:
        req = globals().get("requests")
        if req is None:
            import requests as req

            globals()["requests"] = req
        fetcher = safe_get if safe_get is not None else github_safe_get
        with fetcher(
            url,
            allowed_hosts=GITHUB_DOWNLOAD_HOSTS,
            redirect_hosts=GITHUB_DOWNLOAD_HOSTS,
            http_get=req.get,
            timeout=timeout,
            stream=True,
        ) as res:
            res.raise_for_status()
            raw_len = res.headers.get("content-length")
            try:
                total = int(str(raw_len).strip()) if raw_len not in (None, "") else 0
            except (TypeError, ValueError):
                total = 0
            total = max(total, 0)
            if total > max_bytes:
                _log.warning(
                    "Download of %s rejected: content-length %d exceeds limit %d",
                    url,
                    total,
                    max_bytes,
                )
                return False, "size_limit"
            downloaded = 0
            overflowed = False
            with contextlib.ExitStack() as stack:
                if file_obj is not None:
                    sink = file_obj
                else:
                    assert dest is not None
                    sink = stack.enter_context(dest.open("wb"))
                for chunk in res.iter_content(chunk_size=1024 * 1024):
                    if cancel_check and cancel_check():
                        return False, "cancelled"
                    if not chunk:
                        continue
                    downloaded += len(chunk)
                    if downloaded > max_bytes:
                        _log.warning(
                            "Download of %s aborted: received %d bytes (limit %d)",
                            url,
                            downloaded,
                            max_bytes,
                        )
                        overflowed = True
                        break
                    sink.write(chunk)
                    if total > 0 and progress_cb:
                        progress_cb(min(100, int(downloaded * 100 / total)))
            if overflowed:
                if file_obj is None and dest is not None:
                    dest.unlink(missing_ok=True)
                return False, "size_limit"
        return True, ""
    except Exception as exc:
        _log.warning("Download of %s failed: %s", url, exc)
        return False, str(exc)


def download_file(
    url: str,
    dest: Path | None = None,
    *,
    progress_cb: Callable[[int], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
    timeout: int = 60,
    file_obj: BinaryIO | None = None,
    max_bytes: int = MAX_GUI_UPDATE_BYTES,
) -> bool:
    """Stream *url* to *dest* (or *file_obj*) in 1 MiB chunks.

    False on any error/cancel or when the response exceeds *max_bytes*.
    Callers pass a ``*.part`` path and delete it on failure; partial *dest*
    files created here are also removed on size overflow. Progress is
    reported as percent (0-100) when a content-length is available. When
    *file_obj* is given, chunks are written into it and ownership
    (open/close) stays with the caller.
    """
    ok, _reason = _download_file_with_reason(
        url,
        dest,
        progress_cb=progress_cb,
        cancel_check=cancel_check,
        timeout=timeout,
        file_obj=file_obj,
        max_bytes=max_bytes,
    )
    return ok


def verify_sha256_file(path: Path, expected: str) -> bool:
    """Streamed SHA-256 check; empty expected digest is always False."""
    if not expected:
        return False
    try:
        actual = sha256_file(path)
    except OSError:
        return False
    return actual == expected.lower()
