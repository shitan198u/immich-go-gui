#!/usr/bin/env python3
"""Classify pull request changes into CI gate decisions.

The PR Fast Feedback workflow uses this script instead of inline grep regexes so
path-based gating is explicit, testable, and understands semantic dependency
changes in ``pyproject.toml`` and ``uv.lock``.

Only the Python standard library is used so the script can run in the lightweight
``analyze-changes`` job before any project dependencies are installed.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tomllib
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Iterable

DOCS_PREFIXES = ("docs/", "overrides/", ".github/actions/build-docs/")
DOCS_FILES = {"mkdocs.yml"}

# Documentation files that are checked by sync_version.py / sync_test_count.py.
SYNC_DOC_FILES = {
    "docs/README.md",
    "docs/developer-guide/ci-cd-and-releases.md",
    "docs/developer-guide/testing.md",
    "docs/developer-guide/architecture.md",
}

META_PREFIXES = (".vscode/", ".github/ISSUE_TEMPLATE/")
META_FILES = {"LICENSE", "LICENSE.txt", ".gitignore"}

# Files that can affect Python/Rust behavior or the test suite.
TEST_PREFIXES = (
    "core/",
    "gui/",
    "tests/",
    "scripts/",
    "packaging/",
    "crates/",
    "assets/",
    ".github/actions/build-and-verify/",
    ".github/actions/setup-env/",
)
TEST_FILES = {
    "app.py",
    "theme.py",
    "pyproject.toml",
    "uv.lock",
    "immich-go-gui.png",
    "immich-go-gui.ico",
    "immich-go-gui.icns",
}

# Files bundled into compiled/packaged deliverables on every platform.
SMOKE_COMMON_PREFIXES = (
    "core/",
    "gui/",
    "crates/",
    "assets/",
    ".github/actions/build-and-verify/",
    ".github/actions/setup-env/",
)
SMOKE_COMMON_FILES = {
    "app.py",
    "theme.py",
    "immich-go-gui.png",
    "immich-go-gui.ico",
    "immich-go-gui.icns",
    ".github/workflows/release.yml",
}
SMOKE_LINUX_PREFIXES = ("packaging/linux/", "scripts/e2e/")
SMOKE_LINUX_FILES = {
    "scripts/verify_packaged_linux.sh",
    "scripts/collect_appimage_libs.py",
    "scripts/build_flatpak.sh",
}
SMOKE_WINDOWS_PREFIXES = ("packaging/windows/",)
SMOKE_MACOS_PREFIXES = ("packaging/macos/",)


@dataclass
class GateDecision:
    run_tests: bool = False
    run_quality: bool = False
    run_security: bool = False
    run_docs: bool = False
    smoke_linux: bool = False
    smoke_windows: bool = False
    smoke_macos: bool = False
    require_macos_completion: bool = False
    is_doc_only: bool = False

    def as_github_outputs(self) -> dict[str, str]:
        outputs = {key: _bool(value) for key, value in asdict(self).items()}
        outputs["verify_linux"] = _bool(self.verify_linux)
        outputs["verify_windows"] = _bool(self.verify_windows)
        outputs["verify_macos"] = _bool(self.verify_macos)
        return outputs

    @property
    def verify_linux(self) -> bool:
        return self.run_tests or self.smoke_linux

    @property
    def verify_windows(self) -> bool:
        return self.run_tests or self.smoke_windows

    @property
    def verify_macos(self) -> bool:
        return self.run_tests or self.smoke_macos


def _bool(value: bool) -> str:
    return "true" if value else "false"


def _is_root_python(path: str) -> bool:
    return "/" not in path and path.endswith(".py")


def _starts_with_any(path: str, prefixes: Iterable[str]) -> bool:
    return path.startswith(tuple(prefixes))


def _is_docs_content(path: str) -> bool:
    return path in DOCS_FILES or _starts_with_any(path, DOCS_PREFIXES)


def _is_prose_or_meta(path: str) -> bool:
    return (
        path in META_FILES
        or _starts_with_any(path, META_PREFIXES)
        or path.endswith((".md", ".markdown", ".txt"))
    )


def _normalize_labels(labels: Iterable[str]) -> set[str]:
    return {label.strip() for label in labels if label.strip()}


def pyproject_runtime_changed(old_content: str, new_content: str) -> bool:
    """Return True when runtime-relevant parts of pyproject.toml changed.

    Dev-only tool configuration such as ``[tool.ruff]``, ``[tool.pytest]``, or
    ``[dependency-groups]`` does not affect compiled deliverables.
    """
    try:
        old_doc = tomllib.loads(old_content)
        new_doc = tomllib.loads(new_content)
    except (tomllib.TOMLDecodeError, ValueError):
        return True

    def signature(doc: dict[str, object]) -> dict[str, object]:
        project = doc.get("project")
        if not isinstance(project, dict):
            project = {}
        project_keys = (
            "name",
            "version",
            "requires-python",
            "dependencies",
            "optional-dependencies",
            "scripts",
            "gui-scripts",
            "entry-points",
            "dynamic",
        )
        project_sig = {key: project[key] for key in project_keys if key in project}
        tool = doc.get("tool", {})
        uv_sources = None
        if isinstance(tool, dict):
            uv = tool.get("uv", {})
            if isinstance(uv, dict):
                uv_sources = uv.get("sources")
        return {
            "project": project_sig,
            "build-system": doc.get("build-system"),
            "uv-sources": uv_sources,
        }

    return signature(old_doc) != signature(new_doc)


def lockfile_runtime_changed(old_content: str, new_content: str) -> bool:
    """Return True when the resolved runtime dependency closure changed.

    ``uv.lock`` contains both runtime and dev dependency records. Comparing the
    closure reachable from the workspace package's runtime ``dependencies``
    avoids triggering Nuitka/package smoke builds for dev-only tool bumps.
    """
    try:
        old_doc = tomllib.loads(old_content)
        new_doc = tomllib.loads(new_content)
        return _runtime_lock_signature(old_doc) != _runtime_lock_signature(new_doc)
    except (tomllib.TOMLDecodeError, ValueError):
        return True


def _lock_packages(doc: dict[str, object]) -> dict[str, dict[str, object]] | None:
    raw_packages = doc.get("package")
    if not isinstance(raw_packages, list):
        return None
    packages: dict[str, dict[str, object]] = {}
    for raw in raw_packages:
        if not isinstance(raw, dict):
            continue
        name = raw.get("name")
        if isinstance(name, str):
            packages[name] = raw
    return packages


def _find_root_package(
    packages: dict[str, dict[str, object]],
) -> dict[str, object] | None:
    for package in packages.values():
        source = package.get("source")
        if isinstance(source, dict) and source.get("virtual") == ".":
            return package
    return packages.get("immich-go-gui")


def _runtime_lock_signature(doc: dict[str, object]) -> object:
    packages = _lock_packages(doc)
    if packages is None:
        raise ValueError("uv.lock has no package list")
    root = _find_root_package(packages)
    if root is None:
        raise ValueError("uv.lock has no workspace package")

    runtime_names: list[str] = []
    raw_dependencies = root.get("dependencies")
    if isinstance(raw_dependencies, list):
        for dep in raw_dependencies:
            if isinstance(dep, dict) and isinstance(dep.get("name"), str):
                runtime_names.append(dep["name"])

    closure: set[str] = set()
    stack = list(runtime_names)
    while stack:
        name = stack.pop()
        if name in closure:
            continue
        closure.add(name)
        package = packages.get(name)
        if package is None:
            continue
        deps = package.get("dependencies")
        if isinstance(deps, list):
            for dep in deps:
                if isinstance(dep, dict) and isinstance(dep.get("name"), str):
                    stack.append(dep["name"])

    metadata = root.get("metadata")
    if isinstance(metadata, dict):
        metadata = {
            key: value for key, value in metadata.items() if key != "requires-dev"
        }
    root_sig = {
        "name": root.get("name"),
        "version": root.get("version"),
        "dependencies": root.get("dependencies"),
        "source": root.get("source"),
        "metadata": metadata,
    }
    package_sigs = {}
    for name in sorted(closure):
        package = packages.get(name)
        if package is None:
            package_sigs[name] = None
            continue
        package_sigs[name] = {
            key: value for key, value in package.items() if key != "dev-dependencies"
        }
    return {"root": root_sig, "packages": package_sigs}


def classify_changes(
    changed_files: Iterable[str],
    *,
    labels: Iterable[str] = (),
    is_release_pr: bool = False,
    event_name: str = "pull_request",
    pyproject_runtime_changed_flag: bool | None = None,
    lockfile_runtime_changed_flag: bool | None = None,
) -> GateDecision:
    """Return CI gate decisions for a set of changed repository paths.

    ``pyproject_runtime_changed_flag`` / ``lockfile_runtime_changed_flag`` carry
    the semantic diff result from ``pyproject_runtime_changed()`` and
    ``lockfile_runtime_changed()``. When omitted they default to ``True`` so a
    manifest change is treated conservatively.
    """
    files = {path.strip() for path in changed_files if path.strip()}
    label_set = _normalize_labels(labels)
    decision = GateDecision()

    for path in files:
        docs_content = _is_docs_content(path)
        if docs_content:
            decision.run_docs = True

        if path in SYNC_DOC_FILES:
            decision.run_quality = True

        if (not docs_content or path.startswith(".github/")) and not _is_prose_or_meta(
            path
        ):
            decision.run_quality = True

        if (
            path in TEST_FILES
            or _starts_with_any(path, TEST_PREFIXES)
            or _is_root_python(path)
        ):
            decision.run_tests = True

        if path in {"pyproject.toml", "uv.lock"}:
            decision.run_security = True

        common_smoke = (
            path in SMOKE_COMMON_FILES
            or _starts_with_any(path, SMOKE_COMMON_PREFIXES)
            or _is_root_python(path)
        )
        if path == "pyproject.toml":
            runtime_changed = (
                True
                if pyproject_runtime_changed_flag is None
                else pyproject_runtime_changed_flag
            )
            common_smoke = runtime_changed
        elif path == "uv.lock":
            runtime_changed = (
                True
                if lockfile_runtime_changed_flag is None
                else lockfile_runtime_changed_flag
            )
            common_smoke = runtime_changed

        if common_smoke:
            decision.smoke_linux = True
            decision.smoke_windows = True
            decision.smoke_macos = True

        if path in SMOKE_LINUX_FILES or _starts_with_any(path, SMOKE_LINUX_PREFIXES):
            decision.smoke_linux = True
        if _starts_with_any(path, SMOKE_WINDOWS_PREFIXES):
            decision.smoke_windows = True
        if _starts_with_any(path, SMOKE_MACOS_PREFIXES):
            decision.smoke_macos = True

    if event_name == "workflow_dispatch" or is_release_pr:
        decision = GateDecision(
            run_tests=True,
            run_quality=True,
            run_security=True,
            run_docs=True,
            smoke_linux=True,
            smoke_windows=True,
            smoke_macos=True,
            require_macos_completion=True,
            is_doc_only=False,
        )
        return decision

    if "verify-build" in label_set:
        decision.smoke_linux = True
        decision.smoke_windows = True
        decision.smoke_macos = True
        decision.require_macos_completion = True
    if "macos" in label_set:
        decision.require_macos_completion = True

    decision.is_doc_only = not any(
        (
            decision.run_tests,
            decision.run_security,
            decision.smoke_linux,
            decision.smoke_windows,
            decision.smoke_macos,
        )
    )
    return decision


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def _git_show(repo: Path, revision: str, path: str) -> str | None:
    result = _git(repo, "show", f"{revision}:{path}")
    if result.returncode != 0:
        return None
    return result.stdout


def classify_git_diff(
    repo: Path,
    base: str,
    head: str,
    *,
    labels: Iterable[str] = (),
    is_release_pr: bool = False,
    event_name: str = "pull_request",
) -> GateDecision:
    if event_name == "workflow_dispatch":
        return classify_changes((), event_name=event_name)

    diff = _git(repo, "diff", "--no-renames", "--name-only", f"{base}...{head}")
    if diff.returncode != 0:
        print(
            f"Warning: git diff failed ({diff.stderr.strip()}); running all checks",
            file=sys.stderr,
        )
        return GateDecision(
            run_tests=True,
            run_quality=True,
            run_security=True,
            run_docs=True,
            smoke_linux=True,
            smoke_windows=True,
            smoke_macos=True,
            require_macos_completion=True,
        )

    changed_files = [line for line in diff.stdout.splitlines() if line.strip()]
    file_set = set(changed_files)

    pyproject_flag: bool | None = None
    if "pyproject.toml" in file_set:
        old_pyproject = _git_show(repo, base, "pyproject.toml")
        new_pyproject = _git_show(repo, head, "pyproject.toml")
        pyproject_flag = (
            True
            if old_pyproject is None or new_pyproject is None
            else pyproject_runtime_changed(old_pyproject, new_pyproject)
        )

    lock_flag: bool | None = None
    if "uv.lock" in file_set:
        old_lock = _git_show(repo, base, "uv.lock")
        new_lock = _git_show(repo, head, "uv.lock")
        lock_flag = (
            True
            if old_lock is None or new_lock is None
            else lockfile_runtime_changed(old_lock, new_lock)
        )

    return classify_changes(
        changed_files,
        labels=labels,
        is_release_pr=is_release_pr,
        event_name=event_name,
        pyproject_runtime_changed_flag=pyproject_flag,
        lockfile_runtime_changed_flag=lock_flag,
    )


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=".", help="Repository root")
    parser.add_argument("--base", default="", help="Base commit/ref for diff")
    parser.add_argument("--head", default="HEAD", help="Head commit/ref for diff")
    parser.add_argument("--head-ref", default="", help="PR head ref name")
    parser.add_argument("--event", default="pull_request", help="GitHub event name")
    parser.add_argument("--labels", default="", help="Comma-separated PR label names")
    parser.add_argument(
        "--github-output", default="", help="Path to append GITHUB_OUTPUT keys"
    )
    parser.add_argument(
        "--json", action="store_true", help="Print decision JSON to stdout"
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(sys.argv[1:] if argv is None else argv)
    repo = Path(args.repo).resolve()
    labels = [label for label in args.labels.split(",") if label.strip()]
    is_release_pr = args.head_ref.startswith("release-please--")

    if args.event == "workflow_dispatch":
        decision = classify_changes((), event_name="workflow_dispatch")
    else:
        if not args.base:
            print(
                "Error: --base is required unless event is workflow_dispatch",
                file=sys.stderr,
            )
            decision = GateDecision(
                run_tests=True,
                run_quality=True,
                run_security=True,
                run_docs=True,
                smoke_linux=True,
                smoke_windows=True,
                smoke_macos=True,
                require_macos_completion=True,
            )
        else:
            decision = classify_git_diff(
                repo,
                args.base,
                args.head,
                labels=labels,
                is_release_pr=is_release_pr,
                event_name=args.event,
            )

    outputs = decision.as_github_outputs()
    print("CI gate decision:")
    for key, value in outputs.items():
        print(f"  {key}={value}")

    if args.json:
        print(json.dumps(outputs, indent=2, sort_keys=True))

    if args.github_output:
        output_path = Path(args.github_output)
        with output_path.open("a", encoding="utf-8") as handle:
            for key, value in outputs.items():
                handle.write(f"{key}={value}\n")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
