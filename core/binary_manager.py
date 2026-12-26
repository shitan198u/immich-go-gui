"""Binary management, version detection, tested version policies, and extraction logic.

This module manages immich-go CLI binaries, version compatibility checks, GitHub update
evaluations, and archive extractions without any PySide6 or Qt dependencies.
"""

import hashlib
import json
import os
import platform
import re
import stat
import subprocess
import sys
import tempfile
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

from .config_manager import DEFAULT_FLATPAK_APP_ID, flatpak_app_id, is_flatpak
from .models import (
    BinaryStatus,
    UpdateDecision,
    UpdateSeverity,
    VersionSupport,
)


def default_binary_base_dir() -> Path:
    """Return managed binary directory (Flatpak XDG data dir or ~/.immich-go-gui/bin)."""
    if is_flatpak():
        xdg_data = os.environ.get("XDG_DATA_HOME", "").strip()
        if xdg_data:
            return Path(xdg_data) / "immich-go-gui" / "bin"
        app_id = flatpak_app_id() or DEFAULT_FLATPAK_APP_ID
        return Path.home() / ".var" / "app" / app_id / "data" / "immich-go-gui" / "bin"
    return Path.home() / ".immich-go-gui" / "bin"


def default_metadata_path() -> Path:
    """Return path to the managed binary metadata JSON file."""
    return default_binary_base_dir() / "metadata.json"


BINARY_BASE_DIR = str(default_binary_base_dir())
METADATA_PATH = str(default_metadata_path())

# The GUI is built and tested against immich-go v0.32.0.
RECOMMENDED_IMMICH_GO_VERSION = "0.32.0"
TESTED_IMMICH_GO_VERSION = RECOMMENDED_IMMICH_GO_VERSION

TESTED_IMMICH_GO_VERSIONS = frozenset(
    {
        "0.32.0",
    }
)

MIN_SUPPORTED_IMMICH_GO_VERSION = "0.32.0"
MAX_KNOWN_COMPATIBLE_IMMICH_GO_VERSION = "0.32.0"

_SENSITIVE_CHILD_ENV_KEYS = (
    "GITHUB_TOKEN",
    "GH_TOKEN",
    "IMMICH_E2E_API_KEY",
    "IMMICH_GO_GUI_API_KEY",
    "IMMICH_GO_GUI_ADMIN_API_KEY",
)


def is_sensitive_child_env_key(key: str) -> bool:
    """Return True when *key* must be stripped from child-process environments."""
    return key in _SENSITIVE_CHILD_ENV_KEYS


def strip_sensitive_env_keys(env: dict[str, str]) -> None:
    """Remove sensitive host tokens and GUI secrets from *env* in place."""
    for key in _SENSITIVE_CHILD_ENV_KEYS:
        env.pop(key, None)


def scrub_sensitive_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """Return a child-process env copy with CI/host tokens and API keys removed."""
    env = os.environ.copy()
    if extra:
        env.update(extra)
    strip_sensitive_env_keys(env)
    return env


VERSION_NOTES = {
    "0.32.0": (
        "GUI-tested version. Upstream removed the ReplaceAsset API. "
        "The asset.replace API-key permission is no longer required. "
        "No known immich-go CLI flag breakage for this GUI."
    ),
}

BREAKING_INDICATORS = [
    r"\bbreaking\s+change",
    r"\bbreaking\b",
    r"\bBREAKING\b",
    r"\bremoved\b.*\bflag\b",
    r"\brenamed\b.*\bflag\b",
    r"\bincompatible\b",
    r"\bdeprecat(ed|ion)\b",
]

_BREAKING_RE = re.compile(
    "|".join(BREAKING_INDICATORS),
    re.IGNORECASE,
)

# Maximum accepted release-archive size (512 MiB) — rejects oversized downloads.
MAX_BINARY_ARCHIVE_BYTES = 512 * 1024 * 1024
MAX_BINARY_EXTRACTED_BYTES = 512 * 1024 * 1024

# GitHub HTTPS host allowlists and bounded read/redirect limits.
GITHUB_API_HOSTS = frozenset({"api.github.com"})
GITHUB_HTML_HOSTS = frozenset({"github.com"})
GITHUB_DOWNLOAD_HOSTS = frozenset(
    {
        "github.com",
        "objects.githubusercontent.com",
        "release-assets.githubusercontent.com",
    }
)
MAX_GITHUB_API_BYTES = 5 * 1024 * 1024
MAX_CHECKSUM_MANIFEST_BYTES = 1 * 1024 * 1024
MAX_REDIRECT_HOPS = 5
_REDIRECT_STATUS_CODES = frozenset({301, 302, 303, 307, 308})


def is_allowed_github_url(
    url: str,
    *,
    allowed_hosts: frozenset[str] = GITHUB_DOWNLOAD_HOSTS,
) -> bool:
    """Return True iff *url* uses ``https://`` and an exact host in *allowed_hosts*."""
    if not isinstance(url, str):
        return False
    text = url.strip()
    if not text or any(ord(c) < 0x20 or ord(c) == 0x7F for c in text):
        return False
    try:
        parsed = urlsplit(text)
    except ValueError:
        return False
    if parsed.scheme.lower() != "https":
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    host = (parsed.hostname or "").lower()
    if not host or host not in allowed_hosts:
        return False
    try:
        port = parsed.port
    except ValueError:
        return False
    return port in (None, 443)


def github_safe_get(
    url: str,
    *,
    allowed_hosts: frozenset[str],
    redirect_hosts: frozenset[str] | None = None,
    http_get: Callable[..., Any] | None = None,
    timeout: int = 15,
    headers: dict[str, str] | None = None,
    stream: bool = False,
    max_redirects: int = MAX_REDIRECT_HOPS,
) -> Any:
    """GET *url* enforcing HTTPS, exact host allowlists, and manual redirects."""
    if http_get is None:
        import requests

        http_get = requests.get

    effective_redirect_hosts = (
        allowed_hosts if redirect_hosts is None else redirect_hosts
    )
    current_url = url.strip()
    if not is_allowed_github_url(current_url, allowed_hosts=allowed_hosts):
        raise ValueError(f"Disallowed URL for GitHub request: {current_url!r}")

    req_headers = dict(headers) if headers else None
    for hop in range(max_redirects + 1):
        kwargs: dict[str, Any] = {
            "timeout": timeout,
            "allow_redirects": False,
        }
        if stream:
            kwargs["stream"] = True
        if req_headers:
            kwargs["headers"] = req_headers

        res = http_get(current_url, **kwargs)
        status = getattr(res, "status_code", 200)
        if not isinstance(status, int) or status not in _REDIRECT_STATUS_CODES:
            return res

        res_headers = getattr(res, "headers", None) or {}
        location = str(
            res_headers.get("location") or res_headers.get("Location") or ""
        ).strip()
        close_fn = getattr(res, "close", None)
        if callable(close_fn):
            close_fn()

        if not location:
            raise ValueError(f"Redirect (HTTP {status}) missing Location header")
        next_url = urljoin(current_url, location)
        if not is_allowed_github_url(next_url, allowed_hosts=effective_redirect_hosts):
            raise ValueError(
                f"Disallowed redirect target (HTTP {status}): {next_url!r}"
            )
        if hop >= max_redirects:
            raise ValueError(f"Too many redirects ({max_redirects}) fetching {url!r}")

        if (
            req_headers
            and urlsplit(next_url).hostname != urlsplit(current_url).hostname
        ):
            req_headers = {
                k: v for k, v in req_headers.items() if k.lower() != "authorization"
            }
        current_url = next_url

    raise ValueError(f"Too many redirects ({max_redirects}) fetching {url!r}")


def read_response_bytes_capped(res: Any, max_bytes: int) -> bytes:
    """Read up to *max_bytes* from a streamed HTTP response; raise on overflow."""
    res_headers = getattr(res, "headers", None) or {}
    raw_len = res_headers.get("content-length")
    try:
        declared = int(str(raw_len).strip()) if raw_len not in (None, "") else 0
    except (TypeError, ValueError):
        declared = 0
    if declared > max_bytes:
        raise ValueError(
            f"Response content-length {declared} exceeds limit {max_bytes}"
        )

    chunks: list[bytes] = []
    total = 0
    iter_content = getattr(res, "iter_content", None)
    if callable(iter_content):
        for chunk in iter_content(chunk_size=64 * 1024):
            if not chunk:
                continue
            total += len(chunk)
            if total > max_bytes:
                raise ValueError(f"Response body exceeds limit {max_bytes}")
            chunks.append(chunk)
        return b"".join(chunks)

    raw = getattr(res, "content", None)
    if isinstance(raw, (bytes, bytearray)):
        if len(raw) > max_bytes:
            raise ValueError(f"Response body exceeds limit {max_bytes}")
        return bytes(raw)
    raise ValueError("Response does not support streaming read")


def _chmod_no_follow(path: str, mode: int) -> None:
    """Set POSIX mode on *path* without following symlinks or requiring read access."""
    o_nofollow = getattr(os, "O_NOFOLLOW", 0)
    o_nonblock = getattr(os, "O_NONBLOCK", 0)
    if o_nofollow and hasattr(os, "fchmod"):
        try:
            fd = os.open(path, os.O_RDONLY | o_nofollow | o_nonblock)
        except PermissionError:
            # Owned regular files with mode 0000/0200 cannot be opened O_RDONLY.
            # On Linux, O_PATH|O_NOFOLLOW pins the inode without reading it, and
            # chmod on /proc/self/fd/<fd> acts on that verified regular file.
            o_path = getattr(os, "O_PATH", 0)
            if o_path:
                fd = os.open(path, o_path | o_nofollow)
                try:
                    st = os.fstat(fd)
                    if not stat.S_ISREG(st.st_mode):
                        raise OSError(f"Refusing to chmod non-regular file: {path}")
                    os.chmod(f"/proc/self/fd/{fd}", mode)
                finally:
                    os.close(fd)
                return
            if os.chmod in os.supports_follow_symlinks:
                st = os.lstat(path)
                if not stat.S_ISREG(st.st_mode):
                    raise OSError(
                        f"Refusing to chmod symlink or non-regular file: {path}"
                    )
                os.chmod(path, mode, follow_symlinks=False)
                return
            st = os.lstat(path)
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                raise OSError(f"Refusing to chmod symlink or non-regular file: {path}")
            os.chmod(path, mode)
            return
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise OSError(f"Refusing to chmod non-regular file: {path}")
            os.fchmod(fd, mode)
        finally:
            os.close(fd)
        return
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise OSError(f"Refusing to chmod symlink or non-regular file: {path}")
    os.chmod(path, mode)


def _close_untransferred_fds(*fds: int | None) -> None:
    """Close any mkstemp descriptors not yet handed to ``os.fdopen``."""
    for fd in fds:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass


def _fdopen_transfer(fd_var: list, fd: int, mode: str):
    """Wrap ``os.fdopen`` and clear ``fd_var[0]`` so the ``finally`` skip it.

    Ownership of the descriptor moves to the returned file object; the
    caller must still use ``with`` so the file object is closed.
    """
    file_obj = os.fdopen(fd, mode)
    fd_var[0] = None
    return file_obj


def clean_version(version: str) -> str:
    """Normalize version string by removing leading 'v', build info, and whitespace.

    Returns ``""`` for anything that is not a bare semver-ish token
    (no path separators or ``..``), so callers can reject it as invalid.
    """
    version = version.strip()
    if not version:
        return ""
    if version.startswith(("v", "V")):
        version = version[1:]
    # Handle version string like "0.32.0, built with..."
    tokens = version.split(",")[0].strip().split()
    if not tokens:
        return ""
    version = tokens[0].strip()
    if "/" in version or "\\" in version or ".." in version:
        return ""
    if not re.fullmatch(r"\d+\.\d+\.\d+(?:-[A-Za-z0-9.-]+)?", version, re.ASCII):
        return ""
    return version


def parse_version_output(text: str) -> str:
    """Parses output from `immich-go version`."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return ""
    for line in lines:
        match = re.search(
            r"v?(\d+\.\d+\.\d+(?:-[A-Za-z0-9.-]+)?)(?=$|[\s,])", line, re.ASCII
        )
        if match:
            return clean_version(match.group(1))
    return clean_version(lines[0])


def get_version_support(version: str) -> VersionSupport:
    """Return support classification for a given version string."""
    from packaging.version import InvalidVersion, Version

    cleaned = clean_version(version)
    if not cleaned:
        return VersionSupport.UNKNOWN

    try:
        v = Version(cleaned)
    except InvalidVersion:
        return VersionSupport.UNKNOWN

    try:
        min_v = Version(MIN_SUPPORTED_IMMICH_GO_VERSION)
        max_v = Version(MAX_KNOWN_COMPATIBLE_IMMICH_GO_VERSION)
    except InvalidVersion:
        return VersionSupport.UNKNOWN

    if v < min_v:
        return VersionSupport.UNSUPPORTED_OLD

    if cleaned in TESTED_IMMICH_GO_VERSIONS:
        return VersionSupport.TESTED

    if v > max_v:
        return VersionSupport.UNTESTED_NEW

    return VersionSupport.UNTESTED_BUT_MAY_WORK


def calculate_sha256(data: bytes) -> str:
    """Calculate hex digest SHA256 of byte array."""
    return hashlib.sha256(data).hexdigest()


def load_binary_metadata(metadata_path: str | None = None) -> dict:
    """
    Load binary metadata from disk and migrate records from schema version 1.

    Parameters:
        metadata_path (str | None): Path to the metadata JSON file.

    Returns:
        dict: Metadata containing default top-level fields and migrated version records.
    """
    if metadata_path is None:
        metadata_path = str(default_metadata_path())
    meta = {
        "schema_version": 2,
        "selected_version": "",
        "manual_path": "",
        "versions": {},
    }

    if os.path.exists(metadata_path):
        try:
            with open(metadata_path, encoding="utf-8") as f:
                loaded = json.load(f)
                if isinstance(loaded, dict):
                    meta.update(loaded)
        except (json.JSONDecodeError, OSError):
            pass

    # Schema version migration
    schema_ver = meta.get("schema_version", 1)
    if isinstance(schema_ver, int) and schema_ver < 2:
        versions_dict = meta.get("versions", {})
        if isinstance(versions_dict, dict):
            for version, record in versions_dict.items():
                if isinstance(record, dict):
                    record.setdefault(
                        "gui_tested", version in TESTED_IMMICH_GO_VERSIONS
                    )
                    record.setdefault(
                        "support_status",
                        get_version_support(version).value,
                    )
                    record.setdefault("sha256", "")
                    record.setdefault("release_url", "")
        meta["schema_version"] = 2

    return meta


def save_binary_metadata(meta: dict, metadata_path: str | None = None) -> None:
    """Saves binary metadata JSON to disk atomically."""
    from .config_manager import _atomic_write_text

    if metadata_path is None:
        metadata_path = str(default_metadata_path())
    _atomic_write_text(Path(metadata_path), json.dumps(meta, indent=2))


def get_binary_path(meta: dict | None = None, base_dir: str | None = None) -> str:
    """Resolve effective executable binary path from metadata or standard directory."""
    if base_dir is None:
        base_dir = str(default_binary_base_dir())
    if meta is None:
        meta = load_binary_metadata()

    manual = meta.get("manual_path", "").strip()
    if manual and os.path.isfile(manual):
        return manual

    selected = meta.get("selected_version", "")
    if selected and selected in meta.get("versions", {}):
        v_record = meta["versions"][selected]
        if isinstance(v_record, dict) and "path" in v_record:
            path = v_record["path"]
            if os.path.isfile(path):
                return path

    binary_filename = "immich-go.exe" if sys.platform.startswith("win") else "immich-go"

    # Check selected version directory fallback
    if selected:
        version_path = os.path.join(base_dir, selected, binary_filename)
        if os.path.isfile(version_path):
            return version_path

    # Check legacy base directory
    legacy = os.path.join(base_dir, binary_filename)
    if os.path.isfile(legacy):
        return legacy

    return ""


class BinaryManager:
    """Encapsulates binary inspection, GitHub release checking, and extraction."""

    def __init__(
        self,
        base_dir: str | None = None,
        metadata_path: str | None = None,
        os_name: str | None = None,
        arch: str | None = None,
    ):
        self.base_dir = base_dir or str(default_binary_base_dir())
        self.metadata_path = metadata_path or os.path.join(
            self.base_dir, "metadata.json"
        )
        self.os_name = os_name or sys.platform
        self.arch = arch or platform.machine().lower()

    def load_metadata(self) -> dict:
        return load_binary_metadata(self.metadata_path)

    def save_metadata(self, meta: dict) -> None:
        save_binary_metadata(meta, self.metadata_path)

    def resolve_binary_path(self, meta: dict | None = None) -> str:
        meta_data = meta if meta is not None else self.load_metadata()
        return get_binary_path(meta_data, self.base_dir)

    def check_binary(self) -> BinaryStatus:
        """Inspects the local binary and returns a BinaryStatus."""
        binary_path = self.resolve_binary_path()
        if not binary_path or not os.path.exists(binary_path):
            return BinaryStatus(
                state="err",
                card_text="Binary: Missing",
                version_text="Not found",
                support=VersionSupport.UNKNOWN,
                message="Immich-Go binary not found.",
            )

        if not self.os_name.startswith("win") and not os.access(binary_path, os.X_OK):
            try:
                _chmod_no_follow(binary_path, 0o755)
            except OSError:
                return BinaryStatus(
                    state="err",
                    card_text="Binary: Permission Denied",
                    version_text="Not executable",
                    support=VersionSupport.UNKNOWN,
                    message="Binary exists but is not executable.",
                )

        try:
            # Resolve the path to an absolute string before invoking subprocess.
            # On Windows, unresolved relative paths or paths with mixed separators
            # can fail silently even when the file exists.
            resolved_path = str(Path(binary_path).resolve())
            res = subprocess.run(
                [resolved_path, "version"],
                env=scrub_sensitive_env(),
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
            version_text = parse_version_output(res.stdout or res.stderr)
            if not version_text:
                version_text = "Unknown"
        except Exception as e:
            return BinaryStatus(
                state="warn",
                card_text="Binary: Error",
                version_text="Error running binary",
                support=VersionSupport.UNKNOWN,
                message=f"Failed to execute binary version command: {e}",
            )

        support = get_version_support(version_text)

        if support == VersionSupport.TESTED:
            return BinaryStatus(
                state="ok",
                card_text=f"Binary: {version_text} (tested)",
                version_text=version_text,
                support=support,
                message=VERSION_NOTES.get(
                    version_text, "Tested and supported version."
                ),
            )
        if support == VersionSupport.UNTESTED_BUT_MAY_WORK:
            return BinaryStatus(
                state="warn",
                card_text=f"Binary: {version_text} (untested)",
                version_text=version_text,
                support=support,
                message=f"Version {version_text} is untested but within expected range.",
            )
        if support == VersionSupport.UNTESTED_NEW:
            return BinaryStatus(
                state="warn",
                card_text=f"Binary: {version_text} (newer than tested)",
                version_text=version_text,
                support=support,
                message=f"Version {version_text} is newer than tested version ({RECOMMENDED_IMMICH_GO_VERSION}).",
            )
        if support == VersionSupport.UNSUPPORTED_OLD:
            return BinaryStatus(
                state="warn",
                card_text=f"Binary: {version_text} (older than supported)",
                version_text=version_text,
                support=support,
                message=f"Version {version_text} is older than minimum supported version ({MIN_SUPPORTED_IMMICH_GO_VERSION}).",
            )

        return BinaryStatus(
            state="warn",
            card_text=f"Binary: {version_text}",
            version_text=version_text,
            support=support,
            message=f"Unknown support status for version {version_text}.",
        )

    def _github_request_kwargs(self, timeout: int) -> dict:
        """Build kwargs for GitHub API requests, attaching CI/user token if set."""
        kwargs: dict = {"timeout": timeout}
        token = (
            os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""
        ).strip()
        if token:
            kwargs["headers"] = {
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
            }
        return kwargs

    def _resolve_platform_asset_spec(self) -> tuple[str, str, str]:
        """Return (OS title name, arch token, archive extension) for release assets."""
        if self.os_name.startswith("win"):
            target_os = "Windows"
            ext = ".zip"
        elif self.os_name.startswith("darwin"):
            target_os = "Darwin"
            ext = ".tar.gz"
        else:
            target_os = "Linux"
            ext = ".tar.gz"

        arch_map = {
            "x86_64": "x86_64",
            "amd64": "x86_64",
            "aarch64": "arm64",
            "arm64": "arm64",
            "i386": "i386",
            "i686": "i386",
        }
        target_arch = arch_map.get(self.arch, "x86_64")
        return target_os, target_arch, ext

    def get_latest_version(self) -> str | None:
        """Fetch latest release tag from GitHub."""
        try:
            import requests

            url = "https://api.github.com/repos/simulot/immich-go/releases/latest"
            req_kwargs = self._github_request_kwargs(timeout=15)
            with github_safe_get(
                url,
                allowed_hosts=GITHUB_API_HOSTS,
                redirect_hosts=GITHUB_API_HOSTS,
                http_get=requests.get,
                stream=True,
                **req_kwargs,
            ) as res:
                res.raise_for_status()
                raw = read_response_bytes_capped(res, MAX_GITHUB_API_BYTES)
            data = json.loads(raw.decode("utf-8"))
            tag = data.get("tag_name", "")
            return clean_version(tag) if tag else None
        except Exception:
            return None

    def get_release_notes(self, version: str) -> str:
        """Fetch release notes for a given version tag."""
        data = self._fetch_release_json(version, timeout=15)
        return (data.get("body", "") or "") if data else ""

    def get_download_url(self, version: str | None = None) -> str | None:
        """Determine download URL for current OS/arch and target version."""
        if not version:
            version = self.get_latest_version()
        if not version:
            return None

        clean_v = clean_version(version)
        if not clean_v:
            return None
        target_os, target_arch, ext = self._resolve_platform_asset_spec()
        filename = f"immich-go_{target_os}_{target_arch}{ext}"
        return f"https://github.com/simulot/immich-go/releases/download/v{clean_v}/{filename}"

    def evaluate_update(
        self,
        current_version: str,
        latest_version: str,
        allow_untested: bool = False,
        release_notes: str = "",
    ) -> UpdateDecision:
        """Evaluates whether an update to latest_version should be allowed."""
        from packaging.version import InvalidVersion, Version

        latest_clean = clean_version(latest_version)
        current_clean = clean_version(current_version)

        try:
            if (
                current_clean
                and latest_clean
                and Version(current_clean) > Version(latest_clean)
            ):
                return UpdateDecision(
                    allowed=False,
                    requires_confirmation=False,
                    severity=UpdateSeverity.INFO,
                    message=f"You are already using a newer version ({current_clean}) than the latest checked release ({latest_clean}).",
                    latest_version=latest_clean,
                    current_version=current_clean,
                )
        except InvalidVersion:
            pass

        # 1. If latest_version is explicitly tested
        if latest_clean in TESTED_IMMICH_GO_VERSIONS:
            return UpdateDecision(
                allowed=True,
                requires_confirmation=True,
                severity=UpdateSeverity.INFO,
                message="This version has been tested with this GUI.",
                latest_version=latest_clean,
                current_version=current_clean,
            )

        has_breaking = (
            bool(_BREAKING_RE.search(release_notes)) if release_notes else False
        )

        # 2. If latest_version is newer than tested
        if not allow_untested:
            msg = (
                f"immich-go {latest_clean} is newer than the tested version ({RECOMMENDED_IMMICH_GO_VERSION}). "
                "Automatic update is disabled for untested versions. "
                "Review release notes or enable untested updates in settings."
            )
            if has_breaking:
                msg += " (Release notes indicate possible breaking CLI changes)."

            return UpdateDecision(
                allowed=False,
                requires_confirmation=False,
                severity=UpdateSeverity.WARNING,
                message=msg,
                latest_version=latest_clean,
                current_version=current_clean,
            )

        msg = (
            f"immich-go {latest_clean} has not been tested with this GUI. "
            "Review release notes before continuing."
        )
        if has_breaking:
            msg += "\n\nWarning: Release notes contain breaking change indicators."

        return UpdateDecision(
            allowed=True,
            requires_confirmation=True,
            severity=UpdateSeverity.WARNING,
            message=msg,
            latest_version=latest_clean,
            current_version=current_clean,
        )

    def _fetch_release_json(self, version: str, *, timeout: int = 10) -> dict | None:
        """Fetch GitHub release metadata JSON for a version tag."""
        try:
            import requests
        except Exception:
            return None

        clean_v = clean_version(version)
        if not clean_v:
            return None

        urls = [
            f"https://api.github.com/repos/simulot/immich-go/releases/tags/v{clean_v}",
            f"https://api.github.com/repos/simulot/immich-go/releases/tags/{clean_v}",
        ]
        req_kwargs = self._github_request_kwargs(timeout=timeout)
        for u in urls:
            try:
                with github_safe_get(
                    u,
                    allowed_hosts=GITHUB_API_HOSTS,
                    redirect_hosts=GITHUB_API_HOSTS,
                    http_get=requests.get,
                    stream=True,
                    **req_kwargs,
                ) as res:
                    if res.status_code == 200:
                        raw = read_response_bytes_capped(res, MAX_GITHUB_API_BYTES)
                        data = json.loads(raw.decode("utf-8"))
                        if isinstance(data, dict):
                            return data
            except Exception:
                pass
        return None

    def get_checksums_url(self, version: str) -> str | None:
        """Return browser_download_url for checksums.txt on a GitHub release."""
        data = self._fetch_release_json(version)
        if not data:
            return None
        for asset in data.get("assets", []):
            name = asset.get("name", "")
            if name.lower() == "checksums.txt":
                url = str(asset.get("browser_download_url", "") or "").strip()
                if url and is_allowed_github_url(
                    url, allowed_hosts=GITHUB_DOWNLOAD_HOSTS
                ):
                    return url
                return None
        return None

    def fetch_checksums(self, version: str) -> dict[str, str]:
        """Fetch and parse checksums.txt for a release version."""
        url = self.get_checksums_url(version)
        if not url:
            return {}
        try:
            import requests

            with github_safe_get(
                url,
                allowed_hosts=GITHUB_DOWNLOAD_HOSTS,
                redirect_hosts=GITHUB_DOWNLOAD_HOSTS,
                http_get=requests.get,
                timeout=15,
                stream=True,
            ) as res:
                res.raise_for_status()
                text = read_response_bytes_capped(
                    res, MAX_CHECKSUM_MANIFEST_BYTES
                ).decode("utf-8", errors="replace")
            checksums: dict[str, str] = {}
            for line in text.splitlines():
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                parts = line.split()
                if len(parts) >= 2:
                    checksums[parts[-1]] = parts[0]
            return checksums
        except Exception:
            return {}

    def verify_archive_checksum(self, archive_path: str, expected_hash: str) -> bool:
        """Verify SHA256 of an archive file against an expected hex digest."""
        if not expected_hash:
            return False
        digest = hashlib.sha256()
        try:
            with open(archive_path, "rb") as f:
                while chunk := f.read(1024 * 1024):
                    digest.update(chunk)
        except OSError:
            return False
        return digest.hexdigest().lower() == expected_hash.lower()

    def get_release_asset_url(self, version: str) -> str | None:
        """Fetch release metadata from GitHub API and discover asset URL for current OS/arch."""
        clean_v = clean_version(version)
        if not clean_v:
            return None

        title_os, target_arch, ext = self._resolve_platform_asset_spec()
        target_os = title_os.lower()

        data = self._fetch_release_json(clean_v)
        if data:
            for asset in data.get("assets", []):
                name = asset.get("name", "").lower()
                download_url = str(asset.get("browser_download_url", "") or "").strip()
                if (
                    target_os in name
                    and target_arch in name
                    and name.endswith(ext)
                    and download_url
                    and is_allowed_github_url(
                        download_url, allowed_hosts=GITHUB_DOWNLOAD_HOSTS
                    )
                ):
                    return download_url

        return self.get_download_url(version)

    def verify_extracted_binary(
        self, binary_path: str, expected_version: str | None = None
    ) -> bool:
        """Verify extracted binary by setting execution permissions and running version command.

        When *expected_version* is given, the reported version must match it
        exactly; otherwise any parseable version is accepted.
        """
        if not os.path.exists(binary_path):
            return False
        if not self.os_name.startswith("win"):
            try:
                _chmod_no_follow(binary_path, 0o755)
            except OSError:
                return False
        try:
            # Resolve the path before subprocess invocation (Windows robustness).
            resolved_path = str(Path(binary_path).resolve())
            res = subprocess.run(
                [resolved_path, "version"],
                env=scrub_sensitive_env(),
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            v_text = parse_version_output(res.stdout or res.stderr)
            if expected_version is not None:
                expected_clean = clean_version(expected_version)
                return bool(expected_clean) and v_text == expected_clean
            return bool(v_text)
        except Exception:
            return False

    def download_and_install(
        self,
        version: str,
        progress_cb: Callable[[int], None] | None = None,
        cancel_check: Callable[[], bool] | None = None,
    ) -> tuple[bool, str]:
        """Downloads, extracts, verifies, and selects an immich-go binary version.

        Uses temporary files for download and extraction, running verify_extracted_binary()
        before performing an atomic replacement. Returns (success, message).
        """
        clean_v = clean_version(version)
        if not clean_v:
            return False, "Invalid version tag"

        version_dir = os.path.join(self.base_dir, clean_v)
        os.makedirs(version_dir, exist_ok=True)

        binary_filename = (
            "immich-go.exe" if self.os_name.startswith("win") else "immich-go"
        )
        binary_path = os.path.join(version_dir, binary_filename)
        temp_archive_fd: list[int | None] = [None]
        temp_bin_fd: list[int | None] = [None]
        temp_archive = ""
        temp_bin = ""

        try:
            temp_archive_fd[0], temp_archive = tempfile.mkstemp(
                dir=version_dir, prefix=".download-", suffix=".tmp"
            )
            temp_bin_fd[0], temp_bin = tempfile.mkstemp(
                dir=version_dir, prefix=".immich-go-", suffix=".tmp"
            )
            import tarfile
            import zipfile

            import requests

            url = self.get_release_asset_url(clean_v)
            if not url:
                return False, f"Could not determine download URL for v{clean_v}"

            with github_safe_get(
                url,
                allowed_hosts=GITHUB_DOWNLOAD_HOSTS,
                redirect_hosts=GITHUB_DOWNLOAD_HOSTS,
                http_get=requests.get,
                timeout=60,
                stream=True,
            ) as res:
                res.raise_for_status()
                raw_cl = res.headers.get("content-length")
                total = int(raw_cl) if raw_cl and str(raw_cl).strip().isdigit() else 0
                if total > MAX_BINARY_ARCHIVE_BYTES:
                    return (
                        False,
                        "Downloaded archive exceeds the maximum allowed size — install aborted",
                    )
                downloaded = 0
                with _fdopen_transfer(temp_archive_fd, temp_archive_fd[0], "wb") as f:
                    for chunk in res.iter_content(chunk_size=1024 * 1024):
                        if cancel_check and cancel_check():
                            return False, "Download cancelled by user"
                        downloaded += len(chunk)
                        if downloaded > MAX_BINARY_ARCHIVE_BYTES:
                            return (
                                False,
                                "Downloaded archive exceeds the maximum allowed size — install aborted",
                            )
                        f.write(chunk)
                        if total > 0 and progress_cb:
                            progress_cb(int(downloaded * 100 / total))

            archive_name = os.path.basename(url.split("?")[0])
            checksums = self.fetch_checksums(clean_v)
            if not checksums:
                return (
                    False,
                    "Release checksums.txt not found — install aborted for safety",
                )

            expected_hash = checksums.get(archive_name)
            if not expected_hash:
                return (
                    False,
                    f"No checksum entry for {archive_name} in checksums.txt — install aborted",
                )

            if not self.verify_archive_checksum(temp_archive, expected_hash):
                return False, "Archive checksum verification failed — install aborted"

            def _extract_capped(source, target) -> bool:
                extracted = 0
                while chunk := source.read(1024 * 1024):
                    extracted += len(chunk)
                    if extracted > MAX_BINARY_EXTRACTED_BYTES:
                        return False
                    target.write(chunk)
                return True

            archive_name_lower = archive_name.lower()
            if archive_name_lower.endswith(".zip"):
                with zipfile.ZipFile(temp_archive) as z:
                    found = False
                    for info in z.infolist():
                        if info.is_dir():
                            continue
                        mode = info.external_attr >> 16
                        if mode and (mode & 0o170000) != 0o100000:
                            continue
                        base = os.path.basename(info.filename)
                        if base in ("immich-go", "immich-go.exe"):
                            with (
                                z.open(info) as source,
                                _fdopen_transfer(
                                    temp_bin_fd, temp_bin_fd[0], "wb"
                                ) as target,
                            ):
                                if not _extract_capped(source, target):
                                    return (
                                        False,
                                        "Extracted binary exceeds the maximum allowed size — install aborted",
                                    )
                            found = True
                            break
                    if not found:
                        return False, "Binary executable not found inside zip archive"
            elif archive_name_lower.endswith((".tar.gz", ".tgz")):
                with tarfile.open(name=temp_archive, mode="r:gz") as tar:
                    found = False
                    for member in tar.getmembers():
                        if not member.isfile():
                            continue
                        base = os.path.basename(member.name)
                        if base in ("immich-go", "immich-go.exe"):
                            source = tar.extractfile(member)
                            if source:
                                with (
                                    source,
                                    _fdopen_transfer(
                                        temp_bin_fd, temp_bin_fd[0], "wb"
                                    ) as target,
                                ):
                                    if not _extract_capped(source, target):
                                        return (
                                            False,
                                            "Extracted binary exceeds the maximum allowed size — install aborted",
                                        )
                                found = True
                            break
                    if not found:
                        return False, "Binary executable not found inside tar archive"
            else:
                return False, f"Unsupported archive format: {url}"

            if not self.verify_extracted_binary(temp_bin, expected_version=clean_v):
                return False, "Extracted binary failed post-install verification check."

            os.replace(temp_bin, binary_path)
            self.select_version(clean_v, binary_path, release_url=url)
            return True, f"Successfully installed immich-go v{clean_v}"

        except Exception as e:
            return False, str(e)
        finally:
            _close_untransferred_fds(temp_archive_fd[0], temp_bin_fd[0])
            for tmp_f in (temp_archive, temp_bin):
                if tmp_f and os.path.exists(tmp_f):
                    try:
                        os.remove(tmp_f)
                    except OSError:
                        pass

    def select_version(
        self,
        version: str,
        binary_path: str,
        sha256: str = "",
        release_url: str = "",
    ) -> None:
        """Updates selected version record in metadata and saves to disk."""
        v_clean = clean_version(version)
        if not v_clean:
            raise ValueError(f"Invalid version tag: {version!r}")
        meta = self.load_metadata()

        meta["selected_version"] = v_clean
        if "versions" not in meta or not isinstance(meta["versions"], dict):
            meta["versions"] = {}

        if not sha256 and os.path.exists(binary_path):
            try:
                with open(binary_path, "rb") as f:
                    sha256 = calculate_sha256(f.read())
            except OSError:
                pass

        meta["versions"][v_clean] = {
            "path": binary_path,
            "downloaded_at": datetime.now(UTC).isoformat(),
            "gui_tested": v_clean in TESTED_IMMICH_GO_VERSIONS,
            "support_status": get_version_support(v_clean).value,
            "sha256": sha256,
            "release_url": release_url
            or f"https://github.com/simulot/immich-go/releases/tag/v{v_clean}",
        }

        self.save_metadata(meta)
