"""Profile management logic for Immich-Go GUI.

Pure Python module, Qt-free.
"""

import contextlib
import logging
import os
import re
import shutil
import sys
import threading
import tomllib
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import tomli_w

from .config_manager import SecretStore, _atomic_write_text, _keyring_disabled

_log = logging.getLogger(__name__)


@dataclass
class ProfileInfo:
    name: str
    active: bool = False
    created_at: str = ""
    config_path: str = ""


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


def profile_dir(name: str) -> Path:
    """Returns the directory path for a specific profile."""
    safe_name = sanitize_profile_name(name)
    valid, err = validate_profile_name(safe_name)
    if not valid:
        raise ValueError(err or f"Invalid profile name '{safe_name}'.")
    return profiles_root() / safe_name


def profile_config_path(name: str) -> Path:
    """Returns the config.toml path for a specific profile."""
    return profile_dir(name) / "config.toml"


def profile_secrets_path(name: str) -> Path:
    """Returns the secrets.toml path for a specific profile."""
    return profile_dir(name) / "secrets.toml"


def sanitize_profile_name(name: str) -> str:
    """Strip whitespace from profile name."""
    return name.strip()


def validate_profile_name(
    name: str, existing_names: list[str] | None = None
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

    if clean_name.split(".", 1)[0].upper() in _WINDOWS_RESERVED_NAMES:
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
        with lock_path.open("a+b") as fh:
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


def _copy_secret_file_0600(src_path: Path, dst_path: Path) -> None:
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
        os.replace(tmp_path, dst_path)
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
            _copy_secret_file_0600(old_secrets, default_sec)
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
            isinstance(stored_active, str) and validate_profile_name(stored_active)[0]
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
    valid, _err = validate_profile_name(stored)
    return stored if valid else "default"


def set_active_profile_name(name: str) -> None:
    """Sets the active profile name in profiles.toml."""
    ensure_default_profile()
    clean_name = sanitize_profile_name(name)
    valid, err = validate_profile_name(clean_name)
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

    results = []
    for item in p_list:
        if isinstance(item, dict):
            pname = item.get("name", "")
            if not isinstance(pname, str) or not pname:
                continue
            valid, _err = validate_profile_name(pname)
            if not valid:
                _log.warning("Skipping invalid profile entry in index: %r", pname)
                continue
            results.append(
                ProfileInfo(
                    name=pname,
                    active=(pname == active_name),
                    created_at=item.get("created_at", ""),
                    config_path=str(profile_config_path(pname)),
                )
            )

    return results


def create_profile(name: str, copy_from: str | None = None) -> ProfileInfo:
    """Creates a new profile, optionally copying configuration and secrets from copy_from."""
    ensure_default_profile()
    clean_name = sanitize_profile_name(name)

    clean_copy_from: str | None = None
    if copy_from:
        clean_copy_from = sanitize_profile_name(copy_from)
        valid_src, err_src = validate_profile_name(clean_copy_from)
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
            valid_existing, _err_existing = validate_profile_name(pname)
            if valid_existing:
                existing.append(pname)

        valid, err = validate_profile_name(clean_name, existing)
        if not valid:
            raise ValueError(err or "Invalid profile name.")

        p_dir = profile_dir(clean_name)
        p_dir_existed = p_dir.exists()
        p_dir.mkdir(parents=True, exist_ok=True)

        if clean_copy_from:
            src_dir = profile_dir(clean_copy_from)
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

                try:
                    _copy_with_rollback(
                        profile_config_path(clean_copy_from),
                        profile_config_path(clean_name),
                    )
                    _copy_with_rollback(
                        profile_secrets_path(clean_copy_from),
                        profile_secrets_path(clean_name),
                    )
                    copied_ok = (
                        True
                        if _keyring_disabled()
                        else SecretStore.copy_secrets(clean_copy_from, clean_name)
                    )
                except BaseException:
                    _rollback_copied_files()
                    raise
                if not copied_ok:
                    _rollback_copied_files()
                    raise RuntimeError("Failed to copy secrets to new profile.")

        now_iso = datetime.now(UTC).isoformat()
        p_list.append({"name": clean_name, "created_at": now_iso})
        idx_data["profiles"] = p_list
        _save_profiles_index(idx_data)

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

    existing = [p.name for p in list_profiles()]
    if clean_old not in existing:
        raise ValueError(f"Profile '{clean_old}' does not exist.")

    other_existing = [e for e in existing if e != clean_old]
    valid, err = validate_profile_name(clean_new, other_existing)
    if not valid:
        raise ValueError(err or "Invalid new profile name.")

    from .run_history import profile_has_live_run

    if profile_has_live_run(clean_old):
        raise RuntimeError(
            "Cannot rename a profile while one of its runs is still active."
        )

    old_p_dir = profile_dir(clean_old)
    new_p_dir = profile_dir(clean_new)
    case_only = clean_old.lower() == clean_new.lower()
    renamed_dir = False
    used_two_step_rename = False
    secrets_copied = False
    index_updated = False

    def _two_step_rename(src: Path, dst: Path) -> None:
        tmp_dir = profiles_root() / f".rename-{os.getpid()}-{uuid.uuid4().hex}"
        src.rename(tmp_dir)
        try:
            tmp_dir.rename(dst)
        except BaseException:
            try:
                tmp_dir.rename(src)
            except OSError:
                pass
            raise

    try:
        if not _keyring_disabled():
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

        with _profiles_index_lock():
            idx_data = _load_profiles_index(force_reload=True)
            if idx_data.get("active_profile") == clean_old:
                idx_data["active_profile"] = clean_new

            p_list = idx_data.get("profiles", [])
            for item in p_list:
                if isinstance(item, dict) and item.get("name") == clean_old:
                    item["name"] = clean_new

            idx_data["profiles"] = p_list
            _save_profiles_index(idx_data)
            index_updated = True

        from .run_history import rebase_run_history_profile

        rebase_run_history_profile(clean_old, clean_new)

        if not case_only:
            SecretStore.clear_secret(clean_old, "api_key")
            SecretStore.clear_secret(clean_old, "admin_api_key")
    except Exception:
        if index_updated:
            try:
                with _profiles_index_lock():
                    idx_data = _load_profiles_index(force_reload=True)
                    for item in idx_data.get("profiles", []):
                        if isinstance(item, dict) and item.get("name") == clean_new:
                            item["name"] = clean_old
                    if idx_data.get("active_profile") == clean_new:
                        idx_data["active_profile"] = clean_old
                    _save_profiles_index(idx_data)
            except Exception:
                pass
        if renamed_dir and new_p_dir.exists():
            try:
                if used_two_step_rename and _same_path(new_p_dir, old_p_dir):
                    _two_step_rename(new_p_dir, old_p_dir)
                elif not old_p_dir.exists():
                    new_p_dir.rename(old_p_dir)
            except OSError:
                pass
        if secrets_copied and not case_only:
            SecretStore.clear_secret(clean_new, "api_key")
            SecretStore.clear_secret(clean_new, "admin_api_key")
        raise


def delete_profile(name: str) -> None:
    """Deletes a profile directory and its associated secrets."""
    ensure_default_profile()
    clean_name = sanitize_profile_name(name)

    if clean_name == "default":
        raise ValueError("The 'default' profile cannot be deleted.")

    from .run_history import profile_has_live_run

    with _profiles_index_lock():
        idx_data = _load_profiles_index(force_reload=True)
        p_list = idx_data.get("profiles", [])
        if not any(isinstance(p, dict) and p.get("name") == clean_name for p in p_list):
            return
        if profile_has_live_run(clean_name):
            raise RuntimeError(
                "Cannot delete a profile while one of its runs is still active."
            )
        idx_data["profiles"] = [
            p for p in p_list if isinstance(p, dict) and p.get("name") != clean_name
        ]
        if idx_data.get("active_profile") == clean_name:
            idx_data["active_profile"] = "default"
        _save_profiles_index(idx_data)

    p_dir = profile_dir(clean_name)
    if p_dir.exists():
        shutil.rmtree(p_dir, ignore_errors=True)

    SecretStore.clear_secret(clean_name, "api_key")
    SecretStore.clear_secret(clean_name, "admin_api_key")
