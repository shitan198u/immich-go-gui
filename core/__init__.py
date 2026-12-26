"""Core backend business logic for Immich-Go GUI.

This package contains data models, CLI schemas, configuration persistence,
binary management, and command building routines.

Exports are resolved lazily via PEP 562 ``__getattr__`` so importing a
lightweight helper from ``core`` does not eagerly import unrelated submodules
or heavy third-party libraries (e.g. ``requests``, ``keyring``, ``watchdog``).
"""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .activity_monitor import (
        ActivityMonitor,
        ActivityState,
        check_processes_running,
    )
    from .binary_manager import (
        BINARY_BASE_DIR,
        METADATA_PATH,
        RECOMMENDED_IMMICH_GO_VERSION,
        TESTED_IMMICH_GO_VERSION,
        TESTED_IMMICH_GO_VERSIONS,
        BinaryManager,
        clean_version,
        default_binary_base_dir,
        default_metadata_path,
        get_binary_path,
        get_version_support,
        is_sensitive_child_env_key,
        load_binary_metadata,
        parse_version_output,
        save_binary_metadata,
        scrub_sensitive_env,
        strip_sensitive_env_keys,
    )
    from .cli_contract import (
        CompatibilityReport,
        check_binary_help,
        check_fixtures,
    )
    from .cli_help import (
        help_name_for_tab,
        load_help_fixture,
        parse_help_flags,
    )
    from .cli_schema import (
        ARCHIVE_TABS,
        COMPATIBILITY_MATRIX,
        ENV_KEY_MAP,
        SECRET_FLAGS,
        SERVER_REQUIRED_TABS,
        SERVERLESS_TABS,
        TAB_ALLOWED_FLAGS,
        TAB_COMMANDS,
        TAB_KEYS,
        UPLOAD_TABS,
        assert_flag_allowed,
        flag_allowed_for_tab,
    )
    from .command_builder import (
        build_environment,
        build_plan_from_state,
        collect_paths,
        collect_safety_warnings,
        mask_command_for_display,
        validate_date_range,
        validate_state,
        validate_state_light,
    )
    from .config_manager import (
        DEFAULT_FLATPAK_APP_ID,
        SecretSaveResult,
        SecretStore,
        clear_api_key,
        default_config_dir,
        default_config_path,
        default_secrets_path,
        flatpak_app_id,
        get_api_key,
        get_config_load_warning,
        get_secret_with_fallback,
        is_flatpak,
        load_config,
        load_secrets,
        read_secrets_readonly,
        resolve_profile_name,
        save_config,
        save_secret_with_fallback,
        save_secrets,
        save_server_url,
        set_api_key,
    )
    from .flag_registry import (
        REGISTRY,
        FlagDef,
        Registry,
    )
    from .folder_runner import (
        RunnerState,
        count_pending_files,
        run_folder_upload,
    )
    from .folder_runner import (
        UploadResult as MonitorUploadResult,
    )
    from .folder_watcher import (
        DebounceFileQueue,
        FolderWatcher,
        WatchedFolder,
    )
    from .models import (
        AppConfig,
        BinaryStatus,
        CommandPlan,
        RunRecord,
        RunStatus,
        UpdateDecision,
        UpdateSeverity,
        ValidationResult,
        VersionSupport,
    )
    from .monitor_config import (
        ActivityConfig,
        ActivityPauseMethod,
        FolderFilter,
        MonitorConfig,
        MonitorConfigStore,
        NetworkPolicy,
    )
    from .monitor_state import (
        FolderUploadState,
        MonitorState,
        MonitorStateStore,
    )
    from .network import normalize_server_url
    from .network_awareness import (
        NetworkMonitor,
        NetworkStatus,
    )
    from .profile_manager import (
        ProfileInfo,
        active_profile_name,
        create_profile,
        delete_profile,
        duplicate_profile,
        ensure_default_profile,
        list_profiles,
        rename_profile,
        set_active_profile_name,
        validate_profile_name,
    )
    from .run_engine import (
        RunController,
        extract_secret_env_values,
        load_alacritty_pty,
        prepare_pty_environment,
        redact_secrets,
    )
    from .run_history import (
        clear_run_history,
        delete_run_record,
        load_run_history,
        read_run_log,
        reconcile_interrupted_runs,
        save_run_log,
        upsert_run_record,
    )
    from .version import __version__, get_app_version, is_development_build


_EXPORT_MAP: dict[str, tuple[str, str]] = {
    # activity_monitor
    "ActivityMonitor": (".activity_monitor", "ActivityMonitor"),
    "ActivityState": (".activity_monitor", "ActivityState"),
    "check_processes_running": (".activity_monitor", "check_processes_running"),
    # binary_manager
    "BINARY_BASE_DIR": (".binary_manager", "BINARY_BASE_DIR"),
    "METADATA_PATH": (".binary_manager", "METADATA_PATH"),
    "RECOMMENDED_IMMICH_GO_VERSION": (
        ".binary_manager",
        "RECOMMENDED_IMMICH_GO_VERSION",
    ),
    "TESTED_IMMICH_GO_VERSION": (".binary_manager", "TESTED_IMMICH_GO_VERSION"),
    "TESTED_IMMICH_GO_VERSIONS": (".binary_manager", "TESTED_IMMICH_GO_VERSIONS"),
    "BinaryManager": (".binary_manager", "BinaryManager"),
    "clean_version": (".binary_manager", "clean_version"),
    "default_binary_base_dir": (".binary_manager", "default_binary_base_dir"),
    "default_metadata_path": (".binary_manager", "default_metadata_path"),
    "get_binary_path": (".binary_manager", "get_binary_path"),
    "get_version_support": (".binary_manager", "get_version_support"),
    "is_sensitive_child_env_key": (".binary_manager", "is_sensitive_child_env_key"),
    "load_binary_metadata": (".binary_manager", "load_binary_metadata"),
    "parse_version_output": (".binary_manager", "parse_version_output"),
    "save_binary_metadata": (".binary_manager", "save_binary_metadata"),
    "scrub_sensitive_env": (".binary_manager", "scrub_sensitive_env"),
    "strip_sensitive_env_keys": (".binary_manager", "strip_sensitive_env_keys"),
    # cli_contract
    "CompatibilityReport": (".cli_contract", "CompatibilityReport"),
    "check_binary_help": (".cli_contract", "check_binary_help"),
    "check_fixtures": (".cli_contract", "check_fixtures"),
    # cli_help
    "help_name_for_tab": (".cli_help", "help_name_for_tab"),
    "load_help_fixture": (".cli_help", "load_help_fixture"),
    "parse_help_flags": (".cli_help", "parse_help_flags"),
    # cli_schema
    "ARCHIVE_TABS": (".cli_schema", "ARCHIVE_TABS"),
    "COMPATIBILITY_MATRIX": (".cli_schema", "COMPATIBILITY_MATRIX"),
    "ENV_KEY_MAP": (".cli_schema", "ENV_KEY_MAP"),
    "SECRET_FLAGS": (".cli_schema", "SECRET_FLAGS"),
    "SERVER_REQUIRED_TABS": (".cli_schema", "SERVER_REQUIRED_TABS"),
    "SERVERLESS_TABS": (".cli_schema", "SERVERLESS_TABS"),
    "TAB_ALLOWED_FLAGS": (".cli_schema", "TAB_ALLOWED_FLAGS"),
    "TAB_COMMANDS": (".cli_schema", "TAB_COMMANDS"),
    "TAB_KEYS": (".cli_schema", "TAB_KEYS"),
    "UPLOAD_TABS": (".cli_schema", "UPLOAD_TABS"),
    "assert_flag_allowed": (".cli_schema", "assert_flag_allowed"),
    "flag_allowed_for_tab": (".cli_schema", "flag_allowed_for_tab"),
    # command_builder
    "build_environment": (".command_builder", "build_environment"),
    "build_plan_from_state": (".command_builder", "build_plan_from_state"),
    "collect_paths": (".command_builder", "collect_paths"),
    "collect_safety_warnings": (".command_builder", "collect_safety_warnings"),
    "mask_command_for_display": (".command_builder", "mask_command_for_display"),
    "validate_date_range": (".command_builder", "validate_date_range"),
    "validate_state": (".command_builder", "validate_state"),
    "validate_state_light": (".command_builder", "validate_state_light"),
    # config_manager
    "SecretSaveResult": (".config_manager", "SecretSaveResult"),
    "SecretStore": (".config_manager", "SecretStore"),
    "clear_api_key": (".config_manager", "clear_api_key"),
    "DEFAULT_FLATPAK_APP_ID": (".config_manager", "DEFAULT_FLATPAK_APP_ID"),
    "default_config_dir": (".config_manager", "default_config_dir"),
    "default_config_path": (".config_manager", "default_config_path"),
    "default_secrets_path": (".config_manager", "default_secrets_path"),
    "flatpak_app_id": (".config_manager", "flatpak_app_id"),
    "get_api_key": (".config_manager", "get_api_key"),
    "get_config_load_warning": (".config_manager", "get_config_load_warning"),
    "get_secret_with_fallback": (".config_manager", "get_secret_with_fallback"),
    "is_flatpak": (".config_manager", "is_flatpak"),
    "load_config": (".config_manager", "load_config"),
    "load_secrets": (".config_manager", "load_secrets"),
    "read_secrets_readonly": (".config_manager", "read_secrets_readonly"),
    "resolve_profile_name": (".config_manager", "resolve_profile_name"),
    "save_config": (".config_manager", "save_config"),
    "save_secret_with_fallback": (".config_manager", "save_secret_with_fallback"),
    "save_secrets": (".config_manager", "save_secrets"),
    "save_server_url": (".config_manager", "save_server_url"),
    "set_api_key": (".config_manager", "set_api_key"),
    # flag_registry
    "REGISTRY": (".flag_registry", "REGISTRY"),
    "FlagDef": (".flag_registry", "FlagDef"),
    "Registry": (".flag_registry", "Registry"),
    # folder_runner
    "RunnerState": (".folder_runner", "RunnerState"),
    "count_pending_files": (".folder_runner", "count_pending_files"),
    "run_folder_upload": (".folder_runner", "run_folder_upload"),
    "MonitorUploadResult": (".folder_runner", "UploadResult"),
    # folder_watcher
    "DebounceFileQueue": (".folder_watcher", "DebounceFileQueue"),
    "FolderWatcher": (".folder_watcher", "FolderWatcher"),
    "WatchedFolder": (".folder_watcher", "WatchedFolder"),
    # models
    "AppConfig": (".models", "AppConfig"),
    "BinaryStatus": (".models", "BinaryStatus"),
    "CommandPlan": (".models", "CommandPlan"),
    "RunRecord": (".models", "RunRecord"),
    "RunStatus": (".models", "RunStatus"),
    "UpdateDecision": (".models", "UpdateDecision"),
    "UpdateSeverity": (".models", "UpdateSeverity"),
    "ValidationResult": (".models", "ValidationResult"),
    "VersionSupport": (".models", "VersionSupport"),
    # monitor_config
    "ActivityConfig": (".monitor_config", "ActivityConfig"),
    "ActivityPauseMethod": (".monitor_config", "ActivityPauseMethod"),
    "FolderFilter": (".monitor_config", "FolderFilter"),
    "MonitorConfig": (".monitor_config", "MonitorConfig"),
    "MonitorConfigStore": (".monitor_config", "MonitorConfigStore"),
    "NetworkPolicy": (".monitor_config", "NetworkPolicy"),
    # monitor_state
    "FolderUploadState": (".monitor_state", "FolderUploadState"),
    "MonitorState": (".monitor_state", "MonitorState"),
    "MonitorStateStore": (".monitor_state", "MonitorStateStore"),
    # network
    "normalize_server_url": (".network", "normalize_server_url"),
    # network_awareness
    "NetworkMonitor": (".network_awareness", "NetworkMonitor"),
    "NetworkStatus": (".network_awareness", "NetworkStatus"),
    # profile_manager
    "ProfileInfo": (".profile_manager", "ProfileInfo"),
    "active_profile_name": (".profile_manager", "active_profile_name"),
    "create_profile": (".profile_manager", "create_profile"),
    "delete_profile": (".profile_manager", "delete_profile"),
    "duplicate_profile": (".profile_manager", "duplicate_profile"),
    "ensure_default_profile": (".profile_manager", "ensure_default_profile"),
    "list_profiles": (".profile_manager", "list_profiles"),
    "rename_profile": (".profile_manager", "rename_profile"),
    "set_active_profile_name": (".profile_manager", "set_active_profile_name"),
    "validate_profile_name": (".profile_manager", "validate_profile_name"),
    # run_engine & run_history
    "RunController": (".run_engine", "RunController"),
    "extract_secret_env_values": (".run_engine", "extract_secret_env_values"),
    "load_alacritty_pty": (".run_engine", "load_alacritty_pty"),
    "prepare_pty_environment": (".run_engine", "prepare_pty_environment"),
    "redact_secrets": (".run_engine", "redact_secrets"),
    "clear_run_history": (".run_history", "clear_run_history"),
    "delete_run_record": (".run_history", "delete_run_record"),
    "load_run_history": (".run_history", "load_run_history"),
    "read_run_log": (".run_history", "read_run_log"),
    "reconcile_interrupted_runs": (".run_history", "reconcile_interrupted_runs"),
    "save_run_log": (".run_history", "save_run_log"),
    "upsert_run_record": (".run_history", "upsert_run_record"),
    # version
    "__version__": (".version", "__version__"),
    "get_app_version": (".version", "get_app_version"),
    "is_development_build": (".version", "is_development_build"),
}

__all__ = [
    "ARCHIVE_TABS",
    "BINARY_BASE_DIR",
    "COMPATIBILITY_MATRIX",
    "DEFAULT_FLATPAK_APP_ID",
    "ENV_KEY_MAP",
    "METADATA_PATH",
    "RECOMMENDED_IMMICH_GO_VERSION",
    "REGISTRY",
    "SECRET_FLAGS",
    "SERVERLESS_TABS",
    "SERVER_REQUIRED_TABS",
    "TAB_ALLOWED_FLAGS",
    "TAB_COMMANDS",
    "TAB_KEYS",
    "TESTED_IMMICH_GO_VERSION",
    "TESTED_IMMICH_GO_VERSIONS",
    "UPLOAD_TABS",
    "ActivityConfig",
    "ActivityMonitor",
    "ActivityPauseMethod",
    "ActivityState",
    "AppConfig",
    "BinaryManager",
    "BinaryStatus",
    "CommandPlan",
    "CompatibilityReport",
    "DebounceFileQueue",
    "FlagDef",
    "FolderFilter",
    "FolderUploadState",
    "FolderWatcher",
    "MonitorConfig",
    "MonitorConfigStore",
    "MonitorState",
    "MonitorStateStore",
    "MonitorUploadResult",
    "NetworkMonitor",
    "NetworkPolicy",
    "NetworkStatus",
    "ProfileInfo",
    "Registry",
    "RunController",
    "RunRecord",
    "RunStatus",
    "RunnerState",
    "SecretSaveResult",
    "SecretStore",
    "UpdateDecision",
    "UpdateSeverity",
    "ValidationResult",
    "VersionSupport",
    "WatchedFolder",
    "__version__",
    "active_profile_name",
    "assert_flag_allowed",
    "build_environment",
    "build_plan_from_state",
    "check_binary_help",
    "check_fixtures",
    "check_processes_running",
    "clean_version",
    "clear_api_key",
    "clear_run_history",
    "collect_paths",
    "collect_safety_warnings",
    "count_pending_files",
    "create_profile",
    "default_binary_base_dir",
    "default_config_dir",
    "default_config_path",
    "default_metadata_path",
    "default_secrets_path",
    "delete_profile",
    "delete_run_record",
    "duplicate_profile",
    "ensure_default_profile",
    "extract_secret_env_values",
    "flag_allowed_for_tab",
    "flatpak_app_id",
    "get_api_key",
    "get_app_version",
    "get_binary_path",
    "get_config_load_warning",
    "get_secret_with_fallback",
    "get_version_support",
    "help_name_for_tab",
    "is_development_build",
    "is_flatpak",
    "is_sensitive_child_env_key",
    "list_profiles",
    "load_alacritty_pty",
    "load_binary_metadata",
    "load_config",
    "load_help_fixture",
    "load_run_history",
    "load_secrets",
    "mask_command_for_display",
    "normalize_server_url",
    "parse_help_flags",
    "parse_version_output",
    "prepare_pty_environment",
    "read_run_log",
    "read_secrets_readonly",
    "reconcile_interrupted_runs",
    "redact_secrets",
    "rename_profile",
    "resolve_profile_name",
    "run_folder_upload",
    "save_binary_metadata",
    "save_config",
    "save_run_log",
    "save_secret_with_fallback",
    "save_secrets",
    "save_server_url",
    "scrub_sensitive_env",
    "set_active_profile_name",
    "set_api_key",
    "strip_sensitive_env_keys",
    "upsert_run_record",
    "validate_date_range",
    "validate_profile_name",
    "validate_state",
    "validate_state_light",
]


def __getattr__(name: str):
    target = _EXPORT_MAP.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    mod_name, attr_name = target
    module = import_module(mod_name, __name__)
    value = getattr(module, attr_name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
