"""TOML configuration loading, saving, and secret management logic.

This module handles user-level TOML configuration files and secret providers (OS keyring
and plaintext secrets.toml) without PySide6 or Qt dependencies.
"""

import logging
import os
import sys
import threading
import time
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from .models import AppConfig

_log = logging.getLogger(__name__)


def __getattr__(name: str):
    if name == "keyring":
        import keyring as _keyring

        globals()["keyring"] = _keyring
        return _keyring
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _get_keyring():
    return sys.modules[__name__].keyring


@dataclass
class SecretSaveResult:
    ok: bool
    provider_used: str
    message: str = ""


def _keyring_disabled() -> bool:
    return os.environ.get("IMMICH_GO_GUI_NO_KEYRING", "").strip().lower() in (
        "1",
        "true",
        "yes",
    )


class SecretStore:
    """Manages profile-scoped API keys via OS-native keyring with safe migration."""

    SERVICE_NAME = "immich-go-gui"

    @staticmethod
    def _service_name() -> str:
        """Return keyring service name, isolated for Flatpak installs."""
        if is_flatpak():
            return f"{SecretStore.SERVICE_NAME}-flatpak"
        return SecretStore.SERVICE_NAME

    @staticmethod
    def _make_keyring_user(profile_name: str, key: str) -> str:
        return f"{profile_name}:{key}"

    @staticmethod
    def _set_secret_unlocked(
        profile_name: str, key: str, value: str, *, clear_legacy: bool = True
    ) -> bool:
        if _keyring_disabled():
            return False
        service_name = SecretStore._service_name()
        user = SecretStore._make_keyring_user(profile_name, key)
        try:
            _get_keyring().set_password(service_name, user, value)
        except Exception:
            return False
        if (
            clear_legacy
            and not is_flatpak()
            and profile_name == "default"
            and key == "api_key"
        ):
            try:
                _get_keyring().delete_password(
                    SecretStore.SERVICE_NAME, "immich_api_key"
                )
            except Exception:
                pass
        return True

    @staticmethod
    def set_secret(profile_name: str, key: str, value: str) -> bool:
        with _secret_store_lock:
            return SecretStore._set_secret_unlocked(
                profile_name, key, value, clear_legacy=True
            )

    @staticmethod
    def get_secret(profile_name: str, key: str) -> str:
        if _keyring_disabled():
            return ""
        service_name = SecretStore._service_name()
        user = SecretStore._make_keyring_user(profile_name, key)
        with _secret_store_lock:
            try:
                val = _get_keyring().get_password(service_name, user)
                if val:
                    return val
            except Exception:
                pass

            # Legacy compatibility for default profile api_key (native installs only)
            if not is_flatpak() and profile_name == "default" and key == "api_key":
                try:
                    legacy_val = _get_keyring().get_password(
                        SecretStore.SERVICE_NAME, "immich_api_key"
                    )
                    if legacy_val:
                        # Non-destructive migration
                        if SecretStore._set_secret_unlocked(
                            "default", "api_key", legacy_val, clear_legacy=False
                        ):
                            # Verify read back before deleting old key
                            verified = _get_keyring().get_password(service_name, user)
                            if verified == legacy_val:
                                try:
                                    _get_keyring().delete_password(
                                        SecretStore.SERVICE_NAME, "immich_api_key"
                                    )
                                except Exception:
                                    pass
                        return legacy_val
                except Exception:
                    pass

            return ""

    @staticmethod
    def clear_secret(profile_name: str, key: str) -> None:
        if _keyring_disabled():
            return
        service_name = SecretStore._service_name()
        user = SecretStore._make_keyring_user(profile_name, key)
        with _secret_store_lock:
            try:
                _get_keyring().delete_password(service_name, user)
            except Exception:
                pass
            if not is_flatpak() and profile_name == "default" and key == "api_key":
                try:
                    _get_keyring().delete_password(
                        SecretStore.SERVICE_NAME, "immich_api_key"
                    )
                except Exception:
                    pass

    @staticmethod
    def _get_secret_strict(profile_name: str, key: str) -> str:
        """Read a secret without masking backend errors as absence."""
        if _keyring_disabled():
            raise OSError("Keyring is disabled")
        user = SecretStore._make_keyring_user(profile_name, key)
        with _secret_store_lock:
            val = _get_keyring().get_password(SecretStore._service_name(), user)
            if val:
                return val
            if not is_flatpak() and profile_name == "default" and key == "api_key":
                legacy_val = _get_keyring().get_password(
                    SecretStore.SERVICE_NAME, "immich_api_key"
                )
                if legacy_val:
                    return legacy_val
            return ""

    @staticmethod
    def slots_alias(profile_a: str, profile_b: str) -> bool:
        """Return True if *profile_a* and *profile_b* resolve to the same keyring slot.

        Probes the active keyring backend using a temporary key so filesystem
        case-sensitivity is never conflated with keyring case-sensitivity.
        Fails safe (returns True) if the backend cannot be probed.
        """
        if profile_a == profile_b:
            return True
        if profile_a.lower() != profile_b.lower():
            return False
        if _keyring_disabled():
            return True
        import uuid

        probe_key = f"__alias_probe_{uuid.uuid4().hex}"
        probe_val = uuid.uuid4().hex
        service = SecretStore._service_name()
        user_a = SecretStore._make_keyring_user(profile_a, probe_key)
        user_b = SecretStore._make_keyring_user(profile_b, probe_key)
        with _secret_store_lock:
            kr = _get_keyring()
            try:
                kr.set_password(service, user_a, probe_val)
                seen = kr.get_password(service, user_b)
                return seen == probe_val
            except Exception:
                return True
            finally:
                try:
                    kr.delete_password(service, user_a)
                except Exception:
                    pass

    @staticmethod
    def copy_secrets(src_profile: str, dst_profile: str) -> bool:
        if _keyring_disabled():
            return False
        to_copy: list[tuple[str, str]] = []
        previous: dict[str, str] = {}
        for k in ("api_key", "admin_api_key"):
            try:
                val = SecretStore._get_secret_strict(src_profile, k)
            except Exception:
                return False
            if not val:
                continue
            try:
                previous[k] = SecretStore._get_secret_strict(dst_profile, k)
            except Exception:
                return False
            to_copy.append((k, val))
        written_keys: list[str] = []
        ok = True
        for k, val in to_copy:
            if not SecretStore.set_secret(dst_profile, k, val):
                ok = False
                break
            written_keys.append(k)
            if SecretStore.get_secret(dst_profile, k) != val:
                ok = False
                break
        if not ok:
            for k in reversed(written_keys):
                prev = previous.get(k, "")
                if prev:
                    SecretStore.set_secret(dst_profile, k, prev)
                else:
                    SecretStore.clear_secret(dst_profile, k)
        return ok

    @staticmethod
    def migrate_from_qsettings(settings) -> None:
        """One-time migration helper for QSettings objects."""
        try:
            old_key = settings.value("api_key", "")
            if old_key:
                if SecretStore.set_secret("default", "api_key", old_key):
                    read_back = SecretStore.get_secret("default", "api_key")
                    if read_back == old_key:
                        settings.remove("api_key")
                        settings.sync()
        except Exception:
            pass

    # Legacy static helpers for backwards compatibility
    @staticmethod
    def set_api_key(api_key: str) -> None:
        SecretStore.set_secret("default", "api_key", api_key)

    @staticmethod
    def get_api_key() -> str:
        return SecretStore.get_secret("default", "api_key")

    @staticmethod
    def clear_api_key() -> None:
        SecretStore.clear_secret("default", "api_key")


FLATPAK_INFO_PATH = Path("/.flatpak-info")
DEFAULT_FLATPAK_APP_ID = "io.github.shitan198u.immich-go-gui"


def is_flatpak() -> bool:
    """Return True when running inside a Flatpak sandbox."""
    return bool(os.environ.get("FLATPAK_ID", "").strip()) or FLATPAK_INFO_PATH.is_file()


def flatpak_app_id() -> str | None:
    """Return the active Flatpak application ID when sandboxed, else None."""
    env_id = os.environ.get("FLATPAK_ID", "").strip()
    if env_id:
        return env_id
    if not FLATPAK_INFO_PATH.is_file():
        return None
    try:
        for line in FLATPAK_INFO_PATH.read_text(encoding="utf-8").splitlines():
            if line.startswith("name="):
                app_id = line.split("=", 1)[1].strip()
                if app_id:
                    return app_id
    except OSError:
        pass
    return DEFAULT_FLATPAK_APP_ID


def default_config_dir() -> Path:
    """Returns the user-level configuration directory."""
    env_override = os.environ.get("IMMICH_GO_GUI_CONFIG", "").strip()
    if env_override:
        return Path(env_override).parent

    xdg = os.environ.get("XDG_CONFIG_HOME")
    if xdg:
        return Path(xdg) / "immich-go-gui"

    if sys.platform.startswith("win"):
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
        return Path(base) / "immich-go-gui"
    if sys.platform.startswith("darwin"):
        return Path.home() / "Library" / "Application Support" / "immich-go-gui"
    return Path.home() / ".config" / "immich-go-gui"


def resolve_profile_name(
    profile_name: str | None = None, config: AppConfig | None = None
) -> str:
    """Resolve a non-empty profile name for config path and persistence."""
    from .profile_manager import active_profile_name

    candidate = (profile_name or "").strip()
    if not candidate and config is not None:
        candidate = (config.profile_name or "").strip()
    if not candidate:
        candidate = active_profile_name()
    return candidate or "default"


def default_config_path(profile_name: str | None = None) -> Path:
    """Returns the path to the config TOML file for the given or active profile."""
    env_override = os.environ.get("IMMICH_GO_GUI_CONFIG", "").strip()
    if env_override:
        return Path(env_override)

    from .profile_manager import profile_config_path

    return profile_config_path(resolve_profile_name(profile_name))


def default_secrets_path(profile_name: str | None = None) -> Path:
    """Returns the path to secrets.toml file for the given or active profile."""
    from .profile_manager import active_profile_name, profile_secrets_path

    target_profile = profile_name or active_profile_name()
    return profile_secrets_path(target_profile)


_atomic_write_lock = threading.Lock()
_secret_store_lock = threading.RLock()


def _atomic_replace_with_retry(
    src: Path,
    dst: Path,
    *,
    mode: int | None = None,
    only_if_missing: bool = False,
) -> None:
    """Set optional POSIX *mode* on *src* and atomically move it to *dst*.

    When *only_if_missing* is True, refuse to overwrite an existing *dst* on
    every retry attempt (raising ``FileExistsError``).
    """
    if mode is not None and os.name == "posix":
        try:
            os.chmod(src, mode)
        except OSError:
            pass

    for attempt in range(5):
        try:
            if only_if_missing:
                if os.path.lexists(dst):
                    raise FileExistsError(f"Destination already exists: {dst}")
                try:
                    os.link(src, dst)
                except (FileExistsError, PermissionError):
                    raise
                except OSError as exc:
                    if os.path.lexists(dst):
                        raise FileExistsError(
                            f"Destination already exists: {dst}"
                        ) from exc
                    if sys.platform != "win32":
                        raise
                    os.rename(src, dst)
                else:
                    try:
                        src.unlink(missing_ok=True)
                    except OSError:
                        pass
            else:
                os.replace(src, dst)
            break
        except PermissionError:
            if sys.platform != "win32" or attempt == 4:
                raise
            time.sleep(0.015 * (attempt + 1))


def _atomic_write_text(path: Path, text: str, mode: int | None = None) -> None:
    """Atomically writes text to path and optionally sets POSIX permissions."""
    import tempfile

    with _atomic_write_lock:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
        )
        tmp = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(text)

            _atomic_replace_with_retry(tmp, path, mode=mode)
        except BaseException:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise


def _quarantine_corrupt_file(path: Path) -> None:
    """Rename a corrupt file with a timestamp suffix for later inspection."""
    if not path.exists():
        return
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    corrupt_path = path.with_suffix(path.suffix + f".corrupt-{stamp}")
    try:
        path.rename(corrupt_path)
        if path.name == "secrets.toml" and os.name == "posix":
            try:
                os.chmod(corrupt_path, 0o600)
            except OSError:
                pass
    except OSError:
        pass


_config_load_warning: str | None = None


def get_config_load_warning() -> str | None:
    """Return a user-facing warning if the last load_config() quarantined a corrupt file."""
    return _config_load_warning


def load_config(path: Path | None = None, profile_name: str | None = None) -> AppConfig:
    """Loads configuration from user-level TOML file."""
    global _config_load_warning
    _config_load_warning = None

    resolved_profile = resolve_profile_name(profile_name)
    if path is None:
        path = default_config_path(resolved_profile)

    cfg = AppConfig()
    cfg.profile_name = resolved_profile

    if not path.exists():
        return cfg

    try:
        content = path.read_text(encoding="utf-8")
        data = tomllib.loads(content)
    except Exception as exc:
        _log.warning("Failed to parse config %s: %s", path, exc)
        _quarantine_corrupt_file(path)
        _config_load_warning = (
            f"Configuration file at {path} could not be parsed and was renamed. "
            "Default settings have been loaded."
        )
        return cfg

    raw_schema = data.get("schema_version", 2)
    schema_is_valid_int = isinstance(raw_schema, int) and not isinstance(
        raw_schema, bool
    )
    schema_is_legacy_int = schema_is_valid_int and raw_schema in (1, 2)
    if not schema_is_valid_int:
        _log.warning(
            "Invalid schema_version %r in %s; leaving file untouched",
            raw_schema,
            path,
        )
        _config_load_warning = (
            f"Configuration file at {path} has an unrecognized schema_version "
            f"({raw_schema!r}) and was left unmodified."
        )
        schema_version = 3
    else:
        schema_version = raw_schema
    cfg.schema_version = schema_version
    migrated = False

    gen = data.get("general", {})
    if not isinstance(gen, dict):
        gen = {}
    cfg.theme_mode = gen.get("theme", "system")
    cfg.advanced_mode = gen.get("advanced_mode", False)
    cfg.allow_untested_updates = gen.get("allow_untested_updates", False)

    srv = data.get("server", {})
    if not isinstance(srv, dict):
        srv = {}
    cfg.server_url = srv.get("url", "")
    cfg.skip_ssl = srv.get("skip_ssl", False)
    raw_timeout = srv.get("client_timeout_minutes", 60)
    if isinstance(raw_timeout, bool):
        cfg.client_timeout_minutes = 60
    else:
        try:
            cfg.client_timeout_minutes = int(raw_timeout)
        except (TypeError, ValueError):
            _log.warning(
                "Invalid client_timeout_minutes %r in %s; defaulting to 60",
                raw_timeout,
                path,
            )
            cfg.client_timeout_minutes = 60

    sec = data.get("secrets", {})
    if not isinstance(sec, dict):
        sec = {}
    cfg.secrets_provider = sec.get("provider", "keyring")

    if schema_is_legacy_int:
        form_state = data.get("form_state", {})
        if isinstance(form_state, dict):
            migrated_timeout = _extract_legacy_client_timeout(form_state)
            if migrated_timeout is not None:
                cfg.client_timeout_minutes = migrated_timeout
            _log.info(
                "Migrated config schema v%s -> v3 at %s (discarded legacy form_state)",
                schema_version,
                path,
            )
        cfg.schema_version = 3
        migrated = True
    # ``form_state`` is session-only and is intentionally never loaded from
    # schema-v3 configuration files.

    if migrated:
        _log.info(
            "Configuration format upgraded; workflow tab fields are no longer saved."
        )
        save_config(cfg, path=path, profile_name=cfg.profile_name)

    _log.info(
        "Loaded config profile=%s path=%s schema_version=%s",
        cfg.profile_name,
        path,
        cfg.schema_version,
    )
    return cfg


def _extract_legacy_client_timeout(form_state: dict) -> int | None:
    """Pull enabled client-timeout from legacy per-tab advanced form_state."""
    advanced = form_state.get("advanced", {})
    if not isinstance(advanced, dict):
        return None
    for tab_adv in advanced.values():
        if not isinstance(tab_adv, dict):
            continue
        row = tab_adv.get("client-timeout")
        if not isinstance(row, dict) or not row.get("enabled"):
            continue
        value = row.get("value")
        if value is None:
            continue
        try:
            return int(value)
        except (TypeError, ValueError):
            continue
    return None


def save_config(
    config: AppConfig, path: Path | None = None, profile_name: str | None = None
) -> None:
    """Saves AppConfig to user-level TOML file."""
    target_prof = resolve_profile_name(profile_name, config)
    config.profile_name = target_prof
    if path is None:
        path = default_config_path(target_prof)

    data = {
        "schema_version": 3,
        "general": {
            "theme": config.theme_mode,
            "advanced_mode": config.advanced_mode,
            "allow_untested_updates": config.allow_untested_updates,
        },
        "server": {
            "url": config.server_url,
            "skip_ssl": config.skip_ssl,
            "client_timeout_minutes": config.client_timeout_minutes,
        },
        "secrets": {
            "provider": config.secrets_provider,
        },
    }

    import tomli_w

    text = tomli_w.dumps(data)
    _atomic_write_text(path, text, mode=0o644)


def save_server_url(
    server_url: str,
    path: Path | None = None,
    profile_name: str | None = None,
) -> None:
    """Update only ``[server].url`` in the config file without resetting other keys."""
    if path is None:
        path = default_config_path(profile_name)

    if path.exists():
        try:
            data = tomllib.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            _log.warning(
                "Failed to read config for server URL update %s: %s", path, exc
            )
            data = {}
    else:
        data = {}

    server = data.get("server")
    if not isinstance(server, dict):
        server = {}
    server["url"] = server_url
    data["server"] = server
    data["schema_version"] = 3

    import tomli_w

    text = tomli_w.dumps(data)
    _atomic_write_text(path, text, mode=0o644)


def read_secrets_readonly(path: Path | None = None) -> dict:
    """Read plaintext secrets from secrets.toml without quarantining or mutating disk."""
    if path is None:
        path = default_secrets_path()

    if not path.exists():
        return {}

    try:
        content = path.read_text(encoding="utf-8")
        data = tomllib.loads(content)
        return data if isinstance(data, dict) else {}
    except Exception as exc:
        _log.warning(
            "Failed to read secrets (read-only) %s: %s",
            path,
            type(exc).__name__,
        )
        return {}


def load_secrets(path: Path | None = None) -> dict:
    """Loads plaintext secrets from secrets.toml."""
    if path is None:
        path = default_secrets_path()

    if not path.exists():
        return {}

    try:
        content = path.read_text(encoding="utf-8")
        return tomllib.loads(content)
    except Exception as exc:
        _log.warning("Failed to parse secrets %s: %s", path, type(exc).__name__)
        _quarantine_corrupt_file(path)
        return {}


def save_secrets(secrets: dict, path: Path | None = None) -> None:
    """Saves plaintext secrets to secrets.toml with 0600 permissions."""
    if path is None:
        path = default_secrets_path()

    import tomli_w

    text = tomli_w.dumps(secrets)
    _atomic_write_text(path, text, mode=0o600)


_FALLBACK_OVERRIDE_KEY = "_file_override_keys"


def _file_override_keys(secrets: dict) -> list[str]:
    raw = secrets.get(_FALLBACK_OVERRIDE_KEY)
    if isinstance(raw, list):
        return [str(item) for item in raw]
    return []


def _mark_file_override(secrets: dict, key: str) -> None:
    keys = _file_override_keys(secrets)
    if key not in keys:
        keys.append(key)
    secrets[_FALLBACK_OVERRIDE_KEY] = keys


def _unmark_file_override(secrets: dict, key: str) -> None:
    keys = [item for item in _file_override_keys(secrets) if item != key]
    if keys:
        secrets[_FALLBACK_OVERRIDE_KEY] = keys
    else:
        secrets.pop(_FALLBACK_OVERRIDE_KEY, None)


def _get_secret_with_source(
    profile_name: str = "default",
    key: str = "api_key",
    provider: str = "keyring",
    secrets_path: Path | None = None,
) -> tuple[str, str]:
    """Resolves secret value along with its provenance ('env', 'keyring', 'config', 'none')."""
    env_var = (
        "IMMICH_GO_GUI_API_KEY" if key == "api_key" else "IMMICH_GO_GUI_ADMIN_API_KEY"
    )
    env_val = os.environ.get(env_var, "").strip()
    if env_val:
        return env_val, "env"

    target_secrets_path = (
        secrets_path if secrets_path is not None else default_secrets_path(profile_name)
    )
    if provider == "config":
        secrets = load_secrets(target_secrets_path)
        val = str(secrets.get(key, "")).strip()
        if val:
            return val, "config"
        kr_val = SecretStore.get_secret(profile_name, key)
        return (kr_val, "keyring") if kr_val else ("", "none")

    secrets = load_secrets(target_secrets_path)
    if key in _file_override_keys(secrets):
        file_val = str(secrets.get(key, "")).strip()
        return (file_val, "config") if file_val else ("", "none")
    val = SecretStore.get_secret(profile_name, key)
    if val:
        return val, "keyring"
    file_val = str(secrets.get(key, "")).strip()
    return (file_val, "config") if file_val else ("", "none")


def get_secret_with_fallback(
    profile_name: str = "default",
    key: str = "api_key",
    provider: str = "keyring",
    secrets_path: Path | None = None,
) -> str:
    """Resolves secret using environment overrides and provider settings."""
    val, _source = _get_secret_with_source(
        profile_name=profile_name,
        key=key,
        provider=provider,
        secrets_path=secrets_path,
    )
    return val


def save_secret_with_fallback(
    profile_name: str = "default",
    key: str = "api_key",
    value: str = "",
    provider: str = "keyring",
    secrets_path: Path | None = None,
    warn_fn: Callable[[str], None] | None = None,
) -> SecretSaveResult:
    """Saves secret according to provider preference with keyring write failure fallback."""
    value = value.strip()
    target_secrets_path = (
        secrets_path if secrets_path is not None else default_secrets_path(profile_name)
    )

    if provider == "keyring":
        disabled = _keyring_disabled()
        if disabled and value and warn_fn is not None:
            warn_fn(
                "OS keyring access is disabled. This secret will be stored in "
                "plaintext in secrets.toml."
            )
        if SecretStore.set_secret(profile_name, key, value):
            # Verify read back
            read_back = SecretStore.get_secret(profile_name, key)
            if read_back == value:
                # Clear local file secret if present
                secrets = load_secrets(target_secrets_path)
                changed = False
                if key in secrets:
                    secrets.pop(key, None)
                    changed = True
                if key in _file_override_keys(secrets):
                    _unmark_file_override(secrets, key)
                    changed = True
                if changed:
                    save_secrets(secrets, target_secrets_path)
                return SecretSaveResult(ok=True, provider_used="keyring")

        # Keyring write failed or failed verification -> Fallback to file
        secrets = load_secrets(target_secrets_path)
        secrets[key] = value
        _mark_file_override(secrets, key)
        save_secrets(secrets, target_secrets_path)
        message = (
            "OS keyring access is disabled. Secret was saved to local secrets file instead."
            if disabled
            else "OS keyring is unavailable. Secret was saved to local secrets file instead."
        )
        return SecretSaveResult(
            ok=True,
            provider_used="config",
            message=message,
        )
    # provider == "config"
    secrets = load_secrets(target_secrets_path)
    secrets[key] = value
    _unmark_file_override(secrets, key)
    save_secrets(secrets, target_secrets_path)
    SecretStore.clear_secret(profile_name, key)
    return SecretSaveResult(ok=True, provider_used="config")


def get_api_key(config: AppConfig | None = None) -> str:
    """Resolves API key according to secret policy (backwards-compatible wrapper)."""
    provider = config.secrets_provider if config else "keyring"
    return get_secret_with_fallback(
        profile_name="default", key="api_key", provider=provider
    )


def clear_api_key(config: AppConfig | None = None) -> None:
    """Clears API key (backwards-compatible wrapper)."""
    SecretStore.clear_secret("default", "api_key")
    secrets_path = default_secrets_path("default")
    secrets = load_secrets(secrets_path)
    changed = False
    if "api_key" in secrets:
        secrets.pop("api_key", None)
        changed = True
    if "api_key" in _file_override_keys(secrets):
        _unmark_file_override(secrets, "api_key")
        changed = True
    if changed:
        save_secrets(secrets, secrets_path)


def set_api_key(value: str, config: AppConfig) -> SecretSaveResult:
    """Saves API key using configured secret provider (backwards-compatible wrapper)."""
    return save_secret_with_fallback(
        profile_name="default",
        key="api_key",
        value=value,
        provider=config.secrets_provider,
    )
