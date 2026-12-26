"""Unit tests for core.appimage_update and core.app_update helpers (Qt-free)."""

import hashlib
import io
import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from requests.exceptions import ConnectionError

from core.app_update import (
    GuiReleaseAsset,
    GuiReleaseInfo,
    appimage_zsync_update_info,
    download_file,
    fetch_linux_checksum_manifest,
    find_appimage_asset,
    parse_sha256_manifest,
    verify_sha256_file,
)
from core.appimage_update import (
    _ensure_updatetool,
    _fresh_update_dir,
    _remove_tree,
    _run_delta_update,
    update_appimage,
)
from tests.conftest import _norm_argv

APPIMAGE_NAME = "Immich-Go-GUI-1.2.0-x86_64.AppImage"


def _release(assets=None):
    return GuiReleaseInfo(
        tag="v1.2.0",
        version="1.2.0",
        html_url="https://github.com/shitan198u/immich-go-gui/releases/tag/v1.2.0",
        assets=assets or [],
    )


def _asset(name, url=None):
    return GuiReleaseAsset(
        name=name,
        browser_download_url=url
        or f"https://github.com/shitan198u/immich-go-gui/releases/download/v1.2.0/{name}",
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
    fake = MagicMock(status_code=200, headers={})
    fake.raise_for_status.return_value = None
    fake.iter_content.return_value = [f"{'d' * 64} *{APPIMAGE_NAME}\n".encode("utf-8")]
    fake.__enter__.return_value = fake
    with patch("core.app_update.requests") as mock_requests:
        mock_requests.get.return_value = fake
        assert fetch_linux_checksum_manifest(release) == {APPIMAGE_NAME: "d" * 64}


def test_fetch_linux_checksum_manifest_rejects_oversized_response(monkeypatch):
    from core import app_update

    payload = f"{'d' * 64} *{APPIMAGE_NAME}\n".encode("utf-8")
    assert len(payload) > 16
    release = _release([_asset("Immich-Go-GUI-1.2.0-linux-SHA256SUMS.txt")])
    fake = MagicMock(status_code=200, headers={})
    fake.raise_for_status.return_value = None
    fake.iter_content.return_value = [payload]
    fake.__enter__.return_value = fake
    with patch("core.app_update.requests") as mock_requests:
        mock_requests.get.return_value = fake
        monkeypatch.setattr(app_update, "MAX_CHECKSUM_MANIFEST_BYTES", 16)
        assert fetch_linux_checksum_manifest(release) == {}

        # Same valid manifest parses when the byte limit accommodates it.
        monkeypatch.setattr(app_update, "MAX_CHECKSUM_MANIFEST_BYTES", len(payload))
        assert fetch_linux_checksum_manifest(release) == {APPIMAGE_NAME: "d" * 64}


def test_delta_update_info_rejects_pipe_injection():
    from core.appimage_update import _delta_update_info

    bad_release = GuiReleaseInfo(
        tag="v1.2.0|https://evil.example/payload",
        version="1.2.0",
        html_url="https://github.com/shitan198u/immich-go-gui/releases/tag/v1.2.0",
    )
    with pytest.raises(ValueError, match="Invalid release tag"):
        _delta_update_info(bad_release, _asset(APPIMAGE_NAME))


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
        patch("core.appimage_update.subprocess.Popen") as popen,
    ):
        result = update_appimage(release, environ={})
    assert result.ok is False
    dl.assert_not_called()
    popen.assert_not_called()


def test_update_appimage_not_capable_no_network(tmp_path, monkeypatch):
    release = _release([_asset(APPIMAGE_NAME)])
    info = MagicMock()
    info.path = tmp_path / "app.AppImage"
    with (
        patch("core.appimage_update.get_appimage_info", return_value=info),
        patch("core.appimage_update.appimage_update_capable", return_value=False),
        patch("core.appimage_update.download_file") as dl,
        patch("core.appimage_update.subprocess.Popen") as popen,
    ):
        result = update_appimage(release, environ={})
    assert result.ok is False
    dl.assert_not_called()
    popen.assert_not_called()


def test_update_appimage_no_embedded_info_uses_full_download(tmp_path):
    """Pre-feature AppImages skip the delta path and download the whole file."""
    target = tmp_path / "Immich-Go-GUI-1.1.0-x86_64.AppImage"
    target.write_bytes(b"old")
    target.chmod(0o755)
    release = _release([_asset(APPIMAGE_NAME)])
    expected = hashlib.sha256(b"new-bytes").hexdigest()

    def _fake_download(url, dest=None, **kwargs):
        if kwargs.get("file_obj") is not None:
            kwargs["file_obj"].write(b"new-bytes")
        else:
            Path(dest).write_bytes(b"new-bytes")
        return True

    with (
        patch(
            "core.appimage_update.get_appimage_info",
            return_value=MagicMock(path=target),
        ),
        patch("core.appimage_update.appimage_update_capable", return_value=True),
        patch("core.appimage_update.read_appimage_update_info", return_value=None),
        patch(
            "core.appimage_update.fetch_linux_checksum_manifest",
            return_value={APPIMAGE_NAME: expected},
        ),
        patch("core.appimage_update.download_file", side_effect=_fake_download) as dl,
        patch("core.appimage_update.subprocess.Popen") as popen,
    ):
        result = update_appimage(release, environ={})
    assert result.ok is True
    assert result.relaunch_command == [str(target)]
    dl.assert_called_once()
    popen.assert_not_called()
    assert target.read_bytes() == b"new-bytes"


def test_update_appimage_checksum_mismatch_aborts(tmp_path):
    target = tmp_path / "app.AppImage"
    target.write_bytes(b"old")
    target.chmod(0o755)
    release = _release([_asset(APPIMAGE_NAME)])

    def _fake_download(_url, *, file_obj, **_kwargs):
        file_obj.write(b"tampered")
        return True

    with (
        patch(
            "core.appimage_update.get_appimage_info",
            return_value=MagicMock(path=target),
        ),
        patch("core.appimage_update.appimage_update_capable", return_value=True),
        patch("core.appimage_update.read_appimage_update_info", return_value=None),
        patch(
            "core.appimage_update.fetch_linux_checksum_manifest",
            return_value={APPIMAGE_NAME: hashlib.sha256(b"expected").hexdigest()},
        ),
        patch("core.appimage_update.download_file", side_effect=_fake_download),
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
            return_value=MagicMock(path=target),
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


class _EmptyStream:
    """Stand-in for a Popen pipe: immediately at EOF."""

    def read1(self, size=-1):
        return b""

    def close(self):
        pass


class _FakeDeltaTool:
    """Fake ``subprocess.Popen`` writing the staged file on construction.

    Records every instance so tests can inspect ``argv``/``kwargs`` and
    which lifecycle methods (``terminate``/``kill``/``wait``) were called.
    The staged file is given an *older* mtime than the target so detection
    cannot rely on recency.
    """

    instances: list["_FakeDeltaTool"] = []
    _staged_bytes: bytes = b""
    _returncode: int | None = 0  # None means it never finishes on its own

    def __init__(self, argv, **kwargs):
        self.argv = argv
        self.kwargs = kwargs
        self.returncode = None
        self.terminated = False
        self.killed = False
        self.terminated_at = None
        # Drain threads call read1() until EOF; empty streams finish at once.
        self.stdout = _EmptyStream()
        self.stderr = _EmptyStream()
        _FakeDeltaTool.instances.append(self)
        if _FakeDeltaTool._returncode is not None:
            if _FakeDeltaTool._staged_bytes:
                # Write beside the seed copy (argv[-1]), inside staging.
                seed = Path(argv[-1])
                staged = seed.parent / APPIMAGE_NAME
                staged.write_bytes(_FakeDeltaTool._staged_bytes)
            self.returncode = _FakeDeltaTool._returncode

    def poll(self):
        return self.returncode

    def communicate(self, timeout=None):
        return "", ""

    def terminate(self):
        self.terminated = True
        if self.returncode is None:
            self.returncode = -15

    def kill(self):
        self.killed = True
        if self.returncode is None:
            self.returncode = -9

    def wait(self, timeout=None):
        if self.returncode is None:
            self.returncode = 0
        return self.returncode


def _use_fake_delta_tool(monkeypatch, *, staged_bytes: bytes = b"", returncode=0):
    """Install _FakeDeltaTool as subprocess.Popen for the current test."""
    _FakeDeltaTool.instances = []
    _FakeDeltaTool._staged_bytes = staged_bytes
    _FakeDeltaTool._returncode = returncode
    return monkeypatch.setattr("core.appimage_update.subprocess.Popen", _FakeDeltaTool)


def _fake_download_bytes(data: bytes):
    """download_file stand-in writing *data* into file_obj or dest."""

    def _fake_download(url, dest=None, **kwargs):
        if kwargs.get("file_obj") is not None:
            kwargs["file_obj"].write(data)
        else:
            Path(dest).write_bytes(data)
        return True

    return _fake_download


def _appimage_info_patch(target):
    return patch(
        "core.appimage_update.get_appimage_info",
        return_value=MagicMock(path=target),
    )


def test_update_appimage_delta_success(tmp_path, monkeypatch):
    target = tmp_path / "Immich-Go-GUI-1.1.0-x86_64.AppImage"
    target.write_bytes(b"old")
    target.chmod(0o755)
    release = _release([_asset(APPIMAGE_NAME)])
    expected = hashlib.sha256(b"new-bytes").hexdigest()
    _use_fake_delta_tool(monkeypatch, staged_bytes=b"new-bytes")
    with (
        _appimage_info_patch(target),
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
    args = _FakeDeltaTool.instances[-1].argv
    assert _norm_argv(args)[0] == "/tmp/appimageupdatetool.AppImage"
    assert "--overwrite" not in args
    assert args[1] == "--update-info"
    assert args[2].startswith("gh-releases-zsync|shitan198u|immich-go-gui|v1.2.0|")
    assert Path(args[-1]).name == target.name  # seed copy inside staging
    assert Path(args[-1]).parent != tmp_path


def test_update_appimage_delta_checksum_mismatch_falls_back(tmp_path, monkeypatch):
    target = tmp_path / "Immich-Go-GUI-1.1.0-x86_64.AppImage"
    target.write_bytes(b"old")
    target.chmod(0o755)
    release = _release([_asset(APPIMAGE_NAME)])
    _use_fake_delta_tool(monkeypatch, staged_bytes=b"tampered")
    with (
        _appimage_info_patch(target),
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
            "core.appimage_update.fetch_linux_checksum_manifest",
        ) as manifest,
        patch(
            "core.appimage_update.download_file",
            side_effect=_fake_download_bytes(b"fallback-bytes"),
        ),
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
    assert sorted(p.name for p in tmp_path.iterdir()) == [target.name]


def test_update_appimage_delta_failure_falls_back(tmp_path, monkeypatch):
    target = tmp_path / "app.AppImage"
    target.write_bytes(b"old")
    target.chmod(0o755)
    release = _release([_asset(APPIMAGE_NAME)])
    _use_fake_delta_tool(monkeypatch, staged_bytes=b"new-bytes")
    with (
        _appimage_info_patch(target),
        patch("core.appimage_update.appimage_update_capable", return_value=True),
        patch(
            "core.appimage_update.read_appimage_update_info",
            return_value="gh-releases-zsync|shitan198u|immich-go-gui|latest|Immich-Go-GUI-*-x86_64.AppImage.zsync",
        ),
        patch("core.appimage_update._ensure_updatetool", return_value=None),
        patch(
            "core.appimage_update.fetch_linux_checksum_manifest",
            return_value={APPIMAGE_NAME: hashlib.sha256(b"new-bytes").hexdigest()},
        ),
        patch(
            "core.appimage_update.download_file",
            side_effect=_fake_download_bytes(b"new-bytes"),
        ),
    ):
        result = update_appimage(release, environ={})
    assert result.ok is True
    assert result.relaunch_command == [str(target)]
    assert _FakeDeltaTool.instances == []


def test_update_appimage_cancel_before_replace(tmp_path):
    """Cancel arriving after the download must not commit the replacement."""
    target = tmp_path / "app.AppImage"
    target.write_bytes(b"old")
    target.chmod(0o755)
    release = _release([_asset(APPIMAGE_NAME)])

    def _fake_download(url, dest=None, **kwargs):
        if kwargs.get("file_obj") is not None:
            kwargs["file_obj"].write(b"new-bytes")
        else:
            Path(dest).write_bytes(b"new-bytes")
        return True

    with (
        patch(
            "core.appimage_update.get_appimage_info",
            return_value=MagicMock(path=target),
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

    def _fake_download(url, dest=None, **kwargs):
        if kwargs.get("file_obj") is not None:
            kwargs["file_obj"].write(b"new-bytes")
        else:
            Path(dest).write_bytes(b"new-bytes")
        return True

    real_os_open = os.open

    def _recording_open(path, *args, **kwargs):
        if isinstance(path, (str, os.PathLike)) and str(path).endswith(".part"):
            seen["dest"] = Path(path)
        return real_os_open(path, *args, **kwargs)

    with (
        patch(
            "core.appimage_update.get_appimage_info",
            return_value=MagicMock(path=target),
        ),
        patch("core.appimage_update.appimage_update_capable", return_value=True),
        patch("core.appimage_update.read_appimage_update_info", return_value=None),
        patch(
            "core.appimage_update.fetch_linux_checksum_manifest",
            return_value={APPIMAGE_NAME: hashlib.sha256(b"new-bytes").hexdigest()},
        ),
        patch("core.appimage_update.download_file", side_effect=_fake_download),
        patch("core.appimage_update.os.open", side_effect=_recording_open),
    ):
        result = update_appimage(release, environ={})
    assert result.ok is True
    assert seen["dest"].parent == target.parent
    assert seen["dest"].name.startswith(".")
    assert seen["dest"].suffix == ".part"
    assert target.read_bytes() == b"new-bytes"


def test_update_appimage_full_download_staging_exhausted_fails_closed(tmp_path):
    """When every random staging name is taken, fail closed without downloading.

    Pins the O_EXCL retry bound: a pre-planted symlink at a predictable
    name can no longer block the update, but exhausting all attempts must
    still abort before any download.
    """
    target = tmp_path / "app.AppImage"
    target.write_bytes(b"old")
    target.chmod(0o755)
    release = _release([_asset(APPIMAGE_NAME)])
    real_open = os.open
    attempts = {"n": 0}

    def _always_exists(path, *args, **kwargs):
        if isinstance(path, (str, os.PathLike)) and str(path).endswith(".part"):
            attempts["n"] += 1
            raise FileExistsError("taken")
        return real_open(path, *args, **kwargs)

    with (
        _appimage_info_patch(target),
        patch("core.appimage_update.appimage_update_capable", return_value=True),
        patch("core.appimage_update.read_appimage_update_info", return_value=None),
        patch(
            "core.appimage_update.fetch_linux_checksum_manifest",
            return_value={APPIMAGE_NAME: "a" * 64},
        ),
        patch("core.appimage_update.download_file") as dl,
        patch("core.appimage_update.os.open", side_effect=_always_exists),
    ):
        result = update_appimage(release, environ={})
    assert result.ok is False
    assert "already exists" in result.message
    assert attempts["n"] == 10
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
    assert first.parent == tmp_path
    assert second.parent == tmp_path
    assert not (tmp_path / "immich-go-gui-update" / "1.2.0" / first.name).exists()
    if os.name != "nt":  # mkdtemp mode bits are not enforced on Windows
        assert stat.S_IMODE(first.stat().st_mode) == 0o700
    first.rmdir()
    second.rmdir()


def test_remove_tree_does_not_follow_symlinked_root(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    (real / "keep.txt").write_text("keep")
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    _remove_tree(link)
    assert not link.exists() and not link.is_symlink()
    assert (real / "keep.txt").read_text() == "keep"


def test_update_appimage_missing_appimage_asset_skips_delta(tmp_path, monkeypatch):
    target = tmp_path / "Immich-Go-GUI-1.1.0-x86_64.AppImage"
    target.write_bytes(b"old")
    target.chmod(0o755)
    release = _release([])
    with (
        _appimage_info_patch(target),
        patch("core.appimage_update.appimage_update_capable", return_value=True),
        patch(
            "core.appimage_update.read_appimage_update_info",
            return_value="gh-releases-zsync|shitan198u|immich-go-gui|latest|Immich-Go-GUI-*-x86_64.AppImage.zsync",
        ),
        patch("core.appimage_update._ensure_updatetool") as ensure,
        patch("core.appimage_update.subprocess.Popen") as popen,
    ):
        result = update_appimage(release, environ={})
    assert result.ok is False
    assert "No AppImage asset" in result.message
    ensure.assert_not_called()
    popen.assert_not_called()
    assert target.read_bytes() == b"old"


def test_update_appimage_delta_ignores_preexisting_expected_name(tmp_path, monkeypatch):
    target = tmp_path / "Immich-Go-GUI-1.1.0-x86_64.AppImage"
    target.write_bytes(b"old")
    target.chmod(0o755)
    preexisting = tmp_path / APPIMAGE_NAME
    preexisting.write_bytes(b"pre-existing")
    old_ns = target.stat().st_mtime_ns - 10**9
    os.utime(preexisting, ns=(old_ns, old_ns))
    release = _release([_asset(APPIMAGE_NAME)])
    _use_fake_delta_tool(monkeypatch, staged_bytes=b"")
    with (
        _appimage_info_patch(target),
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
            "core.appimage_update.fetch_linux_checksum_manifest",
            return_value={APPIMAGE_NAME: hashlib.sha256(b"fallback-bytes").hexdigest()},
        ),
        patch(
            "core.appimage_update.download_file",
            side_effect=_fake_download_bytes(b"fallback-bytes"),
        ),
    ):
        result = update_appimage(release, environ={})
    assert result.ok is True
    assert target.read_bytes() == b"fallback-bytes"
    assert preexisting.read_bytes() == b"pre-existing"
    assert preexisting.stat().st_mtime_ns == old_ns


def test_update_appimage_delta_cancel_terminates_tool(tmp_path, monkeypatch):
    target = tmp_path / "Immich-Go-GUI-1.1.0-x86_64.AppImage"
    target.write_bytes(b"old")
    target.chmod(0o755)
    release = _release([_asset(APPIMAGE_NAME)])
    _use_fake_delta_tool(monkeypatch, returncode=None)
    monkeypatch.setattr("core.appimage_update._DELTA_POLL_INTERVAL", 0.01)
    monkeypatch.setattr("core.appimage_update.APPIMAGEUPDATETOOL_TIMEOUT", 5)
    with (
        _appimage_info_patch(target),
        patch("core.appimage_update.appimage_update_capable", return_value=True),
        patch(
            "core.appimage_update.read_appimage_update_info",
            return_value="gh-releases-zsync|shitan198u|immich-go-gui|latest|Immich-Go-GUI-*-x86_64.AppImage.zsync",
        ),
        patch(
            "core.appimage_update._ensure_updatetool",
            return_value=Path("/tmp/appimageupdatetool.AppImage"),
        ),
        patch("core.appimage_update.fetch_linux_checksum_manifest") as manifest,
        patch("core.appimage_update.download_file") as dl,
    ):
        # Pre-run check passes; cancel arrives during the poll loop.
        calls = {"n": 0}

        def _cancel():
            calls["n"] += 1
            return calls["n"] > 1

        result = update_appimage(release, environ={}, cancel_check=_cancel)
    assert result.ok is False
    assert _FakeDeltaTool.instances[-1].terminated is True
    assert target.read_bytes() == b"old"
    assert sorted(p.name for p in tmp_path.iterdir()) == [target.name]
    manifest.assert_not_called()
    dl.assert_not_called()


def test_update_appimage_delta_timeout_kills_tool(tmp_path, monkeypatch):
    target = tmp_path / "Immich-Go-GUI-1.1.0-x86_64.AppImage"
    target.write_bytes(b"old")
    target.chmod(0o755)
    release = _release([_asset(APPIMAGE_NAME)])
    _use_fake_delta_tool(monkeypatch, returncode=None)
    monkeypatch.setattr("core.appimage_update._DELTA_POLL_INTERVAL", 0.01)
    monkeypatch.setattr("core.appimage_update.APPIMAGEUPDATETOOL_TIMEOUT", 0.05)
    with (
        _appimage_info_patch(target),
        patch("core.appimage_update.appimage_update_capable", return_value=True),
        patch(
            "core.appimage_update.read_appimage_update_info",
            return_value="gh-releases-zsync|shitan198u|immich-go-gui|latest|Immich-Go-GUI-*-x86_64.AppImage.zsync",
        ),
        patch(
            "core.appimage_update._ensure_updatetool",
            return_value=Path("/tmp/appimageupdatetool.AppImage"),
        ),
    ):
        result = update_appimage(release, environ={})
    assert result.ok is False
    assert _FakeDeltaTool.instances[-1].killed is True
    assert target.read_bytes() == b"old"


def test_update_appimage_delta_cancel_before_manifest_in_fallback(
    tmp_path, monkeypatch
):
    target = tmp_path / "app.AppImage"
    target.write_bytes(b"old")
    target.chmod(0o755)
    release = _release([_asset(APPIMAGE_NAME)])
    with (
        _appimage_info_patch(target),
        patch("core.appimage_update.appimage_update_capable", return_value=True),
        patch("core.appimage_update.read_appimage_update_info", return_value=None),
        patch("core.appimage_update.fetch_linux_checksum_manifest") as manifest,
    ):
        result = update_appimage(release, environ={}, cancel_check=lambda: True)
    assert result.ok is False
    manifest.assert_not_called()
    assert target.read_bytes() == b"old"


def test_ensure_updatetool_download_failure(tmp_path):
    with patch("core.appimage_update.download_file", return_value=False):
        result = _ensure_updatetool(
            tmp_path,
            progress_cb=None,
            cancel_check=None,
            tool_url="https://example.invalid/tool",
            tool_sha256="0" * 64,
        )
    assert result is None
    assert not (tmp_path / "appimageupdatetool-x86_64.AppImage").exists()


def test_ensure_updatetool_checksum_mismatch_discards(tmp_path):
    def _write_tool(url, dest, **kwargs):
        Path(dest).write_bytes(b"bad-tool")
        return True

    with (
        patch("core.appimage_update.download_file", side_effect=_write_tool),
        patch("core.appimage_update.verify_sha256_file", return_value=False),
    ):
        result = _ensure_updatetool(
            tmp_path,
            progress_cb=None,
            cancel_check=None,
            tool_url="https://example.invalid/tool",
            tool_sha256="0" * 64,
        )
    assert result is None
    assert not (tmp_path / "appimageupdatetool-x86_64.AppImage").exists()


def test_update_appimage_delta_drains_pipes_while_polling(tmp_path, monkeypatch):
    """A chatty delta tool must not block on a full pipe while we poll."""
    import threading

    target = tmp_path / "Immich-Go-GUI-1.1.0-x86_64.AppImage"
    target.write_bytes(b"old")
    target.chmod(0o755)
    release = _release([_asset(APPIMAGE_NAME)])

    class _BlockingStream:
        def __init__(self):
            self._exited = threading.Event()

        def read1(self, size=-1):
            self._exited.wait(timeout=5)
            return b""

        def release(self):
            self._exited.set()

        def close(self):
            self.release()

    class _ChattyTool:
        instances = []

        def __init__(self, argv, **kwargs):
            self.argv = argv
            self.stdout = _BlockingStream()
            self.stderr = _BlockingStream()
            self.returncode = None
            _ChattyTool.instances.append(self)
            seed = Path(argv[-1])
            (seed.parent / APPIMAGE_NAME).write_bytes(b"new-bytes")

        def poll(self):
            return self.returncode

        def communicate(self, timeout=None):
            return "", ""

        def terminate(self):
            pass

        def kill(self):
            self.returncode = -9
            self.stdout.release()
            self.stderr.release()

        def wait(self, timeout=None):
            if self.returncode is None:
                self.returncode = 0
            self.stdout.release()
            self.stderr.release()
            return self.returncode

    monkeypatch.setattr("core.appimage_update.subprocess.Popen", _ChattyTool)
    monkeypatch.setattr("core.appimage_update._DELTA_POLL_INTERVAL", 0.01)
    monkeypatch.setattr("core.appimage_update.APPIMAGEUPDATETOOL_TIMEOUT", 0.05)
    with (
        _appimage_info_patch(target),
        patch("core.appimage_update.appimage_update_capable", return_value=True),
        patch(
            "core.appimage_update.read_appimage_update_info",
            return_value="gh-releases-zsync|shitan198u|immich-go-gui|latest|Immich-Go-GUI-*-x86_64.AppImage.zsync",
        ),
        patch(
            "core.appimage_update._ensure_updatetool",
            return_value=Path("/tmp/appimageupdatetool.AppImage"),
        ),
    ):
        result = update_appimage(release, environ={})
    assert result.ok is False  # timed out, not blocked on the pipe
    assert _ChattyTool.instances[-1].returncode == -9


def test_update_appimage_delta_drains_real_subprocess_pipes(tmp_path, monkeypatch):
    """Real TextIOWrapper streams must be drained in binary mode."""
    target = tmp_path / "Immich-Go-GUI-1.1.0-x86_64.AppImage"
    target.write_bytes(b"old")
    target.chmod(0o755)
    release = _release([_asset(APPIMAGE_NAME)])
    expected = hashlib.sha256(b"new-bytes").hexdigest()
    real_popen = subprocess.Popen
    popen_kwargs: dict = {}

    def _flooding_popen(argv, **kwargs):
        popen_kwargs.update(kwargs)
        seed = Path(argv[-1])
        script = (
            "import pathlib, sys\n"
            "seed = pathlib.Path(sys.argv[1])\n"
            f"(seed.parent / {APPIMAGE_NAME!r}).write_bytes(b'new-bytes')\n"
            "chunk = b'x' * 4096\n"
            "for _ in range(64):\n"
            "    sys.stdout.buffer.write(chunk)\n"
            "    sys.stdout.buffer.flush()\n"
            "    sys.stderr.buffer.write(chunk)\n"
            "    sys.stderr.buffer.flush()\n"
        )
        return real_popen([sys.executable, "-c", script, str(seed)], **kwargs)

    monkeypatch.setattr("core.appimage_update.subprocess.Popen", _flooding_popen)
    monkeypatch.setattr("core.appimage_update._DELTA_POLL_INTERVAL", 0.01)
    monkeypatch.setattr("core.appimage_update.APPIMAGEUPDATETOOL_TIMEOUT", 10)
    with (
        _appimage_info_patch(target),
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
            "core.appimage_update.fetch_linux_checksum_manifest",
            return_value={APPIMAGE_NAME: expected},
        ),
        patch("core.appimage_update.download_file") as fallback,
    ):
        result = update_appimage(release, environ={})
    assert result.ok is True
    assert result.relaunch_command == [str(target)]
    assert target.read_bytes() == b"new-bytes"
    assert not popen_kwargs.get("text")
    assert sorted(p.name for p in tmp_path.iterdir()) == [target.name]
    fallback.assert_not_called()


def test_run_delta_update_cleans_staging_on_copy_failure(tmp_path, monkeypatch):
    target = tmp_path / "Immich-Go-GUI-1.1.0-x86_64.AppImage"
    target.write_bytes(b"old")
    monkeypatch.setattr(
        "core.appimage_update.shutil.copyfile",
        MagicMock(side_effect=OSError("disk full")),
    )
    staged, staging = _run_delta_update(
        target,
        Path("/tmp/appimageupdatetool.AppImage"),
        cancel_check=None,
        update_info="gh-releases-zsync|shitan198u|immich-go-gui|latest|x.zsync",
        expected_name=APPIMAGE_NAME,
    )
    assert staged is None and staging is None
    assert sorted(p.name for p in tmp_path.iterdir()) == [target.name]


def test_run_delta_update_cleans_staging_on_popen_failure(tmp_path, monkeypatch):
    target = tmp_path / "Immich-Go-GUI-1.1.0-x86_64.AppImage"
    target.write_bytes(b"old")
    monkeypatch.setattr(
        "core.appimage_update.subprocess.Popen",
        MagicMock(side_effect=OSError("exec format error")),
    )
    staged, staging = _run_delta_update(
        target,
        Path("/tmp/appimageupdatetool.AppImage"),
        cancel_check=None,
        update_info="gh-releases-zsync|shitan198u|immich-go-gui|latest|x.zsync",
        expected_name=APPIMAGE_NAME,
    )
    assert staged is None and staging is None
    assert sorted(p.name for p in tmp_path.iterdir()) == [target.name]


def test_remove_tree_unlinks_symlinked_children(tmp_path):
    root = tmp_path / "staging"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep")
    (root / "link-dir").symlink_to(outside, target_is_directory=True)
    (root / "link-file").symlink_to(outside / "keep.txt")
    _remove_tree(root)
    assert not root.exists()
    assert (outside / "keep.txt").read_text() == "keep"


def test_appimage_zsync_update_info_targets_latest_release():
    info = appimage_zsync_update_info()
    assert info == (
        "gh-releases-zsync|shitan198u|immich-go-gui|latest|"
        "Immich-Go-GUI-*-x86_64.AppImage.zsync"
    )


def test_update_appimage_long_filename_stages_within_component_limit(
    tmp_path, monkeypatch
):
    """A 230-byte installed basename must not overflow 255-byte staging names."""
    long_name = ("a" * 221) + ".AppImage"
    assert len(long_name) == 230
    target = tmp_path / long_name
    target.write_bytes(b"old")
    target.chmod(0o755)
    new_bytes = b"new-long-filename-bytes"
    release = _release([_asset(APPIMAGE_NAME)])

    # Full-download path
    def _dl(_url, *, file_obj, **_kwargs):
        file_obj.write(new_bytes)
        return True

    with (
        patch("core.appimage_update.appimage_update_capable", return_value=True),
        patch("core.appimage_update.read_appimage_update_info", return_value=None),
        patch("core.appimage_update.download_file", side_effect=_dl),
        patch(
            "core.appimage_update.fetch_linux_checksum_manifest",
            return_value={APPIMAGE_NAME: hashlib.sha256(new_bytes).hexdigest()},
        ),
    ):
        result = update_appimage(release, environ={"APPIMAGE": str(target)})
    assert result.ok is True
    assert target.read_bytes() == new_bytes
    assert sorted(p.name for p in tmp_path.iterdir()) == [long_name]

    # Delta staging path
    target.write_bytes(b"old")
    _use_fake_delta_tool(monkeypatch, staged_bytes=new_bytes)
    with (
        patch("core.appimage_update.appimage_update_capable", return_value=True),
        patch(
            "core.appimage_update.read_appimage_update_info",
            return_value="gh-releases-zsync|shitan198u|immich-go-gui|latest|x.zsync",
        ),
        patch(
            "core.appimage_update._ensure_updatetool",
            return_value=Path("/tmp/appimageupdatetool.AppImage"),
        ),
        patch(
            "core.appimage_update.fetch_linux_checksum_manifest",
            return_value={APPIMAGE_NAME: hashlib.sha256(new_bytes).hexdigest()},
        ),
    ):
        result = update_appimage(release, environ={"APPIMAGE": str(target)})
    assert result.ok is True
    assert target.read_bytes() == new_bytes
    assert sorted(p.name for p in tmp_path.iterdir()) == [long_name]


def test_update_appimage_fresh_update_dir_oserror_falls_back_to_full_download(
    tmp_path,
):
    """An OSError creating the delta temp dir must fall back to full download."""
    target = tmp_path / "Immich-Go-GUI-1.1.0-x86_64.AppImage"
    target.write_bytes(b"old")
    target.chmod(0o755)
    new_bytes = b"new-full-bytes"
    release = _release([_asset(APPIMAGE_NAME)])

    def _dl(_url, *, file_obj, **_kwargs):
        file_obj.write(new_bytes)
        return True

    with (
        _appimage_info_patch(target),
        patch("core.appimage_update.appimage_update_capable", return_value=True),
        patch(
            "core.appimage_update.read_appimage_update_info",
            return_value="gh-releases-zsync|shitan198u|immich-go-gui|latest|x.zsync",
        ),
        patch(
            "core.appimage_update._fresh_update_dir",
            side_effect=OSError("no space left on device"),
        ),
        patch("core.appimage_update._ensure_updatetool") as ensure,
        patch("core.appimage_update._remove_tree") as remove_tree,
        patch("core.appimage_update.download_file", side_effect=_dl),
        patch(
            "core.appimage_update.fetch_linux_checksum_manifest",
            return_value={APPIMAGE_NAME: hashlib.sha256(new_bytes).hexdigest()},
        ),
    ):
        result = update_appimage(release, environ={"APPIMAGE": str(target)})
    assert result.ok is True
    assert target.read_bytes() == new_bytes
    ensure.assert_not_called()
    remove_tree.assert_not_called()


def test_run_delta_update_restores_ld_library_path(tmp_path, monkeypatch):
    """appimageupdatetool must not inherit the GUI's bundled LD_LIBRARY_PATH."""
    target = tmp_path / "Immich-Go-GUI-1.1.0-x86_64.AppImage"
    target.write_bytes(b"old")
    target.chmod(0o755)
    tool = tmp_path / "appimageupdatetool.AppImage"
    tool.write_bytes(b"tool")
    tool.chmod(0o755)
    monkeypatch.setenv("LD_LIBRARY_PATH", "/tmp/.mount_OLD/usr/lib:/opt/lib")
    monkeypatch.setenv("IMMICH_GO_GUI_ORIG_LD_LIBRARY_PATH", "/opt/lib")
    seen = {}

    monkeypatch.setattr(_FakeDeltaTool, "_returncode", 1)

    def _fake_popen(args, **kwargs):
        seen["env"] = kwargs.get("env")
        return _FakeDeltaTool(args, **kwargs)

    with patch("core.appimage_update.subprocess.Popen", side_effect=_fake_popen):
        staged, staging = _run_delta_update(
            target,
            tool,
            cancel_check=None,
            update_info=None,
            expected_name="Immich-Go-GUI-1.1.0-x86_64.AppImage",
        )
    assert staged is None
    assert staging is None
    assert seen["env"] is not None
    assert seen["env"]["LD_LIBRARY_PATH"] == "/opt/lib"
    assert "IMMICH_GO_GUI_ORIG_LD_LIBRARY_PATH" not in seen["env"]


def test_run_delta_update_scrubs_sensitive_env_and_restores_ld_library_path(
    tmp_path, monkeypatch
):
    """appimageupdatetool must not receive host tokens or GUI API key env vars."""
    target = tmp_path / "Immich-Go-GUI-1.1.0-x86_64.AppImage"
    target.write_bytes(b"old")
    target.chmod(0o755)
    tool = tmp_path / "appimageupdatetool.AppImage"
    tool.write_bytes(b"tool")
    tool.chmod(0o755)
    monkeypatch.setenv("LD_LIBRARY_PATH", "/tmp/.mount_OLD/usr/lib:/opt/lib")
    monkeypatch.setenv("IMMICH_GO_GUI_ORIG_LD_LIBRARY_PATH", "/opt/lib")
    monkeypatch.delenv("IMMICH_GO_GUI_UNSET_LD_LIBRARY_PATH", raising=False)
    for key in (
        "GITHUB_TOKEN",
        "GH_TOKEN",
        "IMMICH_E2E_API_KEY",
        "IMMICH_GO_GUI_API_KEY",
        "IMMICH_GO_GUI_ADMIN_API_KEY",
    ):
        monkeypatch.setenv(key, f"secret-{key}")
    seen = {}

    monkeypatch.setattr(_FakeDeltaTool, "_returncode", 1)

    def _fake_popen(args, **kwargs):
        seen["env"] = kwargs.get("env")
        return _FakeDeltaTool(args, **kwargs)

    with patch("core.appimage_update.subprocess.Popen", side_effect=_fake_popen):
        staged, staging = _run_delta_update(
            target,
            tool,
            cancel_check=None,
            update_info=None,
            expected_name="Immich-Go-GUI-1.1.0-x86_64.AppImage",
        )
    assert staged is None
    assert staging is None
    assert seen["env"] is not None
    assert seen["env"]["LD_LIBRARY_PATH"] == "/opt/lib"
    assert "IMMICH_GO_GUI_ORIG_LD_LIBRARY_PATH" not in seen["env"]
    for key in (
        "GITHUB_TOKEN",
        "GH_TOKEN",
        "IMMICH_E2E_API_KEY",
        "IMMICH_GO_GUI_API_KEY",
        "IMMICH_GO_GUI_ADMIN_API_KEY",
    ):
        assert key not in seen["env"]


def test_download_file_rejects_oversized_content_length(tmp_path):
    dest = tmp_path / "download.part"
    with patch("core.app_update.requests.get") as get:
        response = get.return_value.__enter__.return_value
        response.status_code = 200
        response.headers = {"content-length": "100"}
        response.iter_content.return_value = iter([b"x" * 10])

        assert not download_file(
            "https://github.com/shitan198u/immich-go-gui/releases/download/v1.2.0/too-big",
            dest,
            max_bytes=16,
        )

    assert not dest.exists()
    response.iter_content.assert_not_called()


def test_download_file_aborts_and_removes_dest_on_stream_overflow(tmp_path):
    dest = tmp_path / "download.part"
    with patch("core.app_update.requests.get") as get:
        response = get.return_value.__enter__.return_value
        response.status_code = 200
        response.headers = {"content-length": "8"}
        response.iter_content.return_value = iter([b"12345", b"67890", b"more"])

        assert not download_file(
            "https://github.com/shitan198u/immich-go-gui/releases/download/v1.2.0/lying-length",
            dest,
            max_bytes=8,
        )

    assert not dest.exists()


@pytest.mark.parametrize("raw_length", ["", "not-a-number", "-5"])
def test_download_file_handles_empty_or_invalid_content_length(tmp_path, raw_length):
    dest = tmp_path / "download.part"
    progress = []
    with patch("core.app_update.requests.get") as get:
        response = get.return_value.__enter__.return_value
        response.status_code = 200
        response.headers = {"content-length": raw_length}
        response.iter_content.return_value = iter([b"ab", b"cd"])

        assert download_file(
            "https://github.com/shitan198u/immich-go-gui/releases/download/v1.2.0/weird-header",
            dest,
            progress_cb=progress.append,
            max_bytes=16,
        )

    assert dest.read_bytes() == b"abcd"
    assert progress == []


@pytest.mark.parametrize(
    ("headers", "expected_progress"),
    [({"content-length": "4"}, [25, 100]), ({}, [])],
    ids=["known-size", "unknown-size"],
)
def test_download_file_streams_to_path(tmp_path, headers, expected_progress):
    dest = tmp_path / "download.part"
    progress = []
    with patch("core.app_update.requests.get") as get:
        response = get.return_value.__enter__.return_value
        response.status_code = 200
        response.headers = headers
        response.iter_content.return_value = iter([b"a", b"", b"bcd"])

        assert download_file(
            "https://github.com/shitan198u/immich-go-gui/releases/download/v1.2.0/file",
            dest,
            progress_cb=progress.append,
        )

    assert dest.read_bytes() == b"abcd"
    assert progress == expected_progress
    get.return_value.__exit__.assert_called_once()


@pytest.mark.parametrize("failure", ["cancelled", "disconnected"])
def test_download_file_stops_on_failure_and_leaves_stream_open(failure):
    cancelled = False

    def cancel_after_first_chunk(_percent):
        nonlocal cancelled
        cancelled = failure == "cancelled"

    def chunks():
        yield b"first"
        if failure == "disconnected":
            raise ConnectionError("transfer interrupted")
        yield b"second"
        pytest.fail("download kept consuming the response after cancellation")

    with io.BytesIO() as dest, patch("core.app_update.requests.get") as get:
        response = get.return_value.__enter__.return_value
        response.status_code = 200
        response.headers = {"content-length": "11"}
        response.iter_content.return_value = chunks()

        assert not download_file(
            "https://github.com/shitan198u/immich-go-gui/releases/download/v1.2.0/file",
            file_obj=dest,
            progress_cb=cancel_after_first_chunk,
            cancel_check=lambda: cancelled,
        )
        assert dest.getvalue() == b"first"

    get.return_value.__exit__.assert_called_once()


@pytest.mark.parametrize("failure", ["partial-download", "replace-error"])
def test_update_appimage_failed_full_download_cleans_staging(tmp_path, failure):
    target = tmp_path / "installed.AppImage"
    target.write_bytes(b"installed version")
    candidate = b"replacement version"
    release = _release([_asset(APPIMAGE_NAME)])

    def download(_url, *, file_obj, **_kwargs):
        if failure == "partial-download":
            file_obj.write(candidate[:4])
            return False
        file_obj.write(candidate)
        return True

    with (
        patch("core.appimage_update.download_file", side_effect=download),
        patch(
            "core.appimage_update.fetch_linux_checksum_manifest",
            return_value={APPIMAGE_NAME: hashlib.sha256(candidate).hexdigest()},
        ),
        patch(
            "core.appimage_update.os.replace", side_effect=PermissionError("denied")
        ) as replace,
    ):
        result = update_appimage(release, environ={"APPIMAGE": str(target)})

    assert not result.ok
    assert not result.relaunch_command
    assert target.read_bytes() == b"installed version"
    assert list(tmp_path.iterdir()) == [target]
    if failure == "partial-download":
        replace.assert_not_called()
    else:
        replace.assert_called_once()


def test_download_file_does_not_create_dest_on_http_error(tmp_path):
    dest = tmp_path / "download.part"
    with patch("core.app_update.requests.get") as get:
        response = get.return_value.__enter__.return_value
        response.status_code = 404
        response.raise_for_status.side_effect = ConnectionError("404 Not Found")

        assert not download_file(
            "https://github.com/shitan198u/immich-go-gui/releases/download/v1.2.0/missing",
            dest,
        )

    assert not dest.exists()


@pytest.mark.skipif(os.name != "posix", reason="POSIX file mode semantics")
def test_full_download_update_stages_with_0600_then_chmod_0755(tmp_path):
    target = tmp_path / "installed.AppImage"
    target.write_bytes(b"old")
    candidate = b"new-appimage"
    release = _release([_asset(APPIMAGE_NAME)])
    seen_modes: list[int] = []
    real_open = os.open

    def _spy_open(path, flags, mode=0o777, *args, **kwargs):
        if str(path).endswith(".part"):
            seen_modes.append(mode)
        return real_open(path, flags, mode, *args, **kwargs)

    def _download(_url, *, file_obj, **_kwargs):
        file_obj.write(candidate)
        return True

    with (
        patch("core.appimage_update.os.open", side_effect=_spy_open),
        patch("core.appimage_update.download_file", side_effect=_download),
        patch(
            "core.appimage_update.fetch_linux_checksum_manifest",
            return_value={APPIMAGE_NAME: hashlib.sha256(candidate).hexdigest()},
        ),
    ):
        result = update_appimage(release, environ={"APPIMAGE": str(target)})

    assert result.ok is True
    assert seen_modes == [0o600]
    assert stat.S_IMODE(target.stat().st_mode) == 0o755


def test_update_appimage_delta_cancel_after_exit_blocks_commit(tmp_path, monkeypatch):
    """A cancel that lands only after the tool has exited must still veto.

    The fake tool finishes on construction, so the poll loop breaks on its
    first ``poll()`` without ever consulting ``cancel_check``; the post-exit
    re-check is the only thing standing between a staged file and commit.
    """
    target = tmp_path / "Immich-Go-GUI-1.1.0-x86_64.AppImage"
    target.write_bytes(b"old")
    target.chmod(0o755)
    release = _release([_asset(APPIMAGE_NAME)])
    _use_fake_delta_tool(monkeypatch, staged_bytes=b"new-bytes")
    # Pre-run check (call 1) passes; the post-exit re-check (call 2) sees
    # the cancellation. No poll-loop iteration runs, so this pins the
    # re-check itself, not the terminate path.
    calls = {"n": 0}

    def _cancel():
        calls["n"] += 1
        return calls["n"] > 1

    with (
        _appimage_info_patch(target),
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
            "core.appimage_update.fetch_linux_checksum_manifest",
            return_value={APPIMAGE_NAME: hashlib.sha256(b"new-bytes").hexdigest()},
        ) as manifest,
        patch("core.appimage_update.download_file") as dl,
    ):
        result = update_appimage(release, environ={}, cancel_check=_cancel)
    assert result.ok is False
    assert target.read_bytes() == b"old"
    manifest.assert_not_called()
    dl.assert_not_called()
    assert sorted(p.name for p in tmp_path.iterdir()) == [target.name]
