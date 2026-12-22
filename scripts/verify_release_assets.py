#!/usr/bin/env python3
"""Verify completeness and checksum integrity of a Draft/Prerelease GitHub release.

Uses ``gh`` CLI so Draft releases are accessible via ``GH_TOKEN`` and optionally
promotes the release out of Draft state once all 12 platform assets verify.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

_SHA256_LINE_RE = re.compile(r"^([0-9a-fA-F]{64})\s+\*?(.+?)\s*$")


def expected_platform_assets(version: str) -> dict[str, dict[str, Any]]:
    """Return expected asset specifications per platform for *version*."""
    escaped = re.escape(version)
    return {
        "linux": {
            "manifest": f"Immich-Go-GUI-{version}-linux-SHA256SUMS.txt",
            "deliverables": [
                re.compile(rf"^Immich-Go-GUI-{escaped}-x86_64\.AppImage$"),
                re.compile(rf"^Immich-Go-GUI-{escaped}-x86_64\.AppImage\.zsync$"),
                re.compile(rf"^Immich-Go-GUI-{escaped}-Linux-x86_64\.deb$"),
                re.compile(rf"^Immich-Go-GUI-{escaped}-Linux-x86_64\.rpm$"),
                re.compile(
                    rf"^Immich-Go-GUI-{escaped}-Linux-x86_64-Portable\.tar\.gz$"
                ),
                re.compile(rf"^Immich-Go-GUI-{escaped}-Linux-x86_64\.flatpak$"),
            ],
        },
        "windows": {
            "manifest": f"Immich-Go-GUI-{version}-windows-SHA256SUMS.txt",
            "deliverables": [
                re.compile(rf"^Immich-Go-GUI-{escaped}-Windows-x86_64-Setup\.exe$"),
                re.compile(rf"^Immich-Go-GUI-{escaped}-Windows-x86_64-Portable\.zip$"),
            ],
        },
        "macos": {
            "manifest": f"Immich-Go-GUI-{version}-macos-SHA256SUMS.txt",
            "deliverables": [
                re.compile(rf"^Immich-Go-GUI-{escaped}-macOS-(?:arm64|x86_64)\.dmg$"),
            ],
        },
    }


def parse_sha256_manifest(content: str) -> dict[str, str]:
    """Parse ``sha256sum`` output into a mapping of ``basename -> lowercase_hex``."""
    entries: dict[str, str] = {}
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        match = _SHA256_LINE_RE.match(line)
        if not match:
            continue
        digest_hex = match.group(1).lower()
        filename = Path(match.group(2)).name
        entries[filename] = digest_hex
    return entries


def verify_release_completeness(
    version: str,
    assets: list[dict[str, Any]],
    checksum_texts: dict[str, str],
) -> list[str]:
    """Return a list of verification errors; empty list means all 12 assets passed."""
    errors: list[str] = []
    by_name: dict[str, dict[str, Any]] = {}
    for asset in assets:
        name = str(asset.get("name", "")).strip()
        if name:
            by_name[name] = asset

    specs = expected_platform_assets(version)
    allowed_names: set[str] = {spec["manifest"] for spec in specs.values()}

    for platform_name, spec in specs.items():
        manifest_name = spec["manifest"]
        manifest_asset = by_name.get(manifest_name)
        if manifest_asset is None:
            errors.append(f"Missing {platform_name} checksum manifest: {manifest_name}")
            continue
        if int(manifest_asset.get("size", 0) or 0) <= 0:
            errors.append(f"Empty {platform_name} checksum manifest: {manifest_name}")
        if (
            manifest_asset.get("state") is not None
            and manifest_asset.get("state") != "uploaded"
        ):
            errors.append(
                f"Checksum manifest {manifest_name} not uploaded: state={manifest_asset.get('state')}"
            )

        manifest_text = checksum_texts.get(manifest_name)
        if manifest_text is None:
            errors.append(f"Missing downloaded contents for {manifest_name}")
            continue
        parsed_hashes = parse_sha256_manifest(manifest_text)

        for pattern in spec["deliverables"]:
            matched_names = [n for n in by_name if pattern.match(n)]
            if not matched_names:
                errors.append(
                    f"Missing {platform_name} deliverable matching pattern: {pattern.pattern}"
                )
                continue
            allowed_names.update(matched_names)
            if len(matched_names) > 1:
                errors.append(
                    f"Multiple {platform_name} deliverables matching pattern "
                    f"{pattern.pattern}: {', '.join(sorted(matched_names))}"
                )
                continue

            for asset_name in matched_names:
                asset_meta = by_name[asset_name]
                if int(asset_meta.get("size", 0) or 0) <= 0:
                    errors.append(f"Zero-byte deliverable: {asset_name}")
                if (
                    asset_meta.get("state") is not None
                    and asset_meta.get("state") != "uploaded"
                ):
                    errors.append(
                        f"Deliverable {asset_name} not uploaded: state={asset_meta.get('state')}"
                    )

                expected_hex = parsed_hashes.get(asset_name)
                if not expected_hex:
                    errors.append(
                        f"Deliverable {asset_name} missing from {manifest_name}"
                    )
                    continue

                gh_digest = str(asset_meta.get("digest") or "").strip().lower()
                if not gh_digest.startswith("sha256:"):
                    errors.append(
                        f"Missing or unsupported SHA256 digest for {asset_name}: {gh_digest or '<empty>'}"
                    )
                    continue

                actual_hex = gh_digest.removeprefix("sha256:")
                if actual_hex != expected_hex:
                    errors.append(
                        f"SHA256 mismatch for {asset_name}: manifest={expected_hex} github={actual_hex}"
                    )

    for name in sorted(set(by_name) - allowed_names):
        errors.append(f"Unexpected extra asset in release: {name}")

    return errors


def _run_gh(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["gh", *args],
        capture_output=True,
        text=True,
        check=False,
    )


def fetch_and_verify_release(tag: str, version: str) -> None:
    """Fetch assets + SHA256 manifests for *tag* via ``gh`` and raise on mismatch."""
    view_proc = _run_gh(["release", "view", tag, "--json", "assets,isDraft,tagName"])
    if view_proc.returncode != 0:
        raise RuntimeError(
            f"gh release view {tag!r} failed: {view_proc.stderr.strip() or view_proc.stdout.strip()}"
        )
    release_data = json.loads(view_proc.stdout)
    assets = release_data.get("assets", [])

    checksum_texts: dict[str, str] = {}
    with tempfile.TemporaryDirectory(prefix="verify-release-") as tmp_dir:
        dl_proc = _run_gh(
            [
                "release",
                "download",
                tag,
                "--pattern",
                "*-SHA256SUMS.txt",
                "--dir",
                tmp_dir,
                "--clobber",
            ]
        )
        if dl_proc.returncode != 0:
            raise RuntimeError(
                f"gh release download for {tag!r} failed: {dl_proc.stderr.strip() or dl_proc.stdout.strip()}"
            )
        for p in Path(tmp_dir).glob("*-SHA256SUMS.txt"):
            checksum_texts[p.name] = p.read_text(encoding="utf-8")

    errors = verify_release_completeness(version, assets, checksum_texts)
    if errors:
        formatted = "\n".join(f"  - {err}" for err in errors)
        raise RuntimeError(
            f"Release {tag} completeness/checksum verification failed:\n{formatted}"
        )


def publish_release(tag: str, *, prerelease: bool) -> None:
    """Promote Draft release *tag* to published (Latest or Prerelease)."""
    if prerelease and tag.startswith("v") and "-" not in tag.removeprefix("v"):
        raise ValueError(
            f"Refusing to publish non-prerelease tag {tag!r} as a prerelease"
        )
    cmd = ["release", "edit", tag, "--draft=false"]
    if prerelease:
        cmd.append("--prerelease")
    else:
        cmd.append("--latest")
    proc = _run_gh(cmd)
    if proc.returncode != 0:
        raise RuntimeError(
            f"Failed to publish release {tag!r}: {proc.stderr.strip() or proc.stdout.strip()}"
        )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", required=True, help="GitHub release tag name")
    parser.add_argument("--version", required=True, help="Normalized build version")
    parser.add_argument(
        "--publish",
        action="store_true",
        help="Undraft and publish the release after verification passes",
    )
    parser.add_argument(
        "--prerelease",
        action="store_true",
        help="Mark published release as prerelease instead of latest",
    )
    args = parser.parse_args()

    try:
        fetch_and_verify_release(args.tag, args.version)
        print(
            f"Verified all 12 expected assets and checksums for {args.tag} ({args.version})."
        )
        if args.publish:
            publish_release(args.tag, prerelease=args.prerelease)
            mode = "prerelease" if args.prerelease else "latest"
            print(f"Published release {args.tag} ({mode}).")
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
