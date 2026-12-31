"""Profile management logic for Immich-Go GUI.

Pure Python module, Qt-free.
"""

import contextlib
import json
import logging
import os
import re
import shutil
import stat
import sys
import threading
import tomllib
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import tomli_w

from .config_manager import (
    SecretStore,
    _atomic_replace_with_retry,
    _atomic_write_text,
    _file_override_keys,
    _keyring_disabled,
    read_secrets_readonly,
)

_log = logging.getLogger(__name__)


@dataclass
class ProfileInfo:
    name: str
    active: bool = False
    created_at: str = ""
    config_path: str = ""


class ProfileRenamePartialError(RuntimeError):
    """Raised when a profile rename failed late and rollback kept the new name."""

    def __init__(self, message: str, *, retained_name: str) -> None:
        super().__init__(message)
        self.retained_name = retained_name


_PROFILE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _-]{0,63}$")
_WINDOWS_RESERVED_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)


def _same_path(a: Path, b: Path) -> bool:
    try:
        return a.samefile(b)
    except OSError:
        return False


def profiles_root() -> Path:
    """Returns the base directory for profile storage."""
    from .config_manager import default_config_dir

    return default_config_dir() / "profiles"


def global_profiles_path() -> Path:
    """Returns the path to the global profiles.toml index file."""
    from .config_manager import default_config_dir

    return default_config_dir() / "profiles.toml"


def _allow_reserved_existing() -> bool:
    """Allow reading/managing pre-existing Windows-reserved names on POSIX."""
    return not sys.platform.startswith("win")


def _rename_marker_path() -> Path:
    return profiles_root() / ".rename-in-progress.json"


def _recover_interrupted_rename() -> None:
    """Recover a profile directory left at a temporary name after an interrupted rename.

    Caller must hold ``_profiles_index_lock()``.
    """
    marker_path = _rename_marker_path()
    if not marker_path.is_file():
        return
    try:
        data = json.loads(marker_path.read_text(encoding="utf-8"))
    except Exception as exc:
        _log.warning("Removing unreadable rename marker %s: %s", marker_path, exc)
        marker_path.unlink(missing_ok=True)
        return
    if not isinstance(data, dict):
        marker_path.unlink(missing_ok=True)
        return

    old_name = str(data.get("old_name", "")).strip()
    new_name = str(data.get("new_name", "")).strip()
    tmp_name = str(data.get("tmp_name", "")).strip()
    if (
        not tmp_name.startswith(".rename-")
        or "/" in tmp_name
        or "\\" in tmp_name
        or not validate_profile_name(old_name, allow_reserved=True)[0]
        or not validate_profile_name(new_name, allow_reserved=True)[0]
    ):
        _log.warning("Ignoring invalid rename recovery marker: %r", data)
        marker_path.unlink(missing_ok=True)
        return

    root = profiles_root()
    tmp_dir = root / tmp_name
    old_p_dir = root / old_name
    new_p_dir = root / new_name

    if tmp_dir.exists():
        idx_data = _load_profiles_index(force_reload=True)
        names = [
            item.get("name")
            for item in idx_data.get("profiles", [])
            if isinstance(item, dict)
        ]
        try:
            if new_name in names and old_name not in names and not new_p_dir.exists():
                tmp_dir.rename(new_p_dir)
                _log.info(
                    "Recovered interrupted rename forward: %s -> %s", tmp_name, new_name
                )
            elif not old_p_dir.exists():
                tmp_dir.rename(old_p_dir)
                _log.info(
                    "Rolled back interrupted rename: %s -> %s", tmp_name, old_name
                )
            else:
                _log.warning(
                    "Cannot auto-recover interrupted rename %r; target already exists",
                    data,
                )
                return
        except OSError as exc:
            _log.warning("Failed to recover interrupted rename %r: %s", data, exc)
            return

    try:
        marker_path.unlink(missing_ok=True)
    except OSError as exc:
        _log.warning("Failed to remove rename recovery marker %s: %s", marker_path, exc)


def _read_secrets_provider(cfg_path: Path) -> str:
    """Read ``[secrets].provider`` from a config.toml snapshot (default 'keyring')."""
    if not cfg_path.is_file():
        return "keyring"
    try:
        data = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
    except Exception:
        return "keyring"
    sec = data.get("secrets", {})
    if not isinstance(sec, dict):
        return "keyring"
    return str(sec.get("provider", "keyring") or "keyring").strip().lower()


def _missing_non_keyring_secret_keys(cfg_path: Path, sec_path: Path) -> tuple[str, ...]:
    """Return secret keys that may still depend on OS keyring for the given snapshot.

    Uses ``read_secrets_readonly`` so checking never quarantines or mutates
    ``secrets.toml``. Mirrors ``core.config_manager._get_secret_with_source()``:
    - Env overrides (``IMMICH_GO_GUI_API_KEY`` / ``IMMICH_GO_GUI_ADMIN_API_KEY``)
      always satisfy a key without keyring.
    - When ``[secrets].provider`` is ``"config"`` or ``"file"``, a concrete
      non-empty value in ``secrets.toml`` satisfies that key; missing keys
      still fall back to keyring and are returned here.
    - Otherwise (``provider == "keyring"``), only a non-empty value marked in
      ``_file_override_keys`` satisfies a key without keyring.
    """
    provider = _read_secrets_provider(cfg_path)
    secrets_data = read_secrets_readonly(sec_path)
    override_keys = _file_override_keys(secrets_data)
    env_map = {
        "api_key": "IMMICH_GO_GUI_API_KEY",
        "admin_api_key": "IMMICH_GO_GUI_ADMIN_API_KEY",
    }
    missing: list[str] = []
    for k in ("api_key", "admin_api_key"):
        if os.environ.get(env_map[k], "").strip():
            continue
        file_val = str(secrets_data.get(k, "")).strip()
        if provider in ("config", "file") and file_val:
            continue
        if k in override_keys and file_val:
            continue
        missing.append(k)
    return tuple(missing)


def profile_dir(name: str, *, allow_reserved: bool | None = None) -> Path:
    """Returns the directory path for a specific profile."""
    safe_name = sanitize_profile_name(name)
    effective_allow = (
        _allow_reserved_existing() if allow_reserved is None else allow_reserved
    )
    valid, err = validate_profile_name(safe_name, allow_reserved=effective_allow)
    if not valid:
        raise ValueError(err or f"Invalid profile name '{safe_name}'.")
    return profiles_root() / safe_name


def profile_config_path(name: str, *, allow_reserved: bool | None = None) -> Path:
    """Returns the config.toml path for a specific profile."""
    return profile_dir(name, allow_reserved=allow_reserved) / "config.toml"


def profile_secrets_path(name: str, *, allow_reserved: bool | None = None) -> Path:
    """Returns the secrets.toml path for a specific profile."""
    return profile_dir(name, allow_reserved=allow_reserved) / "secrets.toml"


def sanitize_profile_name(name: str) -> str:
    """Strip whitespace from profile name."""
    return name.strip()


def validate_profile_name(
    name: str,
    existing_names: list[str] | None = None,
    *,
    allow_reserved: bool = False,
) -> tuple[bool, str | None]:
    """Validate profile name format and uniqueness.

    Returns (is_valid, error_message).
    """
    clean_name = sanitize_profile_name(name)
    if not clean_name:
        return False, "Profile name cannot be empty."

    if clean_name in (".", "..") or "/" in clean_name or "\\" in clean_name:
        return False, "Profile name contains invalid characters or path specifiers."

    if not _PROFILE_NAME_RE.match(clean_name):
        return False, (
            "Profile name must start with an alphanumeric character and contain "
            "only letters, numbers, spaces, hyphens, or underscores (max 64 chars)."
        )

    if (
        not allow_reserved
        and clean_name.split(".", 1)[0].upper() in _WINDOWS_RESERVED_NAMES
    ):
        return False, f"Profile name '{clean_name}' is reserved by Windows."

    if existing_names:
        norm_existing = [n.strip().lower() for n in existing_names]
        if clean_name.lower() in norm_existing:
            return False, f"A profile named '{clean_name}' already exists."

    return True, None


_profiles_lock = threading.RLock()
_profiles_cache: dict | None = None
_profiles_cache_path: Path | None = None
_profiles_file_lock_depth = threading.local()


@contextlib.contextmanager
def _profiles_index_lock():
    """Serialize profiles.toml read-modify-write across threads and processes."""
    lock_path = global_profiles_path().with_name("profiles.toml.lock")
    with _profiles_lock:
        depth = getattr(_profiles_file_lock_depth, "depth", 0)
        if depth:
            _profiles_file_lock_depth.depth = depth + 1
            try:
                yield
            finally:
                _profiles_file_lock_depth.depth = depth
            return
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        open_flags = (
            os.O_RDWR
            | os.O_CREAT
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_NONBLOCK", 0)
            | getattr(os, "O_BINARY", 0)
        )
        fd = os.open(lock_path, open_flags, 0o600)
        try:
            if os.name == "posix":
                st = os.fstat(fd)
                if not stat.S_ISREG(st.st_mode):
                    raise OSError(f"Refusing non-regular lock file: {lock_path}")
                if hasattr(os, "fchmod"):
                    os.fchmod(fd, 0o600)
            fh = os.fdopen(fd, "a+b")
            fd = -1
        except BaseException:
            if fd != -1:
                os.close(fd)
            raise
        with fh:
            if sys.platform.startswith("win"):
                import msvcrt

                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl

                fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            _profiles_file_lock_depth.depth = 1
            try:
                yield
            finally:
                _profiles_file_lock_depth.depth = 0
                if sys.platform.startswith("win"):
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def _load_profiles_index(force_reload: bool = False) -> dict:
    global _profiles_cache, _profiles_cache_path
    with _profiles_lock:
        idx_path = global_profiles_path()
        if (
            not force_reload
            and _profiles_cache is not None
            and _profiles_cache_path == idx_path
        ):
            return _profiles_cache
        if not idx_path.exists():
            _profiles_cache = {}
            _profiles_cache_path = idx_path
            return _profiles_cache
        try:
            content = idx_path.read_text(encoding="utf-8")
            _profiles_cache = tomllib.loads(content)
        except Exception as exc:
            _log.warning(
                "Failed to parse profiles index %s: %s",
                idx_path,
                exc,
            )
            stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
            try:
                corrupt_path = idx_path.with_suffix(
                    idx_path.suffix + f".corrupt-{stamp}"
                )
                idx_path.rename(corrupt_path)
            except OSError:
                pass
            _profiles_cache = {}
        _profiles_cache_path = idx_path
        return _profiles_cache


def _save_profiles_index(data: dict) -> None:
    global _profiles_cache, _profiles_cache_path
    with _profiles_index_lock():
        text = tomli_w.dumps(data)
        idx_path = global_profiles_path()
        _atomic_write_text(idx_path, text, mode=0o644)
        _profiles_cache = data
        _profiles_cache_path = idx_path


def clear_profiles_cache() -> None:
    """Test helper / forced reload."""
    global _profiles_cache, _profiles_cache_path
    with _profiles_lock:
        _profiles_cache = None
        _profiles_cache_path = None


def _migrate_legacy_config_file(
    old_config: Path, default_cfg: Path, base_dir: Path
) -> None:
    """Copy a legacy config.toml into the default profile (best-effort).

    Failure is logged but does not abort the caller, so an independent legacy
    secrets.toml migration can still proceed on the same call.
    """
    try:
        shutil.copy2(old_config, default_cfg)
        if not default_cfg.exists():
            _log.error(
                "Profile migration failed: copy of %s did not create %s",
                old_config,
                default_cfg,
            )
            return
        if default_cfg.read_text(encoding="utf-8") != old_config.read_text(
            encoding="utf-8"
        ):
            _log.error(
                "Profile migration failed: copied config at %s does not match source",
                default_cfg,
            )
            default_cfg.unlink(missing_ok=True)
            return
        bak = base_dir / "config.toml.pre-profile.bak"
        old_config.rename(bak)
        _log.info(
            "Migrated legacy config %s -> %s",
            old_config,
            default_cfg,
        )
    except Exception as exc:
        _log.error(
            "Profile migration failed copying %s to %s: %s",
            old_config,
            default_cfg,
            exc,
        )


def _copy_secret_file_0600(
    src_path: Path, dst_path: Path, *, only_if_missing: bool = False
) -> None:
    """Copy a secrets file without a world-readable window on POSIX."""
    import tempfile

    dst_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=dst_path.parent,
        prefix=f".{dst_path.name}.",
        suffix=".tmp",
    )
    tmp_path = Path(tmp_name)
    try:
        if os.name == "posix":
            os.chmod(tmp_path, 0o600)
        with os.fdopen(fd, "wb") as dst_fh, src_path.open("rb") as src_fh:
            shutil.copyfileobj(src_fh, dst_fh)
        if os.name == "posix":
            os.chmod(tmp_path, 0o600)
        _atomic_replace_with_retry(tmp_path, dst_path, only_if_missing=only_if_missing)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def migrate_single_config_to_default() -> None:
    """One-time migration helper converting legacy single-config to default profile."""
    env_override = os.environ.get("IMMICH_GO_GUI_CONFIG", "").strip()
    if env_override:
        return

    from .config_manager import default_config_dir

    base_dir = default_config_dir()
    old_config = base_dir / "config.toml"
    old_secrets = base_dir / "secrets.toml"
    default_p_dir = profiles_root() / "default"
    default_cfg = default_p_dir / "config.toml"
    default_sec = default_p_dir / "secrets.toml"

    # Migrate when legacy root files exist but the default profile copy is missing.
    # profiles/ may already exist from ensure_default_profile() without a prior copy.
    if not old_config.exists() and not old_secrets.exists():
        return
    if default_cfg.exists() and (not old_secrets.exists() or default_sec.exists()):
        return

    default_p_dir.mkdir(parents=True, exist_ok=True)

    if old_config.exists() and not default_cfg.exists():
        _migrate_legacy_config_file(old_config, default_cfg, base_dir)

    if old_secrets.exists() and not default_sec.exists():
        try:
            _copy_secret_file_0600(old_secrets, default_sec, only_if_missing=True)
            if not default_sec.exists():
                _log.error(
                    "Profile migration failed: secrets copy did not create target file"
                )
                return
            sbak = base_dir / "secrets.toml.pre-profile.bak"
            old_secrets.rename(sbak)
            if os.name == "posix":
                try:
                    os.chmod(sbak, 0o600)
                except OSError:
                    pass
            _log.info("Migrated legacy secrets to default profile")
        except FileExistsError:
            _log.info(
                "Skipping legacy secrets migration because %s already exists",
                default_sec,
            )
        except Exception as exc:
            _log.error(
                "Profile migration failed copying secrets to default profile: %s",
                exc,
            )
    elif default_sec.exists() and os.name == "posix":
        try:
            os.chmod(default_sec, 0o600)
        except OSError:
            pass

    if default_cfg.exists() or default_sec.exists():
        now_iso = datetime.now(UTC).isoformat()
        with _profiles_index_lock():
            idx_data = _load_profiles_index(force_reload=True)
            p_list = idx_data.get("profiles", [])
            if not any(
                p.get("name") == "default" for p in p_list if isinstance(p, dict)
            ):
                p_list.append({"name": "default", "created_at": now_iso})
                idx_data["profiles"] = p_list
            if not idx_data.get("active_profile"):
                idx_data["active_profile"] = "default"
            if "schema_version" not in idx_data:
                idx_data["schema_version"] = 1
            _save_profiles_index(idx_data)


def ensure_default_profile() -> None:
    """Ensures at least the default profile directory and profiles.toml index exist."""
    with _profiles_index_lock():
        migrate_single_config_to_default()
        _recover_interrupted_rename()

        idx_path = global_profiles_path()
        dirty = not idx_path.exists()
        idx_data = _load_profiles_index(force_reload=True)
        p_list = idx_data.get("profiles", [])

        has_default = any(
            p.get("name") == "default" for p in p_list if isinstance(p, dict)
        )
        if not has_default:
            now_iso = datetime.now(UTC).isoformat()
            p_list.append({"name": "default", "created_at": now_iso})
            idx_data["profiles"] = p_list
            dirty = True

        stored_active = idx_data.get("active_profile")
        active_valid = (
            isinstance(stored_active, str)
            and validate_profile_name(
                stored_active, allow_reserved=_allow_reserved_existing()
            )[0]
        )
        if not active_valid:
            if stored_active not in (None, ""):
                _log.warning(
                    "Resetting invalid active_profile %r to 'default'", stored_active
                )
            idx_data["active_profile"] = "default"
            dirty = True
        if "schema_version" not in idx_data:
            idx_data["schema_version"] = 1
            dirty = True

        if dirty:
            _save_profiles_index(idx_data)

        def_dir = profile_dir("default")
        def_dir.mkdir(parents=True, exist_ok=True)


def active_profile_name() -> str:
    """Returns the currently active profile name.

    Falls back to ``"default"`` when the stored name fails validation,
    so a poisoned index can never steer path resolution outside the
    profiles root.
    """
    ensure_default_profile()
    idx_data = _load_profiles_index()
    stored = idx_data.get("active_profile")
    if not isinstance(stored, str) or not stored:
        return "default"
    valid, _err = validate_profile_name(
        stored, allow_reserved=_allow_reserved_existing()
    )
    return stored if valid else "default"


def set_active_profile_name(name: str) -> None:
    """Sets the active profile name in profiles.toml."""
    ensure_default_profile()
    clean_name = sanitize_profile_name(name)
    valid, err = validate_profile_name(
        clean_name, allow_reserved=_allow_reserved_existing()
    )
    if not valid:
        raise ValueError(err or f"Invalid profile name '{clean_name}'.")
    with _profiles_index_lock():
        idx_data = _load_profiles_index(force_reload=True)
        p_list = idx_data.get("profiles", [])

        if not any(p.get("name") == clean_name for p in p_list if isinstance(p, dict)):
            raise ValueError(f"Profile '{clean_name}' does not exist.")

        idx_data["active_profile"] = clean_name
        _save_profiles_index(idx_data)


def list_profiles() -> list[ProfileInfo]:
    """Lists all available profiles."""
    ensure_default_profile()
    idx_data = _load_profiles_index()
    active_name = idx_data.get("active_profile", "default")
    p_list = idx_data.get("profiles", [])
    allow_reserved = _allow_reserved_existing()

    results = []
    for item in p_list:
        if isinstance(item, dict):
            pname = item.get("name", "")
            if not isinstance(pname, str) or not pname:
                continue
            valid, _err = validate_profile_name(pname, allow_reserved=allow_reserved)
            if not valid:
                _log.warning("Skipping invalid profile entry in index: %r", pname)
                continue
            results.append(
                ProfileInfo(
                    name=pname,
                    active=(pname == active_name),
                    created_at=item.get("created_at", ""),
                    config_path=str(
                        profile_config_path(pname, allow_reserved=allow_reserved)
                    ),
                )
            )

    return results


def create_profile(name: str, copy_from: str | None = None) -> ProfileInfo:
    """Creates a new profile, optionally copying configuration and secrets from copy_from."""
    ensure_default_profile()
    clean_name = sanitize_profile_name(name)
    allow_reserved = _allow_reserved_existing()

    clean_copy_from: str | None = None
    if copy_from:
        clean_copy_from = sanitize_profile_name(copy_from)
        valid_src, err_src = validate_profile_name(
            clean_copy_from, allow_reserved=allow_reserved
        )
        if not valid_src:
            raise ValueError(err_src or f"Invalid source profile name '{copy_from}'.")

    with _profiles_index_lock():
        idx_data = _load_profiles_index(force_reload=True)
        p_list = idx_data.get("profiles", [])
        existing: list[str] = []
        for item in p_list:
            if not isinstance(item, dict):
                continue
            pname = item.get("name", "")
            if not isinstance(pname, str) or not pname:
                continue
            valid_existing, _err_existing = validate_profile_name(
                pname, allow_reserved=allow_reserved
            )
            if valid_existing:
                existing.append(pname)

        valid, err = validate_profile_name(clean_name, existing, allow_reserved=False)
        if not valid:
            raise ValueError(err or "Invalid profile name.")

        p_dir = profile_dir(clean_name, allow_reserved=False)
        p_dir_existed = p_dir.exists()
        if p_dir_existed and not clean_copy_from:
            raise FileExistsError(
                f"Profile directory '{clean_name}' already exists on disk."
            )
        p_dir.mkdir(parents=True, exist_ok=True)

        rollback_fn = None
        secrets_copied = False
        prev_dst_secrets: dict[str, str] | None = None
        if clean_copy_from:
            src_dir = profile_dir(clean_copy_from, allow_reserved=allow_reserved)
            if src_dir.exists():
                created_files: list[Path] = []
                backups: list[tuple[Path, bytes, int]] = []

                def _copy_with_rollback(src_path: Path, dst_path: Path) -> None:
                    if not src_path.exists():
                        return
                    if dst_path.exists():
                        try:
                            mode = dst_path.stat().st_mode & 0o777
                        except OSError:
                            mode = 0o600
                        backups.append((dst_path, dst_path.read_bytes(), mode))
                    else:
                        created_files.append(dst_path)
                    if src_path.name == "secrets.toml":
                        _copy_secret_file_0600(src_path, dst_path)
                    else:
                        shutil.copy2(src_path, dst_path)

                def _rollback_copied_files() -> None:
                    if not p_dir_existed:
                        shutil.rmtree(p_dir, ignore_errors=True)
                        return
                    for dst_path, raw_bytes, mode in backups:
                        try:
                            dst_path.write_bytes(raw_bytes)
                            os.chmod(dst_path, mode)
                        except OSError:
                            pass
                    for dst_path in created_files:
                        try:
                            dst_path.unlink(missing_ok=True)
                        except OSError:
                            pass

                rollback_fn = _rollback_copied_files
                dst_cfg = profile_config_path(clean_name, allow_reserved=False)
                dst_sec = profile_secrets_path(clean_name, allow_reserved=False)
                try:
                    _copy_with_rollback(
                        profile_config_path(
                            clean_copy_from, allow_reserved=allow_reserved
                        ),
                        dst_cfg,
                    )
                    _copy_with_rollback(
                        profile_secrets_path(
                            clean_copy_from, allow_reserved=allow_reserved
                        ),
                        dst_sec,
                    )
                    # Evaluate against the copied destination snapshot rather than
                    # rereading the live source files to avoid a TOCTOU race.
                    missing_keys = _missing_non_keyring_secret_keys(dst_cfg, dst_sec)
                    dst_provider = _read_secrets_provider(dst_cfg)
                    if not missing_keys:
                        copied_ok = True
                    elif (
                        _keyring_disabled()
                        and dst_provider in ("config", "file")
                        and "api_key" not in missing_keys
                    ):
                        _log.warning(
                            "Copied profile '%s' to '%s' while keyring is disabled; "
                            "any keyring-only optional credentials could not be "
                            "transferred and may need to be re-entered.",
                            clean_copy_from,
                            clean_name,
                        )
                        copied_ok = True
                    elif _keyring_disabled():
                        raise RuntimeError(
                            "Cannot copy profile while keyring is disabled because "
                            "keyring-backed secrets cannot be transferred. Switch "
                            "secrets provider to 'config' (file) or re-enable keyring."
                        )
                    else:
                        try:
                            prev_dst_secrets = {
                                k: SecretStore._get_secret_strict(clean_name, k)
                                for k in ("api_key", "admin_api_key")
                            }
                        except Exception as exc:
                            raise RuntimeError(
                                "Failed to snapshot destination secrets before copying."
                            ) from exc
                        copied_ok = SecretStore.copy_secrets(
                            clean_copy_from, clean_name
                        )
                        secrets_copied = bool(copied_ok)
                except BaseException:
                    _rollback_copied_files()
                    raise
                if not copied_ok:
                    _rollback_copied_files()
                    raise RuntimeError("Failed to copy secrets to new profile.")

        now_iso = datetime.now(UTC).isoformat()
        if not isinstance(p_list, list):
            p_list = []
        p_list.append({"name": clean_name, "created_at": now_iso})
        idx_data["profiles"] = p_list
        try:
            _save_profiles_index(idx_data)
        except BaseException:
            index_still_registered = False
            try:
                persisted = _load_profiles_index(force_reload=True)
                persisted_profiles = persisted.get("profiles", [])
                if any(
                    isinstance(item, dict) and item.get("name") == clean_name
                    for item in persisted_profiles
                ):
                    persisted["profiles"] = [
                        item
                        for item in persisted_profiles
                        if not (
                            isinstance(item, dict) and item.get("name") == clean_name
                        )
                    ]
                    if persisted.get("active_profile") == clean_name:
                        persisted["active_profile"] = "default"
                    _save_profiles_index(persisted)
            except BaseException:
                index_still_registered = True
            if not index_still_registered:
                if rollback_fn is not None:
                    rollback_fn()
                elif not p_dir_existed:
                    shutil.rmtree(p_dir, ignore_errors=True)
                if secrets_copied and prev_dst_secrets is not None:
                    for k, prev_val in prev_dst_secrets.items():
                        try:
                            curr_val = SecretStore._get_secret_strict(clean_name, k)
                        except Exception:
                            curr_val = None
                        if curr_val == prev_val:
                            continue
                        if prev_val:
                            SecretStore.set_secret(clean_name, k, prev_val)
                        else:
                            SecretStore.clear_secret(clean_name, k)
            raise

    return ProfileInfo(
        name=clean_name,
        active=False,
        created_at=now_iso,
        config_path=str(profile_config_path(clean_name)),
    )


def duplicate_profile(source_name: str, new_name: str) -> ProfileInfo:
    """Duplicates an existing profile into a new profile."""
    return create_profile(new_name, copy_from=source_name)


def rename_profile(old_name: str, new_name: str) -> None:
    """Renames an existing profile and updates directory & secret keys."""
    ensure_default_profile()
    clean_old = sanitize_profile_name(old_name)
    clean_new = sanitize_profile_name(new_name)

    if clean_old == "default":
        raise ValueError("The 'default' profile cannot be renamed.")

    if clean_old == clean_new:
        return

    allow_reserved = _allow_reserved_existing()
    old_p_dir = profile_dir(clean_old, allow_reserved=allow_reserved)
    new_p_dir = profile_dir(clean_new, allow_reserved=False)
    case_only = clean_old.lower() == clean_new.lower()
    renamed_dir = False
    used_two_step_rename = False
    secrets_copied = False
    index_write_attempted = False
    history_rebase_attempted = False
    keyring_aliases = False

    def _two_step_rename(src: Path, dst: Path) -> None:
        tmp_name = f".rename-{os.getpid()}-{uuid.uuid4().hex}"
        tmp_dir = profiles_root() / tmp_name
        marker_path = _rename_marker_path()
        _atomic_write_text(
            marker_path,
            json.dumps(
                {
                    "old_name": src.name,
                    "new_name": dst.name,
                    "tmp_name": tmp_name,
                }
            ),
            mode=0o600,
        )
        src.rename(tmp_dir)
        try:
            tmp_dir.rename(dst)
        except BaseException:
            try:
                tmp_dir.rename(src)
                marker_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        try:
            marker_path.unlink(missing_ok=True)
        except OSError as exc:
            _log.warning(
                "Rename completed but failed to remove recovery marker %s: %s",
                marker_path,
                exc,
            )

    with _profiles_index_lock():
        _recover_interrupted_rename()
        idx_data = _load_profiles_index(force_reload=True)
        existing = [
            item["name"]
            for item in idx_data.get("profiles", [])
            if isinstance(item, dict)
            and isinstance(item.get("name"), str)
            and item["name"]
        ]
        if clean_old not in existing:
            raise ValueError(f"Profile '{clean_old}' does not exist.")

        other_existing = [e for e in existing if e != clean_old]
        valid, err = validate_profile_name(
            clean_new, other_existing, allow_reserved=False
        )
        if not valid:
            raise ValueError(err or "Invalid new profile name.")

        from .run_history import profile_has_live_run

        if profile_has_live_run(clean_old):
            raise RuntimeError(
                "Cannot rename a profile while one of its runs is still active."
            )

        try:
            old_cfg = profile_config_path(clean_old, allow_reserved=allow_reserved)
            old_sec = profile_secrets_path(clean_old, allow_reserved=allow_reserved)
            missing_keys = _missing_non_keyring_secret_keys(old_cfg, old_sec)
            old_provider = _read_secrets_provider(old_cfg)
            skip_keyring_copy = (
                _keyring_disabled()
                and old_provider in ("config", "file")
                and "api_key" not in missing_keys
            )
            if missing_keys and skip_keyring_copy:
                _log.warning(
                    "Renamed profile '%s' to '%s' while keyring is disabled; "
                    "any keyring-only optional credentials could not be "
                    "transferred and may need to be re-entered.",
                    clean_old,
                    clean_new,
                )
            elif missing_keys:
                if _keyring_disabled():
                    raise RuntimeError(
                        "Cannot rename profile while keyring is disabled because "
                        "keyring-backed secrets cannot be transferred. Switch "
                        "secrets provider to 'config' (file) or re-enable keyring."
                    )
                if case_only:
                    keyring_aliases = SecretStore.slots_alias(clean_old, clean_new)
                if not SecretStore.copy_secrets(clean_old, clean_new):
                    raise RuntimeError("Failed to copy secrets to renamed profile.")
                secrets_copied = True

            if old_p_dir.exists():
                if new_p_dir.exists():
                    if case_only and _same_path(old_p_dir, new_p_dir):
                        _two_step_rename(old_p_dir, new_p_dir)
                        used_two_step_rename = True
                        renamed_dir = True
                    else:
                        raise RuntimeError(
                            f"Profile directory '{clean_new}' already exists."
                        )
                else:
                    old_p_dir.rename(new_p_dir)
                    renamed_dir = True

            idx_data = _load_profiles_index(force_reload=True)
            if idx_data.get("active_profile") == clean_old:
                idx_data["active_profile"] = clean_new

            p_list = idx_data.get("profiles", [])
            for item in p_list:
                if isinstance(item, dict) and item.get("name") == clean_old:
                    item["name"] = clean_new

            idx_data["profiles"] = p_list
            index_write_attempted = True
            _save_profiles_index(idx_data)

            from .run_history import rebase_run_history_profile

            history_rebase_attempted = True
            rebase_run_history_profile(clean_old, clean_new)
        except BaseException as exc:
            index_still_points_to_new = False
            if index_write_attempted:
                needs_revert = False
                persisted = None
                try:
                    persisted = _load_profiles_index(force_reload=True)
                    needs_revert = persisted.get("active_profile") == clean_new or any(
                        isinstance(item, dict) and item.get("name") == clean_new
                        for item in persisted.get("profiles", [])
                    )
                except BaseException:
                    # Index state is unknown; do not report clean_new as retained.
                    needs_revert = False
                if needs_revert and persisted is not None:
                    try:
                        for item in persisted.get("profiles", []):
                            if isinstance(item, dict) and item.get("name") == clean_new:
                                item["name"] = clean_old
                        if persisted.get("active_profile") == clean_new:
                            persisted["active_profile"] = clean_old
                        _save_profiles_index(persisted)
                    except BaseException:
                        index_still_points_to_new = True
            if index_still_points_to_new:
                raise ProfileRenamePartialError(
                    f"Profile was renamed to '{clean_new}' on disk, but finalizing "
                    f"the rename failed: {exc}",
                    retained_name=clean_new,
                ) from exc
            dir_restored = False
            if renamed_dir and new_p_dir.exists():
                try:
                    if used_two_step_rename and _same_path(new_p_dir, old_p_dir):
                        _two_step_rename(new_p_dir, old_p_dir)
                        dir_restored = True
                    elif not old_p_dir.exists():
                        new_p_dir.rename(old_p_dir)
                        dir_restored = True
                except OSError:
                    pass
            if history_rebase_attempted and (dir_restored or not renamed_dir):
                try:
                    from .run_history import rebase_run_history_profile

                    rebase_run_history_profile(clean_new, clean_old)
                except Exception:
                    pass
            if secrets_copied and not keyring_aliases:
                SecretStore.clear_secret(clean_new, "api_key")
                SecretStore.clear_secret(clean_new, "admin_api_key")
            raise

        # Delete old secret slots only after the rename is fully committed so
        # an interrupt during cleanup cannot trigger rollback and lose both copies.
        if secrets_copied and not keyring_aliases:
            SecretStore.clear_secret(clean_old, "api_key")
            SecretStore.clear_secret(clean_old, "admin_api_key")


def delete_profile(name: str) -> None:
    """Deletes a profile directory and its associated secrets."""
    ensure_default_profile()
    clean_name = sanitize_profile_name(name)

    if clean_name == "default":
        raise ValueError("The 'default' profile cannot be deleted.")

    from .run_history import profile_has_live_run

    allow_reserved = _allow_reserved_existing()
    with _profiles_index_lock():
        idx_data = _load_profiles_index(force_reload=True)
        p_list = idx_data.get("profiles", [])
        if not any(isinstance(p, dict) and p.get("name") == clean_name for p in p_list):
            return
        if profile_has_live_run(clean_name):
            raise RuntimeError(
                "Cannot delete a profile while one of its runs is still active."
            )
        p_dir = profile_dir(clean_name, allow_reserved=allow_reserved)
        idx_data["profiles"] = [
            p for p in p_list if isinstance(p, dict) and p.get("name") != clean_name
        ]
        if idx_data.get("active_profile") == clean_name:
            idx_data["active_profile"] = "default"
        _save_profiles_index(idx_data)

        # Keep _profiles_index_lock held through directory & secret cleanup so a
        # concurrent create_profile(clean_name) cannot reuse the name mid-cleanup.
        if p_dir.exists():
            shutil.rmtree(p_dir, ignore_errors=True)

        SecretStore.clear_secret(clean_name, "api_key")
        SecretStore.clear_secret(clean_name, "admin_api_key")
