#!/usr/bin/env python3
"""Synchronize and verify application version across configuration and documentation files.

Uses pyproject.toml as the single source of truth.
"""

import argparse
import re
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent


def get_pyproject_version() -> str:
    """Read version string from pyproject.toml."""
    pyproject_path = ROOT_DIR / "pyproject.toml"
    content = pyproject_path.read_text(encoding="utf-8")
    match = re.search(r'^version\s*=\s*"([^"]+)"', content, re.MULTILINE)
    if not match:
        raise ValueError(f"Could not find version in {pyproject_path}")
    return match.group(1)


def resolve_target_version() -> str:
    """Resolve active version using pyproject.toml as the source of truth."""
    return get_pyproject_version()


def check_or_update_file(
    file_path: Path,
    pattern: str,
    replacement_fmt: str,
    target_ver: str,
    check_only: bool,
) -> bool:
    """Check or update a file matching regex pattern with replacement_fmt.format(version=target_ver)."""
    if not file_path.is_file():
        print(f"Warning: {file_path} does not exist", file=sys.stderr)
        return True

    content = file_path.read_text(encoding="utf-8")
    expected_str = replacement_fmt.format(version=target_ver)

    match = re.search(pattern, content, re.MULTILINE)
    if not match:
        print(
            f"Error: Pattern '{pattern}' not found in {file_path.relative_to(ROOT_DIR)}",
            file=sys.stderr,
        )
        return False

    current_found = match.group(0)
    # Resolve backreferences in expected_str against the current match
    expected_matched = re.sub(
        pattern, expected_str, current_found, count=1, flags=re.MULTILINE
    )
    if current_found == expected_matched:
        return True

    if check_only:
        print(
            f"Version mismatch in {file_path.relative_to(ROOT_DIR)}:\n"
            f"  Found:    {current_found}\n"
            f"  Expected: {expected_matched}",
            file=sys.stderr,
        )
        return False

    new_content = re.sub(pattern, expected_str, content, flags=re.MULTILINE)
    file_path.write_text(new_content, encoding="utf-8")
    print(f"Updated {file_path.relative_to(ROOT_DIR)} -> {expected_matched}")
    return True


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Synchronize or check version across codebase files."
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--sync",
        action="store_true",
        help="Update all files to target version (default).",
    )
    group.add_argument(
        "--check",
        action="store_true",
        help="Verify all files match target version without writing.",
    )
    args = parser.parse_args()

    check_only = args.check
    target_ver = resolve_target_version()
    print(f"Resolved release target version: {target_ver}")

    targets = [
        (
            ROOT_DIR / "pyproject.toml",
            r'^version\s*=\s*"[^"]+"',
            'version = "{version}"',
        ),
        (
            ROOT_DIR / "core" / "version.py",
            r'^__version__\s*=\s*"[^"]+"',
            '__version__ = "{version}"',
        ),
        (
            ROOT_DIR / ".github" / ".release-please-manifest.json",
            r'"\."(\s*:\s*)"[^"]+"',
            r'"."\g<1>"{version}"',
        ),
        (
            ROOT_DIR / "docs" / "README.md",
            r"Docs track the application as of <strong>v[^<]+<!-- x-release-please-version --></strong>",
            "Docs track the application as of <strong>v{version}<!-- x-release-please-version --></strong>",
        ),
        (
            ROOT_DIR / "docs" / "developer-guide" / "ci-cd-and-releases.md",
            r"Current version is defined in `pyproject.toml` \(e\.g\. `[^`]+`<!-- x-release-please-version -->\)\.",
            "Current version is defined in `pyproject.toml` (e.g. `{version}`<!-- x-release-please-version -->).",
        ),
        (
            ROOT_DIR / "docs" / "developer-guide" / "ci-cd-and-releases.md",
            r"Tag `v[^`]+` or manual",
            "Tag `v[0-9]*` or manual",
        ),
        (
            ROOT_DIR / "overrides" / "home.html",
            r"<span data-igg-version-chip>v[^<]+<!-- x-release-please-version --></span>",
            "<span data-igg-version-chip>v{version}<!-- x-release-please-version --></span>",
        ),
        (
            ROOT_DIR / "overrides" / "partials" / "footer.html",
            r'<span class="igg-footer__chip" data-igg-version-chip>v[^<]+<!-- x-release-please-version --></span>',
            '<span class="igg-footer__chip" data-igg-version-chip>v{version}<!-- x-release-please-version --></span>',
        ),
        (
            ROOT_DIR / "packaging" / "linux" / "immich-go-gui.appdata.xml",
            r'<release version="[^"]+"(\s+date="[^"]+"> <!-- x-release-please-version -->)',
            r'<release version="{version}"\g<1>',
        ),
        (
            ROOT_DIR / "packaging" / "linux" / "immich-go-gui.appdata.xml",
            r"releases/tag/v[^<]+</url> <!-- x-release-please-version -->",
            "releases/tag/v{version}</url> <!-- x-release-please-version -->",
        ),
        (
            ROOT_DIR / "packaging" / "linux" / "immich-go-gui.metainfo.xml",
            r'<release version="[^"]+"(\s+date="[^"]+"> <!-- x-release-please-version -->)',
            r'<release version="{version}"\g<1>',
        ),
        (
            ROOT_DIR / "packaging" / "linux" / "immich-go-gui.metainfo.xml",
            r"releases/tag/v[^<]+</url> <!-- x-release-please-version -->",
            "releases/tag/v{version}</url> <!-- x-release-please-version -->",
        ),
    ]

    all_ok = True
    for path, pattern, fmt in targets:
        ok = check_or_update_file(path, pattern, fmt, target_ver, check_only)
        if not ok:
            all_ok = False

    if not all_ok:
        if check_only:
            print(
                "\nVersion synchronization check failed! Run `uv run python scripts/sync_version.py --sync` to fix.",
                file=sys.stderr,
            )
        return 1

    print("Version synchronization check passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
