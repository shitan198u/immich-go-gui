"""Tests for scripts/ci_gate.py CI path gating."""

from pathlib import Path

import pytest

from scripts.ci_gate import (
    GateDecision,
    classify_changes,
    lockfile_runtime_changed,
    main,
    pyproject_runtime_changed,
)

BASE_LOCK = """
version = 1

[[package]]
name = "immich-go-gui"
version = "1.0.0"
source = { virtual = "." }
dependencies = [
    { name = "requests" },
]

[package.dev-dependencies]
dev = [
    { name = "ruff" },
    { name = "pytest-xdist" },
]

[[package]]
name = "requests"
version = "2.33.0"
dependencies = [
    { name = "urllib3" },
]

[[package]]
name = "urllib3"
version = "2.8.0"

[[package]]
name = "ruff"
version = "0.17.6"

[[package]]
name = "pytest-xdist"
version = "3.8.0"
"""

BASE_PYPROJECT = """
[project]
name = "immich-go-gui"
version = "1.6.0"
dependencies = ["urllib3>=2.7.0"]

[dependency-groups]
dev = ["ruff>=0.9.0", "pytest>=9.1.1"]

[tool.ruff.lint]
select = ["E", "F"]
"""


def test_pyproject_dev_config_change_does_not_trigger_runtime_smoke():
    new_pyproject = BASE_PYPROJECT.replace('select = ["E", "F"]', 'select = ["E"]')
    assert not pyproject_runtime_changed(BASE_PYPROJECT, new_pyproject)


def test_pyproject_runtime_dependency_change_is_detected():
    new_pyproject = BASE_PYPROJECT.replace("urllib3>=2.7.0", "urllib3>=2.9.0")
    assert pyproject_runtime_changed(BASE_PYPROJECT, new_pyproject)


def test_pyproject_invalid_toml_is_conservative():
    assert pyproject_runtime_changed(BASE_PYPROJECT, "not = [toml")


def test_lockfile_dev_only_bump_does_not_trigger_runtime_smoke():
    new_lock = BASE_LOCK.replace('version = "0.17.6"', 'version = "0.17.7"')
    assert not lockfile_runtime_changed(BASE_LOCK, new_lock)


def test_lockfile_transitive_runtime_bump_is_detected():
    new_lock = BASE_LOCK.replace('version = "2.8.0"', 'version = "2.8.1"')
    assert lockfile_runtime_changed(BASE_LOCK, new_lock)


def test_lockfile_invalid_toml_is_conservative():
    assert lockfile_runtime_changed(BASE_LOCK, "not = [toml")


def test_docs_only_runs_only_docs_check():
    d = classify_changes(["docs/user-guide/guide.md", "mkdocs.yml"])
    assert d.run_docs
    assert d.is_doc_only
    assert not d.run_tests
    assert not d.run_quality
    assert not d.run_security
    assert not d.smoke_linux
    assert not d.smoke_windows
    assert not d.smoke_macos


def test_root_markdown_and_meta_files_skip_all_checks():
    d = classify_changes(
        ["README.md", "LICENSE", ".gitignore", ".vscode/settings.json"]
    )
    assert d == GateDecision(is_doc_only=True)


def test_sync_tracked_docs_run_docs_and_quality():
    d = classify_changes(["docs/developer-guide/testing.md"])
    assert d.run_docs
    assert d.run_quality
    assert d.is_doc_only
    assert not d.run_tests
    assert not d.smoke_linux


def test_core_change_runs_tests_quality_and_all_smokes():
    d = classify_changes(["core/version.py"])
    assert d.run_tests
    assert d.run_quality
    assert d.smoke_linux
    assert d.smoke_windows
    assert d.smoke_macos
    assert not d.run_security
    assert not d.run_docs
    assert not d.is_doc_only


def test_test_only_change_runs_tests_but_no_smoke():
    d = classify_changes(["tests/test_ci_gate.py"])
    assert d.run_tests
    assert d.run_quality
    assert not d.smoke_linux
    assert not d.smoke_windows
    assert not d.smoke_macos


def test_ci_workflow_only_change_runs_quality_only():
    d = classify_changes([".github/workflows/pr-fast-feedback.yml"])
    assert d.run_quality
    assert not d.run_tests
    assert not d.smoke_linux
    assert not d.smoke_windows
    assert not d.smoke_macos


def test_packaging_changes_trigger_only_matching_platform_smoke():
    linux = classify_changes(["packaging/linux/nfpm.yaml"])
    assert linux.run_tests
    assert linux.run_quality
    assert linux.smoke_linux
    assert not linux.smoke_windows
    assert not linux.smoke_macos

    windows = classify_changes(["packaging/windows/installer.iss"])
    assert windows.smoke_windows
    assert not windows.smoke_linux
    assert not windows.smoke_macos


def test_packaging_verification_scripts_trigger_linux_smoke_only():
    d = classify_changes(["scripts/verify_packaged_linux.sh"])
    assert d.run_tests
    assert d.run_quality
    assert d.smoke_linux
    assert not d.smoke_windows
    assert not d.smoke_macos


def test_non_packaging_script_does_not_trigger_smoke():
    d = classify_changes(["scripts/bundle_codebase.py"])
    assert d.run_tests
    assert d.run_quality
    assert not d.smoke_linux


def test_root_packaged_icons_trigger_all_smokes():
    d = classify_changes(["immich-go-gui.ico"])
    assert d.run_tests
    assert d.smoke_linux
    assert d.smoke_windows
    assert d.smoke_macos


def test_release_workflow_change_triggers_smoke_without_unit_tests():
    d = classify_changes([".github/workflows/release.yml"])
    assert d.run_quality
    assert d.smoke_linux
    assert d.smoke_windows
    assert d.smoke_macos
    assert not d.run_tests


def test_pyproject_dev_change_skips_smoke_but_runs_tests_and_security():
    d = classify_changes(
        ["pyproject.toml"],
        pyproject_runtime_changed_flag=False,
    )
    assert d.run_tests
    assert d.run_quality
    assert d.run_security
    assert not d.smoke_linux


def test_pyproject_runtime_change_triggers_all_smokes():
    d = classify_changes(
        ["pyproject.toml"],
        pyproject_runtime_changed_flag=True,
    )
    assert d.smoke_linux
    assert d.smoke_windows
    assert d.smoke_macos


def test_uv_lock_dev_only_bump_skips_smoke():
    d = classify_changes(["uv.lock"], lockfile_runtime_changed_flag=False)
    assert d.run_tests
    assert d.run_quality
    assert d.run_security
    assert not d.smoke_linux
    assert not d.smoke_windows
    assert not d.smoke_macos


def test_uv_lock_runtime_bump_triggers_all_smokes():
    d = classify_changes(["uv.lock"], lockfile_runtime_changed_flag=True)
    assert d.run_security
    assert d.smoke_linux
    assert d.smoke_windows
    assert d.smoke_macos


def test_uv_lock_defaults_to_conservative_smoke_gate():
    d = classify_changes(["uv.lock"])
    assert d.smoke_linux


def test_verify_build_label_forces_all_smokes_and_macos_completion():
    d = classify_changes(["docs/user-guide/guide.md"], labels=["verify-build"])
    assert d.smoke_linux
    assert d.smoke_windows
    assert d.smoke_macos
    assert d.require_macos_completion
    assert not d.run_tests
    assert not d.is_doc_only


def test_macos_label_only_requires_macos_completion():
    d = classify_changes(["docs/user-guide/guide.md"], labels=["macos"])
    assert d.require_macos_completion
    assert not d.smoke_macos
    assert d.is_doc_only


def test_release_please_pr_forces_all_gates():
    d = classify_changes(["docs/README.md"], is_release_pr=True)
    assert d.run_tests
    assert d.run_quality
    assert d.run_security
    assert d.run_docs
    assert d.smoke_linux
    assert d.smoke_windows
    assert d.smoke_macos
    assert d.require_macos_completion
    assert not d.is_doc_only


def test_workflow_dispatch_forces_all_gates():
    d = classify_changes([], event_name="workflow_dispatch")
    assert d.run_tests
    assert d.smoke_windows
    assert d.require_macos_completion


def test_cli_writes_github_outputs_for_workflow_dispatch(tmp_path: Path):
    output_file = tmp_path / "github_output"
    rc = main(
        [
            "--event",
            "workflow_dispatch",
            "--github-output",
            str(output_file),
        ]
    )
    assert rc == 0
    outputs = dict(
        line.split("=", 1)
        for line in output_file.read_text(encoding="utf-8").splitlines()
    )
    assert outputs["run_tests"] == "true"
    assert outputs["smoke_linux"] == "true"
    assert outputs["require_macos_completion"] == "true"


@pytest.mark.parametrize(
    ("files", "expected_smoke"),
    [
        (["app.py"], {"smoke_linux", "smoke_windows", "smoke_macos"}),
        (["gui/main_window.py"], {"smoke_linux", "smoke_windows", "smoke_macos"}),
        (
            ["crates/alacritty_pty/src/lib.rs"],
            {"smoke_linux", "smoke_windows", "smoke_macos"},
        ),
        (["assets/icons/app.svg"], {"smoke_linux", "smoke_windows", "smoke_macos"}),
    ],
)
def test_runtime_inputs_trigger_all_platform_smokes(
    files: list[str], expected_smoke: set[str]
):
    d = classify_changes(files)
    actual = {
        key
        for key in ("smoke_linux", "smoke_windows", "smoke_macos")
        if getattr(d, key)
    }
    assert actual == expected_smoke
