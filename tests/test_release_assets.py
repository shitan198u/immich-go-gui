"""Unit tests for scripts.verify_release_assets release completeness checking."""

from __future__ import annotations

import pytest

from scripts.verify_release_assets import (
    parse_sha256_manifest,
    publish_release,
    verify_release_completeness,
)


def _sample_release_data(version: str = "1.6.0", mac_arch: str = "arm64"):
    h = lambda ch: ch * 64  # noqa: E731
    linux_names = [
        f"Immich-Go-GUI-{version}-x86_64.AppImage",
        f"Immich-Go-GUI-{version}-x86_64.AppImage.zsync",
        f"Immich-Go-GUI-{version}-Linux-x86_64.deb",
        f"Immich-Go-GUI-{version}-Linux-x86_64.rpm",
        f"Immich-Go-GUI-{version}-Linux-x86_64-Portable.tar.gz",
        f"Immich-Go-GUI-{version}-Linux-x86_64.flatpak",
    ]
    win_names = [
        f"Immich-Go-GUI-{version}-Windows-x86_64-Setup.exe",
        f"Immich-Go-GUI-{version}-Windows-x86_64-Portable.zip",
    ]
    mac_names = [
        f"Immich-Go-GUI-{version}-macOS-{mac_arch}.dmg",
    ]

    linux_sums = "\n".join(f"{h('a')}  {name}" for name in linux_names) + "\n"
    win_sums = "\n".join(f"{h('b')}  {name}" for name in win_names) + "\n"
    mac_sums = "\n".join(f"{h('c')}  {name}" for name in mac_names) + "\n"

    assets = [
        *(
            {
                "name": name,
                "size": 1024,
                "state": "uploaded",
                "digest": f"sha256:{h('a')}",
            }
            for name in linux_names
        ),
        {
            "name": f"Immich-Go-GUI-{version}-linux-SHA256SUMS.txt",
            "size": len(linux_sums),
            "state": "uploaded",
        },
        *(
            {
                "name": name,
                "size": 1024,
                "state": "uploaded",
                "digest": f"sha256:{h('b')}",
            }
            for name in win_names
        ),
        {
            "name": f"Immich-Go-GUI-{version}-windows-SHA256SUMS.txt",
            "size": len(win_sums),
            "state": "uploaded",
        },
        *(
            {
                "name": name,
                "size": 1024,
                "state": "uploaded",
                "digest": f"sha256:{h('c')}",
            }
            for name in mac_names
        ),
        {
            "name": f"Immich-Go-GUI-{version}-macos-SHA256SUMS.txt",
            "size": len(mac_sums),
            "state": "uploaded",
        },
    ]
    checksum_texts = {
        f"Immich-Go-GUI-{version}-linux-SHA256SUMS.txt": linux_sums,
        f"Immich-Go-GUI-{version}-windows-SHA256SUMS.txt": win_sums,
        f"Immich-Go-GUI-{version}-macos-SHA256SUMS.txt": mac_sums,
    }
    return assets, checksum_texts


def test_verify_release_completeness_accepts_full_12_assets() -> None:
    assets, checksum_texts = _sample_release_data("1.6.0", mac_arch="arm64")
    assert verify_release_completeness("1.6.0", assets, checksum_texts) == []


def test_verify_release_completeness_rejects_missing_linux_flatpak() -> None:
    assets, checksum_texts = _sample_release_data("1.6.0")
    assets = [a for a in assets if not a["name"].endswith(".flatpak")]
    errors = verify_release_completeness("1.6.0", assets, checksum_texts)
    assert any("flatpak" in err.lower() for err in errors)


def test_verify_release_completeness_accepts_intel_dmg_and_prerelease() -> None:
    assets, checksum_texts = _sample_release_data("1.6.0-rc1", mac_arch="x86_64")
    assert verify_release_completeness("1.6.0-rc1", assets, checksum_texts) == []


def test_verify_release_completeness_rejects_missing_macos_dmg() -> None:
    assets, checksum_texts = _sample_release_data("1.6.0")
    assets = [a for a in assets if not a["name"].endswith(".dmg")]
    errors = verify_release_completeness("1.6.0", assets, checksum_texts)
    assert any("macos" in err.lower() for err in errors)


def test_verify_release_completeness_rejects_sha256_mismatch() -> None:
    assets, checksum_texts = _sample_release_data("1.6.0")
    for asset in assets:
        if asset["name"].endswith(".exe"):
            asset["digest"] = "sha256:" + ("f" * 64)
    errors = verify_release_completeness("1.6.0", assets, checksum_texts)
    assert any("sha256 mismatch" in err.lower() for err in errors)


def test_verify_release_completeness_rejects_zero_byte_asset() -> None:
    assets, checksum_texts = _sample_release_data("1.6.0")
    for asset in assets:
        if asset["name"].endswith(".AppImage"):
            asset["size"] = 0
    errors = verify_release_completeness("1.6.0", assets, checksum_texts)
    assert any("zero-byte" in err.lower() for err in errors)


def test_parse_sha256_manifest_normalizes_paths_and_case() -> None:
    parsed = parse_sha256_manifest(
        f"{'A' * 64} *./dist/Immich-Go-GUI-1.6.0-x86_64.AppImage\n"
    )
    assert parsed == {"Immich-Go-GUI-1.6.0-x86_64.AppImage": "a" * 64}


def test_verify_release_completeness_rejects_missing_sha256_digest() -> None:
    assets, checksum_texts = _sample_release_data("1.6.0")
    for asset in assets:
        if asset["name"].endswith(".dmg"):
            asset.pop("digest", None)
    errors = verify_release_completeness("1.6.0", assets, checksum_texts)
    assert any("missing or unsupported sha256 digest" in err.lower() for err in errors)


def test_publish_release_refuses_prerelease_on_stable_tag() -> None:
    with pytest.raises(ValueError, match="non-prerelease tag"):
        publish_release("v1.6.0", prerelease=True)
    with pytest.raises(ValueError, match="non-prerelease tag"):
        publish_release("v1.6.0+build1", prerelease=True)


def test_verify_release_completeness_rejects_unexpected_extra_asset() -> None:
    assets, checksum_texts = _sample_release_data("1.6.0")
    assets.append(
        {
            "name": "Immich-Go-GUI-1.5.9-Linux-x86_64.deb",
            "size": 1024,
            "state": "uploaded",
            "digest": "sha256:" + ("d" * 64),
        }
    )
    errors = verify_release_completeness("1.6.0", assets, checksum_texts)
    assert any("unexpected extra asset" in err.lower() for err in errors)


def test_verify_release_completeness_rejects_duplicate_macos_dmg() -> None:
    assets, checksum_texts = _sample_release_data("1.6.0")
    assets.append(
        {
            "name": "Immich-Go-GUI-1.6.0-macOS-x86_64.dmg",
            "size": 1024,
            "state": "uploaded",
            "digest": "sha256:" + ("e" * 64),
        }
    )
    errors = verify_release_completeness("1.6.0", assets, checksum_texts)
    assert any("multiple macos deliverables" in err.lower() for err in errors)


@pytest.mark.parametrize(
    ("defect", "message"),
    [
        ("missing", "Missing linux deliverable"),
        ("empty", "Zero-byte deliverable"),
        ("unlisted", "missing from"),
        ("digest-mismatch", "SHA256 mismatch"),
    ],
)
def test_verify_release_completeness_rejects_invalid_zsync(defect, message):
    version = "1.6.0"
    zsync_name = f"Immich-Go-GUI-{version}-x86_64.AppImage.zsync"
    assets, checksum_texts = _sample_release_data(version)
    zsync = next(asset for asset in assets if asset["name"] == zsync_name)
    if defect == "missing":
        assets.remove(zsync)
    elif defect == "empty":
        zsync["size"] = 0
    elif defect == "unlisted":
        manifest = f"Immich-Go-GUI-{version}-linux-SHA256SUMS.txt"
        checksum_texts[manifest] = "\n".join(
            line
            for line in checksum_texts[manifest].splitlines()
            if not line.endswith(zsync_name)
        )
    else:
        zsync["digest"] = "sha256:" + "f" * 64

    errors = verify_release_completeness(version, assets, checksum_texts)

    assert len(errors) == 1
    assert message in errors[0]
    assert "zsync" in errors[0]
