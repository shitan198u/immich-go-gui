"""Validation and input normalization helpers for Immich-Go GUI.

Pure Python module, Qt-free.
"""

import calendar
import glob
import os
import re
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

from .config_manager import DEFAULT_FLATPAK_APP_ID, flatpak_app_id, is_flatpak


def validate_server_url(url: str) -> tuple[bool, str | None]:
    """Validate server URL format."""
    if not url or not url.strip():
        return False, "Server URL is empty"
    clean = url.strip()
    if any(ord(c) < 0x20 or ord(c) == 0x7F for c in clean):
        return False, "Server URL must not contain control characters"
    try:
        parts = urlsplit(clean)
    except Exception:
        return False, "Invalid server URL format"

    if parts.scheme not in ("http", "https"):
        return False, "Server URL must start with http:// or https://"
    if parts.username is not None or parts.password is not None:
        return False, "Server URL must not contain a username or password"
    if not parts.hostname:
        return False, "Server URL hostname is missing"
    if parts.netloc and any(c.isspace() for c in parts.netloc):
        return False, "Server URL must not contain whitespace"
    try:
        port = parts.port
    except ValueError:
        return False, "Server port must be between 1 and 65535"

    if port is not None and not (1 <= port <= 65535):
        return False, "Server port must be between 1 and 65535"
    return True, None


def clean_date_range(text: str) -> str:
    """Normalize date range input.

    - strip outer whitespace
    - remove spaces around comma
    - return empty string if blank
    """
    if not text:
        return ""
    text = text.strip()
    if not text:
        return ""
    parts = [p.strip() for p in text.split(",")]
    return ",".join(parts)


def normalize_date_range_for_cli(text: str) -> str:
    """Normalize a date range string for immich-go CLI emission.

    Single-segment inputs (``YYYY``, ``YYYY-MM``, ``YYYY-MM-DD``) remain
    compact after whitespace stripping. Two-endpoint ranges (``start,end``)
    expand partial endpoints to ``YYYY-MM-DD,YYYY-MM-DD`` (start of period
    for the start endpoint, end of period for the end endpoint) because
    immich-go requires full dates on two-endpoint ranges.
    """
    cleaned = clean_date_range(text)
    if not cleaned:
        return ""
    parts = cleaned.split(",")
    if len(parts) != 2:
        return cleaned
    dt_start, err_start = _parse_partial_date(parts[0], end_of_period=False)
    dt_end, err_end = _parse_partial_date(parts[1], end_of_period=True)
    if err_start or err_end or dt_start is None or dt_end is None:
        return cleaned
    return f"{dt_start.strftime('%Y-%m-%d')},{dt_end.strftime('%Y-%m-%d')}"


_RE_YEAR = re.compile(r"^\d{4}$")
_RE_YEAR_MONTH = re.compile(r"^\d{4}-\d{2}$")
_RE_YEAR_MONTH_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _parse_partial_date(
    date_str: str, *, end_of_period: bool = False
) -> tuple[datetime | None, str | None]:
    """Helper to parse YYYY, YYYY-MM, YYYY-MM-DD.

    When ``end_of_period`` is True, returns the last calendar day of the
    specified year or month so mixed-precision ranges compare accurately.
    Returns (datetime_obj, error_message).
    """
    s = date_str.strip()
    if not s:
        return None, "Empty date segment"

    if _RE_YEAR.match(s):
        try:
            year = int(s)
            if end_of_period:
                return datetime(year, 12, 31, tzinfo=UTC), None
            return datetime(year, 1, 1, tzinfo=UTC), None
        except ValueError as e:
            return None, str(e)
    elif _RE_YEAR_MONTH.match(s):
        try:
            parts = s.split("-")
            year, month = int(parts[0]), int(parts[1])
            day = calendar.monthrange(year, month)[1] if end_of_period else 1
            return datetime(year, month, day, tzinfo=UTC), None
        except ValueError as e:
            return None, str(e)
    elif _RE_YEAR_MONTH_DAY.match(s):
        try:
            parts = [int(x) for x in s.split("-")]
            return datetime(parts[0], parts[1], parts[2], tzinfo=UTC), None
        except ValueError as e:
            return None, str(e)
    else:
        return (
            None,
            f"Invalid date format: '{s}'. Expected YYYY, YYYY-MM, or YYYY-MM-DD",
        )


def validate_date_range(text: str) -> tuple[bool, str | None]:
    """Validate date range input.

    Return (is_valid, error_message).
    Accept:
      - YYYY
      - YYYY-MM
      - YYYY-MM-DD
      - start,end (with optional spaces after comma)
    Reject:
      - invalid months
      - invalid days
      - impossible dates
      - start > end when comparable
    """
    cleaned = clean_date_range(text)
    if not cleaned:
        return True, None

    parts = cleaned.split(",")
    if len(parts) > 2:
        return (
            False,
            "Date range can have at most one start and one end date separated by comma",
        )

    if len(parts) == 1:
        _dt, err = _parse_partial_date(parts[0])
        if err:
            return False, err
        return True, None

    dt_start, err_start = _parse_partial_date(parts[0])
    if err_start:
        return False, f"Start date error: {err_start}"

    dt_end, err_end = _parse_partial_date(parts[1], end_of_period=True)
    if err_end:
        return False, f"End date error: {err_end}"

    if dt_start and dt_end and dt_start > dt_end:
        return False, f"Start date ({parts[0]}) cannot be after end date ({parts[1]})"

    return True, None


def normalize_extensions_csv(value: str) -> str:
    """Normalize extension lists.

    - split on comma
    - trim whitespace
    - lowercase
    - ensure leading dot
    - remove empties
    - deduplicate while preserving order
    - rejoin with commas
    """
    if not value:
        return ""
    seen = set()
    result = []
    for item in value.split(","):
        ext = item.strip().lower()
        if not ext:
            continue
        if not ext.startswith("."):
            ext = "." + ext
        if ext not in seen:
            seen.add(ext)
            result.append(ext)
    return ",".join(result)


def normalize_list_csv(value: str) -> list[str]:
    """Normalize generic comma-separated lists:

    - tags
    - albums
    - people
    Do not lowercase. Preserve hierarchy separators like '/'.
    """
    if not value:
        return []
    result = []
    for item in value.split(","):
        trimmed = item.strip()
        if trimmed:
            result.append(trimmed)
    return result


def has_glob_pattern(text: str) -> bool:
    """Return True if text contains *, ?, [, or ]."""
    return any(c in text for c in ("*", "?", "[", "]"))


def expand_source_paths(raw_text: str) -> tuple[list[str], list[str]]:
    """For multi-line path input:

    - split lines
    - strip lines
    - expand user (~)
    - make absolute
    - expand globs
    - return (expanded_paths, warnings)

    Warnings:
    - non-glob line that does not exist
    - glob line that matches nothing
    """
    if not raw_text:
        return [], []

    expanded_paths: list[str] = []
    warnings: list[str] = []

    flatpak_hint = (
        " If it exists outside Home, use Browse (portal) or grant access via "
        f"Flatseal or `flatpak override --user --filesystem=/mnt/your-drive:ro "
        f"{flatpak_app_id() or DEFAULT_FLATPAK_APP_ID}`."
        if is_flatpak()
        else ""
    )

    lines = [line.strip() for line in raw_text.splitlines() if line.strip()]
    for line in lines:
        item = os.path.expanduser(line)
        if not os.path.isabs(item):
            item = os.path.abspath(item)

        if has_glob_pattern(item):
            matches = glob.glob(item, recursive=True)
            if not matches:
                warnings.append(
                    f"Glob pattern '{line}' matched no files or directories.{flatpak_hint}"
                )
            else:
                expanded_paths.extend(sorted(matches))
        else:
            if not os.path.exists(item):
                warnings.append(f"Source path '{line}' does not exist.{flatpak_hint}")
            expanded_paths.append(item)

    return expanded_paths, warnings


def validate_destination_folder(
    write_to: str,
    source_paths: list[str],
) -> list[str]:
    """Return warnings/errors for destination folder.

    - warn if destination is inside a source path
    - warn if destination exists but is not a directory
    - warn if destination exists and is not writable
    """
    if not write_to:
        return []

    warnings: list[str] = []
    dest_path = Path(write_to).resolve()

    if dest_path.exists():
        if not dest_path.is_dir():
            warnings.append(f"Destination '{write_to}' exists but is not a directory.")
        elif not os.access(dest_path, os.W_OK):
            msg = f"Destination folder '{write_to}' exists but is not writable."
            if is_flatpak():
                app_id = flatpak_app_id() or DEFAULT_FLATPAK_APP_ID
                msg += (
                    " If targeting a path outside Home inside Flatpak, use Browse "
                    "(portal), pick a Home folder, or grant write access via Flatseal "
                    f"or `flatpak override --user --filesystem=<path> {app_id}`."
                )
            warnings.append(msg)

    for src in source_paths:
        if not src:
            continue
        try:
            src_path = Path(src).resolve()
            if dest_path == src_path or src_path in dest_path.parents:
                warnings.append(
                    f"Destination folder '{write_to}' is inside the source path '{src}'. "
                    "Future runs may include archived output."
                )
        except Exception:
            pass

    return warnings
