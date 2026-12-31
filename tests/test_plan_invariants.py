"""CLI invariant guardrails: behavior that must *always* remain true regardless
of implementation changes an AI agent might make.

These verify structural properties of every ``CommandPlan`` produced by
``build_plan_from_state``: correct command prefix, single dry-run emission,
from-dry-run scoping, and absolute path positionals.
"""

import os

import pytest

from core.cli_schema import TAB_COMMANDS
from core.command_builder import build_plan_from_state, collect_paths
from core.flag_registry import REGISTRY
from tests.factories import IMMICH_SOURCE_TABS
from tests.factories import make_config_state as _config_state
from tests.factories import make_tab_state as _tab_state


@pytest.mark.parametrize("tab_key", sorted(REGISTRY.tabs))
def test_plan_starts_with_tab_command(tab_key, tmp_path):
    """Every plan must begin with the registered subcommand prefix."""
    plan = build_plan_from_state(
        tab_key=tab_key,
        config_state=_config_state(),
        tab_state=_tab_state(tab_key, tmp_path),
        binary_path="./immich-go",
        base_env={},
    )
    assert not plan.errors, plan.errors
    expected = TAB_COMMANDS[tab_key]
    assert plan.argv[: len(expected)] == expected, (
        f"{tab_key}: expected prefix {expected}, got {plan.argv}"
    )


@pytest.mark.parametrize("tab_key", sorted(REGISTRY.tabs))
def test_plan_argv_excludes_binary_path(tab_key, tmp_path):
    """argv must contain only the subcommand + flags + positionals.

    The binary path is prepended only in display_argv, never in the argv that
    is passed to the embedded PTY run controller (which receives the binary separately).
    """
    plan = build_plan_from_state(
        tab_key=tab_key,
        config_state=_config_state(),
        tab_state=_tab_state(tab_key, tmp_path),
        binary_path="./immich-go",
        base_env={},
    )
    assert plan.argv[0] != "./immich-go", (
        f"{tab_key}: binary path leaked into argv: {plan.argv}"
    )


def test_dry_run_emitted_once_when_enabled(tmp_path):
    plan = build_plan_from_state(
        tab_key="upload-folder",
        config_state=_config_state(),
        tab_state={"path": str(tmp_path / "src")},
        binary_path="./immich-go",
        dry_run=True,
        base_env={},
    )
    dry = [a for a in plan.argv if a == "--dry-run" or a.startswith("--dry-run=")]
    assert len(dry) == 1, f"Expected one --dry-run, got {dry}"


def test_dry_run_not_emitted_when_disabled(tmp_path):
    plan = build_plan_from_state(
        tab_key="upload-folder",
        config_state=_config_state(),
        tab_state={"path": str(tmp_path / "src")},
        binary_path="./immich-go",
        dry_run=False,
        base_env={},
    )
    assert not any(a == "--dry-run" or a.startswith("--dry-run=") for a in plan.argv)


@pytest.mark.parametrize("tab_key", sorted(REGISTRY.tabs))
def test_from_dry_run_scoped_to_immich_source_tabs(tab_key, tmp_path):
    """--from-dry-run may only appear for upload-immich/archive-immich."""
    plan = build_plan_from_state(
        tab_key=tab_key,
        config_state=_config_state(),
        tab_state=_tab_state(tab_key, tmp_path),
        binary_path="./immich-go",
        dry_run=True,
        base_env={},
    )
    has = any(a == "--from-dry-run" for a in plan.argv)
    if tab_key in IMMICH_SOURCE_TABS:
        assert has, f"{tab_key} should emit --from-dry-run with dry_run"
    else:
        assert not has, f"{tab_key} must not emit --from-dry-run: {plan.argv}"


def test_unknown_tab_produces_error():
    plan = build_plan_from_state(
        tab_key="does-not-exist",
        config_state={},
        tab_state={},
        binary_path="./immich-go",
        base_env={},
    )
    assert plan.errors, "Unknown tab should produce a plan error"


def test_collect_paths_returns_absolute_paths():
    """Path positionals must always be absolute (glob-expanded + abspath)."""
    result = collect_paths("nonexistent_alpha\nnonexistent_beta")
    assert len(result) == 2
    assert all(os.path.isabs(p) for p in result)


def test_collect_paths_expands_tilde_to_absolute():
    result = collect_paths("~/nonexistent_home_path")
    assert len(result) == 1
    assert os.path.isabs(result[0])
    assert "~" not in result[0]


@pytest.mark.parametrize("tab_key", sorted(REGISTRY.tabs))
def test_validate_state_and_light_agree_on_errors(tab_key):
    """Full and lightweight validators produce identical errors on empty state."""
    from core.command_builder import validate_state, validate_state_light

    full = validate_state(tab_key, {}, {})
    light = validate_state_light(tab_key, {}, {})
    assert full.errors == light.errors
    assert full.field_errors == light.field_errors


def test_upload_immich_normalizes_source_url_before_validation():
    """Scheme-less source URLs must normalize before validation; malformed URLs fail."""
    from core.command_builder import validate_state, validate_state_light

    cfg = {"server": "https://dest.example", "api_key": "dest-key"}
    for validator in (validate_state, validate_state_light):
        normalized_res = validator(
            "upload-immich",
            cfg,
            {"from-server": "photos.example.com:2283", "from-api-key": "src-key"},
        )
        assert normalized_res.is_valid
        assert normalized_res.errors == []

        invalid_res = validator(
            "upload-immich",
            cfg,
            {"from-server": "http://host name", "from-api-key": "src-key"},
        )
        assert not invalid_res.is_valid
        assert invalid_res.errors

        bad_scheme_res = validator(
            "upload-immich",
            cfg,
            {"from-server": "ftp://src.example:2283", "from-api-key": "src-key"},
        )
        assert not bad_scheme_res.is_valid
        assert bad_scheme_res.errors
