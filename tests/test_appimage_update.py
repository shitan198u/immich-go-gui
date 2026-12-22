"""Unit tests for core.appimage_update and core.app_update helpers (Qt-free)."""

import hashlib
from pathlib import Path
from unittest.mock import MagicMock, patch

from core.app_update import (
    GuiReleaseAsset,
    GuiReleaseInfo,
    fetch_linux_checksum_manifest,
    find_appimage_asset,
    parse_sha256_manifest,
    verify_sha256_file,
)
from core.appimage_update import update_appimage

APPIMAGE_NAME = "Immich-Go-GUI-1.2.0-x86_64.AppImage"


def _release(assets=None):
    return GuiReleaseInfo(
        tag="v1.2.0",
        version="1.2.0",
        html_url="https://example.invalid/releases/v1.2.0",
        assets=assets or [],
    )


def _asset(name, url=None):
    return GuiReleaseAsset(
        name=name,
        browser_download_url=url or f"https://example.invalid/{name}",
        size=1234,
    )


# ── find_appimage_asset ────────────────────────────────────────────────────


def test_find_appimage_asset_matches_exact_name():
    release = _release([_asset(APPIMAGE_NAME), _asset("other.AppImage")])
    found = find_appimage_asset(release, "1.2.0")
    assert found is not None
    assert found.name == APPIMAGE_NAME


def test_find_appimage_asset_ignores_zsync_deb_and_other_versions():
    release = _release(
        [
            _asset(f"{APPIMAGE_NAME}.zsync"),
            _asset("Immich-Go-GUI-1.2.0-Linux-x86_64.deb"),
            _asset("Immich-Go-GUI-1.3.0-x86_64.AppImage"),
            _asset("Immich-Go-GUI-1.2.0-aarch64.AppImage"),
        ]
    )
    assert find_appimage_asset(release, "1.2.0") is None


def test_find_appimage_asset_empty_release():
    assert find_appimage_asset(_release(), "1.2.0") is None


# ── parse_sha256_manifest / fetch ───────────────────────────────────────────


def test_parse_sha256_manifest_binary_mode_and_blank_lines():
    content = (
        "\n"
        f"{'a' * 64} *{APPIMAGE_NAME}\n"
        f"{'B' * 64}  Immich-Go-GUI-1.2.0-Linux-x86_64.deb\n"
        "not-a-checksum-line\n"
        f"{'c' * 63} short\n"
    )
    entries = parse_sha256_manifest(content)
    assert entries == {
        APPIMAGE_NAME: "a" * 64,
        "Immich-Go-GUI-1.2.0-Linux-x86_64.deb": "b" * 64,
    }


def test_fetch_linux_checksum_manifest_missing_asset():
    assert fetch_linux_checksum_manifest(_release()) == {}


def test_fetch_linux_checksum_manifest_parses_response():
    release = _release([_asset("Immich-Go-GUI-1.2.0-linux-SHA256SUMS.txt")])
    fake = MagicMock()
    fake.raise_for_status.return_value = None
    fake.text = f"{'d' * 64} *{APPIMAGE_NAME}\n"
    with patch("core.app_update.requests") as mock_requests:
        mock_requests.get.return_value = fake
        assert fetch_linux_checksum_manifest(release) == {APPIMAGE_NAME: "d" * 64}


# ── verify_sha256_file ─────────────────────────────────────────────────────


def test_verify_sha256_file(tmp_path):
    target = tmp_path / "file.bin"
    target.write_bytes(b"hello world")
    assert verify_sha256_file(target, hashlib.sha256(b"hello world").hexdigest())
    assert not verify_sha256_file(target, "0" * 64)
    assert not verify_sha256_file(target, "")
    assert not verify_sha256_file(tmp_path / "missing.bin", "0" * 64)


# ── update_appimage guards ─────────────────────────────────────────────────


def test_update_appimage_non_appimage_no_network(tmp_path, monkeypatch):
    release = _release([_asset(APPIMAGE_NAME)])
    with (
        patch("core.appimage_update.get_appimage_info", return_value=None),
        patch("core.appimage_update.download_file") as dl,
        patch("core.appimage_update.subprocess.run") as run,
    ):
        result = update_appimage(release, environ={})
    assert result.ok is False
    dl.assert_not_called()
    run.assert_not_called()


def test_update_appimage_not_capable_no_network(tmp_path, monkeypatch):
    release = _release([_asset(APPIMAGE_NAME)])
    info = MagicMock()
    info.path = tmp_path / "app.AppImage"
    with (
        patch("core.appimage_update.get_appimage_info", return_value=info),
        patch("core.appimage_update.appimage_update_capable", return_value=False),
        patch("core.appimage_update.download_file") as dl,
        patch("core.appimage_update.subprocess.run") as run,
    ):
        result = update_appimage(release, environ={})
    assert result.ok is False
    dl.assert_not_called()
    run.assert_not_called()


def test_update_appimage_no_embedded_info_uses_full_download(tmp_path):
    """Pre-feature AppImages skip the delta path and download the whole file."""
    target = tmp_path / "Immich-Go-GUI-1.1.0-x86_64.AppImage"
    target.write_bytes(b"old")
    target.chmod(0o755)
    release = _release([_asset(APPIMAGE_NAME)])
    expected = hashlib.sha256(b"new-bytes").hexdigest()

    def _fake_download(url, dest, **kwargs):
        Path(dest).write_bytes(b"new-bytes")
        return True

    with (
        patch(
            "core.appimage_update.get_appimage_info",
            return_value=MagicMock(path=target, appdir=None, method="env"),
        ),
        patch("core.appimage_update.appimage_update_capable", return_value=True),
        patch("core.appimage_update.read_appimage_update_info", return_value=None),
        patch(
            "core.appimage_update.fetch_linux_checksum_manifest",
            return_value={APPIMAGE_NAME: expected},
        ),
        patch("core.appimage_update.download_file", side_effect=_fake_download) as dl,
        patch("core.appimage_update.verify_sha256_file", return_value=True),
        patch("core.appimage_update.subprocess.run") as run,
    ):
        result = update_appimage(release, environ={})
    assert result.ok is True
    assert result.relaunch_command == [str(target)]
    dl.assert_called_once()
    run.assert_not_called()


def test_update_appimage_checksum_mismatch_aborts(tmp_path):
    target = tmp_path / "app.AppImage"
    target.write_bytes(b"old")
    target.chmod(0o755)
    release = _release([_asset(APPIMAGE_NAME)])
    with (
        patch(
            "core.appimage_update.get_appimage_info",
            return_value=MagicMock(path=target, appdir=None, method="env"),
        ),
        patch("core.appimage_update.appimage_update_capable", return_value=True),
        patch("core.appimage_update.read_appimage_update_info", return_value=None),
        patch(
            "core.appimage_update.fetch_linux_checksum_manifest",
            return_value={APPIMAGE_NAME: "f" * 64},
        ),
        patch("core.appimage_update.download_file", return_value=True),
        patch("core.appimage_update.verify_sha256_file", return_value=False),
        patch("os.replace") as replace,
    ):
        result = update_appimage(release, environ={})
    assert result.ok is False
    assert "Checksum" in result.message
    replace.assert_not_called()
    assert target.read_bytes() == b"old"


def test_update_appimage_missing_manifest_entry_fails_closed(tmp_path):
    target = tmp_path / "app.AppImage"
    target.write_bytes(b"old")
    target.chmod(0o755)
    release = _release([_asset(APPIMAGE_NAME)])
    with (
        patch(
            "core.appimage_update.get_appimage_info",
            return_value=MagicMock(path=target, appdir=None, method="env"),
        ),
        patch("core.appimage_update.appimage_update_capable", return_value=True),
        patch("core.appimage_update.read_appimage_update_info", return_value=None),
        patch("core.appimage_update.fetch_linux_checksum_manifest", return_value={}),
        patch("core.appimage_update.download_file") as dl,
    ):
        result = update_appimage(release, environ={})
    assert result.ok is False
    dl.assert_not_called()
    assert target.read_bytes() == b"old"


def test_update_appimage_delta_success(tmp_path):
    target = tmp_path / "app.AppImage"
    target.write_bytes(b"old")
    target.chmod(0o755)
    release = _release([_asset(APPIMAGE_NAME)])
    completed = MagicMock(returncode=0, stdout="", stderr="")
    with (
        patch(
            "core.appimage_update.get_appimage_info",
            return_value=MagicMock(path=target, appdir=None, method="env"),
        ),
        patch("core.appimage_update.appimage_update_capable", return_value=True),
        patch(
            "core.appimage_update.read_appimage_update_info",
            return_value="zsync|https://example.invalid/app.zsync",
        ),
        patch(
            "core.appimage_update._ensure_updatetool",
            return_value=Path("/tmp/appimageupdatetool.AppImage"),
        ),
        patch("core.appimage_update.subprocess.run", return_value=completed) as run,
        patch("core.appimage_update.Path.stat", autospec=True) as stat,
    ):
        # First stat (before) then a different mtime after the tool run.
        stat.side_effect = [
            MagicMock(st_mtime_ns=100),
            MagicMock(st_mtime_ns=200),
        ]
        result = update_appimage(release, environ={})
    assert result.ok is True
    assert result.relaunch_command == [str(target)]
    assert run.call_args.args[0][0] == "/tmp/appimageupdatetool.AppImage"


def test_update_appimage_delta_failure_falls_back(tmp_path):
    target = tmp_path / "app.AppImage"
    target.write_bytes(b"old")
    target.chmod(0o755)
    release = _release([_asset(APPIMAGE_NAME)])

    def _fake_download(url, dest, **kwargs):
        Path(dest).write_bytes(b"new-bytes")
        return True

    with (
        patch(
            "core.appimage_update.get_appimage_info",
            return_value=MagicMock(path=target, appdir=None, method="env"),
        ),
        patch("core.appimage_update.appimage_update_capable", return_value=True),
        patch(
            "core.appimage_update.read_appimage_update_info",
            return_value="zsync|https://example.invalid/app.zsync",
        ),
        patch("core.appimage_update._ensure_updatetool", return_value=None),
        patch(
            "core.appimage_update.fetch_linux_checksum_manifest",
            return_value={APPIMAGE_NAME: "e" * 64},
        ),
        patch("core.appimage_update.download_file", side_effect=_fake_download),
        patch("core.appimage_update.verify_sha256_file", return_value=True),
    ):
        result = update_appimage(release, environ={})
    assert result.ok is True
    assert result.relaunch_command == [str(target)]
