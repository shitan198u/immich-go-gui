# core/flag_registry.py
"""Unified flag registry loaded from flags.toml.

Replaces the hand-maintained TAB_ALLOWED_FLAGS, ADVANCED_FLAGS,
ENV_KEY_MAP, TAB_COMMANDS, UPLOAD_TABS, ARCHIVE_TABS,
SERVER_REQUIRED_TABS, SERVERLESS_TABS.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

_FLAGS_TOML = Path(__file__).resolve().parent / "flags.toml"
_CACHE_FORMAT_VERSION = 1

AdvancedFlagKind = Literal[
    "bool",
    "text",
    "enum",
    "int",
    "duration_minutes",
    "extensions",
    "csv_repeat",
    "lines_repeat",
    "date_range",
    "path",
    "paths",
]

FlagMode = Literal["simple", "advanced"]


@dataclass(frozen=True)
class FlagDef:
    """One flag entry from flags.toml."""

    key: str
    flag: str  # CLI name without --; "" for positional
    label: str
    kind: AdvancedFlagKind
    mode: FlagMode = "advanced"
    default: Any = None
    options: tuple[str, ...] = ()
    placeholder: str = ""
    hint: str = ""
    secret_env: str | None = None
    allow_empty: bool = True
    hidden: bool = False
    min_val: int | None = None
    max_val: int | None = None
    warn_values: dict[Any, str] = field(default_factory=dict)


@dataclass(frozen=True)
class TabDef:
    key: str
    command: tuple[str, ...]
    section: str  # "upload" | "archive" | "stack"
    server_required: bool
    serverless: bool


@dataclass(frozen=True)
class Registry:
    tabs: dict[str, TabDef]
    flags: dict[str, tuple[FlagDef, ...]]
    secrets: dict[str, dict[str, str]]
    _tab_keys: list[str] = field(init=False, repr=False, compare=False)
    _upload_tabs: set[str] = field(init=False, repr=False, compare=False)
    _archive_tabs: set[str] = field(init=False, repr=False, compare=False)
    _server_required_tabs: set[str] = field(init=False, repr=False, compare=False)
    _serverless_tabs: set[str] = field(init=False, repr=False, compare=False)
    _tab_commands: dict[str, list[str]] = field(init=False, repr=False, compare=False)
    _allowed_flags: dict[str, frozenset[str]] = field(
        init=False, repr=False, compare=False
    )
    _advanced_defs: dict[str, tuple[FlagDef, ...]] = field(
        init=False, repr=False, compare=False
    )
    _simple_keys: dict[str, set[str]] = field(init=False, repr=False, compare=False)
    _advanced_keys: dict[str, set[str]] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "_tab_keys", ["config", *self.tabs.keys()])
        object.__setattr__(
            self,
            "_upload_tabs",
            {k for k, t in self.tabs.items() if t.section == "upload"},
        )
        object.__setattr__(
            self,
            "_archive_tabs",
            {k for k, t in self.tabs.items() if t.section == "archive"},
        )
        object.__setattr__(
            self,
            "_server_required_tabs",
            {k for k, t in self.tabs.items() if t.server_required},
        )
        object.__setattr__(
            self,
            "_serverless_tabs",
            {k for k, t in self.tabs.items() if t.serverless},
        )
        object.__setattr__(
            self, "_tab_commands", {k: list(t.command) for k, t in self.tabs.items()}
        )
        allowed: dict[str, frozenset[str]] = {}
        adv_defs: dict[str, tuple[FlagDef, ...]] = {}
        simple: dict[str, set[str]] = {}
        adv_keys: dict[str, set[str]] = {}
        for tab_key, defs in self.flags.items():
            allowed[tab_key] = frozenset(d.flag for d in defs if d.flag)
            adv_defs[tab_key] = tuple(
                d for d in defs if d.mode == "advanced" and not d.hidden
            )
            simple[tab_key] = {d.key for d in defs if d.mode == "simple"}
            adv_keys[tab_key] = {
                d.key for d in defs if d.mode == "advanced" and not d.hidden
            }
        object.__setattr__(self, "_allowed_flags", allowed)
        object.__setattr__(self, "_advanced_defs", adv_defs)
        object.__setattr__(self, "_simple_keys", simple)
        object.__setattr__(self, "_advanced_keys", adv_keys)

    # ── Derived sets (match old cli_schema.py exports) ─────────
    @property
    def tab_keys(self) -> list[str]:
        return list(self._tab_keys)

    @property
    def upload_tabs(self) -> set[str]:
        return set(self._upload_tabs)

    @property
    def archive_tabs(self) -> set[str]:
        return set(self._archive_tabs)

    @property
    def server_required_tabs(self) -> set[str]:
        return set(self._server_required_tabs)

    @property
    def serverless_tabs(self) -> set[str]:
        return set(self._serverless_tabs)

    @property
    def tab_commands(self) -> dict[str, list[str]]:
        return {k: list(v) for k, v in self._tab_commands.items()}

    @property
    def env_key_map(self) -> dict[str, dict[str, str]]:
        return dict(self.secrets)

    def allowed_flags(self, tab_key: str) -> frozenset[str]:
        """All CLI flag names allowed for a tab (replaces TAB_ALLOWED_FLAGS)."""
        return self._allowed_flags.get(tab_key, frozenset())

    def advanced_defs(self, tab_key: str) -> tuple[FlagDef, ...]:
        """Flags that appear in the advanced card."""
        return self._advanced_defs.get(tab_key, ())

    def simple_keys(self, tab_key: str) -> set[str]:
        """Keys that have simple-mode widgets."""
        return set(self._simple_keys.get(tab_key, ()))

    def advanced_keys(self, tab_key: str) -> set[str]:
        """Keys that are advanced-only (mode advanced), excluding hidden structural flags."""
        return set(self._advanced_keys.get(tab_key, ()))

    def flag_allowed(self, tab_key: str, flag_name: str) -> bool:
        return flag_name.lstrip("-") in self._allowed_flags.get(tab_key, frozenset())


def _default_flag_cache_path(toml_path: Path) -> Path:
    cfg_env = os.environ.get("IMMICH_GO_GUI_CONFIG", "").strip()
    if cfg_env:
        base = Path(cfg_env).expanduser().parent / "cache"
    elif sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        base = Path(local) / "ImmichGoGUI" / "Cache"
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Caches" / "ImmichGoGUI"
    else:
        xdg = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
        base = Path(xdg) / "immich-go-gui"
    digest = hashlib.sha256(str(toml_path).encode("utf-8")).hexdigest()[:12]
    return base / f"flags_registry_v{_CACHE_FORMAT_VERSION}_{digest}.json"


def _is_trusted_cache_path(cache_path: Path, *, expect_file: bool) -> bool:
    """Verify cache directory and optional cache file are private to current user."""
    if not hasattr(os, "getuid"):
        return True
    uid = os.getuid()
    targets = (cache_path.parent, cache_path) if expect_file else (cache_path.parent,)
    for target in targets:
        try:
            st = os.lstat(target)
        except OSError:
            return False
        if stat.S_ISLNK(st.st_mode):
            return False
        expected_dir = target == cache_path.parent
        if expected_dir and not stat.S_ISDIR(st.st_mode):
            return False
        if not expected_dir and not stat.S_ISREG(st.st_mode):
            return False
        if st.st_uid != uid or (st.st_mode & 0o022) != 0:
            return False
    return True


def _registry_from_payload(payload: dict[str, Any]) -> Registry:
    tabs_raw = payload["tabs"]
    flags_raw = payload["flags"]
    secrets_raw = payload["secrets"]
    if not (
        isinstance(tabs_raw, dict)
        and isinstance(flags_raw, dict)
        and isinstance(secrets_raw, dict)
    ):
        raise TypeError("Registry cache sections must be mappings")

    tabs: dict[str, TabDef] = {}
    for key, t in tabs_raw.items():
        tabs[key] = TabDef(
            key=key,
            command=tuple(t["command"]),
            section=t["section"],
            server_required=bool(t["server_required"]),
            serverless=bool(t["serverless"]),
        )

    flags: dict[str, tuple[FlagDef, ...]] = {}
    for tab_key, entries in flags_raw.items():
        flags[tab_key] = tuple(
            FlagDef(
                key=e["key"],
                flag=e["flag"],
                label=e["label"],
                kind=e["kind"],
                mode=e["mode"],
                default=e["default"],
                options=tuple(e["options"]),
                placeholder=e["placeholder"],
                hint=e["hint"],
                secret_env=e["secret_env"],
                allow_empty=bool(e["allow_empty"]),
                hidden=bool(e["hidden"]),
                min_val=e["min_val"],
                max_val=e["max_val"],
                warn_values={k: v for k, v in e["warn_values"]},
            )
            for e in entries
        )

    return Registry(tabs=tabs, flags=flags, secrets=secrets_raw)


def _registry_to_payload(
    registry: Registry,
    path: Path,
    mtime_ns: int,
    size: int,
    toml_sha256: str,
) -> dict[str, Any]:
    return {
        "version": _CACHE_FORMAT_VERSION,
        "source": str(path),
        "mtime_ns": mtime_ns,
        "size": size,
        "toml_sha256": toml_sha256,
        "tabs": {
            key: {
                "command": list(t.command),
                "section": t.section,
                "server_required": t.server_required,
                "serverless": t.serverless,
            }
            for key, t in registry.tabs.items()
        },
        "flags": {
            tab_key: [
                {
                    "key": d.key,
                    "flag": d.flag,
                    "label": d.label,
                    "kind": d.kind,
                    "mode": d.mode,
                    "default": d.default,
                    "options": list(d.options),
                    "placeholder": d.placeholder,
                    "hint": d.hint,
                    "secret_env": d.secret_env,
                    "allow_empty": d.allow_empty,
                    "hidden": d.hidden,
                    "min_val": d.min_val,
                    "max_val": d.max_val,
                    "warn_values": [[k, v] for k, v in d.warn_values.items()],
                }
                for d in defs
            ]
            for tab_key, defs in registry.flags.items()
        },
        "secrets": registry.secrets,
    }


def _try_load_cached_registry(
    path: Path, mtime_ns: int, size: int, cache_path: Path
) -> Registry | None:
    if not _is_trusted_cache_path(cache_path, expect_file=True):
        return None
    try:
        flags_open = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(cache_path, flags_open)
        with os.fdopen(fd, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    if (
        raw.get("version") != _CACHE_FORMAT_VERSION
        or raw.get("source") != str(path)
        or raw.get("mtime_ns") != mtime_ns
        or raw.get("size") != size
        or not isinstance(raw.get("toml_sha256"), str)
    ):
        return None
    try:
        toml_sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None
    if raw.get("toml_sha256") != toml_sha256:
        return None
    try:
        return _registry_from_payload(raw)
    except (AttributeError, KeyError, TypeError, ValueError):
        return None


def _write_cached_registry(
    registry: Registry,
    path: Path,
    mtime_ns: int,
    size: int,
    toml_sha256: str,
    cache_path: Path,
) -> None:
    tmp_path: Path | None = None
    try:
        cache_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not _is_trusted_cache_path(cache_path, expect_file=False):
            return
        payload = json.dumps(
            _registry_to_payload(registry, path, mtime_ns, size, toml_sha256),
            separators=(",", ":"),
        )
        fd, tmp_name = tempfile.mkstemp(
            dir=cache_path.parent,
            prefix=f".{cache_path.name}.",
            suffix=".tmp",
        )
        tmp_path = Path(tmp_name)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(payload)
        os.replace(tmp_path, cache_path)
    except OSError:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass


def _load_registry(
    path: Path = _FLAGS_TOML, *, cache_path: Path | None = None
) -> Registry:
    try:
        st = path.stat()
        mtime_ns, size = st.st_mtime_ns, st.st_size
    except OSError:
        mtime_ns, size = None, None

    resolved_cache = (
        cache_path if cache_path is not None else _default_flag_cache_path(path)
    )
    if mtime_ns is not None and size is not None:
        cached = _try_load_cached_registry(path, mtime_ns, size, resolved_cache)
        if cached is not None:
            return cached

    import tomllib

    with path.open("rb") as f:
        raw = tomllib.load(f)
    toml_sha256 = hashlib.sha256(path.read_bytes()).hexdigest()

    tabs: dict[str, TabDef] = {}
    for key, meta in raw.get("tabs", {}).items():
        tabs[key] = TabDef(
            key=key,
            command=tuple(meta["command"]),
            section=meta["section"],
            server_required=meta.get("server_required", False),
            serverless=meta.get("serverless", False),
        )

    flags: dict[str, tuple[FlagDef, ...]] = {}
    for tab_key, entries in raw.get("flags", {}).items():
        defs = []
        for e in entries:
            wv_raw = e.get("warn_values", {})
            warn_values = {}
            for k, v in wv_raw.items():
                if isinstance(k, bool):
                    warn_values[k] = v
                elif isinstance(k, str) and k.lower() == "true":
                    warn_values[True] = v
                elif isinstance(k, str) and k.lower() == "false":
                    warn_values[False] = v
                else:
                    warn_values[k] = v

            defs.append(
                FlagDef(
                    key=e["key"],
                    flag=e.get("flag", ""),
                    label=e.get("label", ""),
                    kind=e.get("kind", "text"),
                    mode=e.get("mode", "advanced"),
                    default=e.get("default"),
                    options=tuple(e.get("options", ())),
                    placeholder=e.get("placeholder", ""),
                    hint=e.get("hint", ""),
                    secret_env=e.get("secret_env"),
                    allow_empty=e.get("allow_empty", True),
                    hidden=bool(e.get("hidden", False)),
                    min_val=e.get("min"),
                    max_val=e.get("max"),
                    warn_values=warn_values,
                )
            )
        flags[tab_key] = tuple(defs)

    secrets = raw.get("secrets", {})
    registry = Registry(tabs=tabs, flags=flags, secrets=secrets)
    if mtime_ns is not None and size is not None:
        _write_cached_registry(
            registry, path, mtime_ns, size, toml_sha256, resolved_cache
        )
    return registry


# Module-level singleton — loaded once at import.
REGISTRY = _load_registry()
