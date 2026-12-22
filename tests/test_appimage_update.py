"""Unit tests for core.appimage_update and core.app_update helpers (Qt-free)."""

import hashlib
import os
import stat
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

from core.app_update import (
    GuiReleaseAsset,
    GuiReleaseInfo,
    appimage_zsync_update_info,
    fetch_linux_checksum_manifest,
    find_appimage_asset,
    parse_sha256_manifest,
    verify_sha256_file,
)
from core.appimage_update import _fresh_update_dir, update_appimage
from tests.conftest import _norm_argv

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


def _fake_delta_tool(staged_bytes: bytes):
    """Return a subprocess.run stand-in that writes the staged new AppImage."""

    def _run(argv, **kwargs):
        info_path = Path(argv[-1])
        staged = info_path.parent / APPIMAGE_NAME
        staged.write_bytes(staged_bytes)
        # Ensure the staged file is strictly newer than the input.
        ns = info_path.stat().st_mtime_ns + 1_000_000
        os.utime(staged, ns=(ns, ns))
        return MagicMock(returncode=0, stdout="", stderr="")

    return _run


def test_update_appimage_delta_success(tmp_path):
    target = tmp_path / "Immich-Go-GUI-1.1.0-x86_64.AppImage"
    target.write_bytes(b"old")
    target.chmod(0o755)
    release = _release([_asset(APPIMAGE_NAME)])
    expected = hashlib.sha256(b"new-bytes").hexdigest()
    with (
        patch(
            "core.appimage_update.get_appimage_info",
            return_value=MagicMock(path=target, appdir=None, method="env"),
        ),
        patch("core.appimage_update.appimage_update_capable", return_value=True),
        patch(
            "core.appimage_update.read_appimage_update_info",
            return_value="gh-releases-zsync|shitan198u|immich-go-gui|latest|Immich-Go-GUI-*-x86_64.AppImage.zsync",
        ),
        patch(
            "core.appimage_update._ensure_updatetool",
            return_value=Path("/tmp/appimageupdatetool.AppImage"),
        ),
        patch(
            "core.appimage_update.subprocess.run",
            side_effect=_fake_delta_tool(b"new-bytes"),
        ) as run,
        patch(
            "core.appimage_update.fetch_linux_checksum_manifest",
            return_value={APPIMAGE_NAME: expected},
        ),
    ):
        result = update_appimage(release, environ={})
    assert result.ok is True
    assert result.relaunch_command == [str(target)]
    assert target.read_bytes() == b"new-bytes"
    if os.name != "nt":  # chmod modes are not enforced on Windows
        assert stat.S_IMODE(target.stat().st_mode) == 0o755
    assert sorted(p.name for p in tmp_path.iterdir()) == [target.name]
    args = run.call_args.args[0]
    assert _norm_argv(args)[0] == "/tmp/appimageupdatetool.AppImage"
    assert "--overwrite" not in args
    assert args[1] == "--update-info"
    assert args[2].startswith("gh-releases-zsync|shitan198u|immich-go-gui|v1.2.0|")
    assert args[-1] == str(target)


def test_update_appimage_delta_checksum_mismatch_falls_back(tmp_path):
    target = tmp_path / "Immich-Go-GUI-1.1.0-x86_64.AppImage"
    target.write_bytes(b"old")
    target.chmod(0o755)
    release = _release([_asset(APPIMAGE_NAME)])

    def _fake_download(url, dest, **kwargs):
        Path(dest).write_bytes(b"fallback-bytes")
        return True

    with (
        patch(
            "core.appimage_update.get_appimage_info",
            return_value=MagicMock(path=target, appdir=None, method="env"),
        ),
        patch("core.appimage_update.appimage_update_capable", return_value=True),
        patch(
            "core.appimage_update.read_appimage_update_info",
            return_value="gh-releases-zsync|shitan198u|immich-go-gui|latest|Immich-Go-GUI-*-x86_64.AppImage.zsync",
        ),
        patch(
            "core.appimage_update._ensure_updatetool",
            return_value=Path("/tmp/appimageupdatetool.AppImage"),
        ),
        patch(
            "core.appimage_update.subprocess.run",
            side_effect=_fake_delta_tool(b"tampered"),
        ),
        patch(
            "core.appimage_update.fetch_linux_checksum_manifest",
        ) as manifest,
        patch("core.appimage_update.download_file", side_effect=_fake_download),
    ):
        # First fetch (delta commit) expects the good bytes, so the tampered
        # staged file fails real verification; fallback expects its bytes.
        manifest.side_effect = [
            {APPIMAGE_NAME: hashlib.sha256(b"good-bytes").hexdigest()},
            {APPIMAGE_NAME: hashlib.sha256(b"fallback-bytes").hexdigest()},
        ]
        result = update_appimage(release, environ={})
    assert result.ok is True
    assert target.read_bytes() == b"fallback-bytes"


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
            return_value="gh-releases-zsync|shitan198u|immich-go-gui|latest|Immich-Go-GUI-*-x86_64.AppImage.zsync",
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


def test_update_appimage_cancel_before_replace(tmp_path):
    """Cancel arriving after the download must not commit the replacement."""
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
        patch("core.appimage_update.read_appimage_update_info", return_value=None),
        patch(
            "core.appimage_update.fetch_linux_checksum_manifest",
            return_value={APPIMAGE_NAME: hashlib.sha256(b"new-bytes").hexdigest()},
        ),
        patch("core.appimage_update.download_file", side_effect=_fake_download),
        patch("os.replace") as replace,
    ):
        # Let the pre-download check pass, then cancel before the replace.
        calls = {"n": 0}

        def _cancel():
            calls["n"] += 1
            return calls["n"] > 1

        result = update_appimage(release, environ={}, cancel_check=_cancel)
    assert result.ok is False
    replace.assert_not_called()
    assert target.read_bytes() == b"old"


def test_update_appimage_full_download_stages_beside_target(tmp_path):
    """The .part file must live in the target's directory (same filesystem)."""
    target = tmp_path / "app.AppImage"
    target.write_bytes(b"old")
    target.chmod(0o755)
    release = _release([_asset(APPIMAGE_NAME)])
    seen = {}

    def _fake_download(url, dest, **kwargs):
        seen["dest"] = Path(dest)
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
            return_value={APPIMAGE_NAME: hashlib.sha256(b"new-bytes").hexdigest()},
        ),
        patch("core.appimage_update.download_file", side_effect=_fake_download),
    ):
        result = update_appimage(release, environ={})
    assert result.ok is True
    assert seen["dest"].parent == target.parent
    assert seen["dest"].name.startswith(".")
    assert seen["dest"].suffix == ".part"
    assert target.read_bytes() == b"new-bytes"


def test_update_appimage_full_download_staging_exists_fails_closed(tmp_path):
    target = tmp_path / "app.AppImage"
    target.write_bytes(b"old")
    target.chmod(0o755)
    blocker = tmp_path / f".{target.name}.update-{os.getpid()}.part"
    blocker.symlink_to(target)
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
            return_value={APPIMAGE_NAME: "a" * 64},
        ),
        patch("core.appimage_update.download_file") as dl,
    ):
        result = update_appimage(release, environ={})
    assert result.ok is False
    dl.assert_not_called()
    assert target.read_bytes() == b"old"


def test_fresh_update_dir_is_private_and_exclusive(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    preexisting = tmp_path / "immich-go-gui-update" / "1.2.0"
    preexisting.mkdir(parents=True)
    first = _fresh_update_dir("1.2.0")
    second = _fresh_update_dir("1.2.0")
    assert first != second
    assert first != preexisting
    assert first.is_dir() and second.is_dir()
    if os.name != "nt":  # mkdtemp mode bits are not enforced on Windows
        assert stat.S_IMODE(first.stat().st_mode) == 0o700
    assert first.parent == tmp_path / "immich-go-gui-update"


def test_appimage_zsync_update_info_targets_latest_release():
    info = appimage_zsync_update_info()
    assert info == (
        "gh-releases-zsync|shitan198u|immich-go-gui|latest|"
        "Immich-Go-GUI-*-x86_64.AppImage.zsync"
    )
