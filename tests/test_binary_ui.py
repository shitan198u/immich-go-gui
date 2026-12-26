import os
from unittest.mock import MagicMock, patch

import pytest

from core.binary_manager import BinaryManager, get_version_support
from core.cli_contract import check_binary_help
from core.models import VersionSupport


class TestBinaryManagerWindowsPathResolution:
    """Group B (extended): binary_manager.py Path.resolve() fix — issue #66."""

    def test_check_binary_uses_resolved_path(self, tmp_path):
        """Fix #66: check_binary resolves the binary path before subprocess.run."""
        bm = BinaryManager(base_dir=str(tmp_path), os_name="win32")

        fake_bin = tmp_path / "0.32.0" / "immich-go.exe"
        fake_bin.parent.mkdir(parents=True)
        fake_bin.write_bytes(b"fake")

        meta = {
            "schema_version": 2,
            "selected_version": "0.32.0",
            "manual_path": "",
            "versions": {
                "0.32.0": {
                    "path": str(fake_bin),
                    "gui_tested": True,
                    "support_status": "tested",
                    "sha256": "",
                    "release_url": "",
                }
            },
        }

        with (
            patch("core.binary_manager.subprocess.run") as mock_run,
            patch("core.binary_manager.load_binary_metadata", return_value=meta),
        ):
            mock_result = MagicMock()
            mock_result.stdout = "v0.32.0"
            mock_result.stderr = ""
            mock_run.return_value = mock_result

            _status = bm.check_binary()

        assert mock_run.called
        call_args = mock_run.call_args[0][0]
        assert os.path.isabs(call_args[0]), (
            f"Expected absolute resolved path in subprocess call, got: {call_args[0]!r}"
        )

    def test_verify_extracted_binary_uses_resolved_path(self, tmp_path):
        """Fix #66: verify_extracted_binary resolves path before subprocess.run."""
        bm = BinaryManager(os_name="win32")
        fake_bin = tmp_path / "immich-go.exe"
        fake_bin.write_bytes(b"fake")

        with patch("core.binary_manager.subprocess.run") as mock_run:
            mock_result = MagicMock()
            mock_result.stdout = "v0.32.0"
            mock_result.stderr = ""
            mock_run.return_value = mock_result

            result = bm.verify_extracted_binary(str(fake_bin))

        assert result is True
        call_args = mock_run.call_args[0][0]
        assert os.path.isabs(call_args[0]), (
            f"Expected absolute resolved path, got: {call_args[0]!r}"
        )


def test_version_support_tested():
    assert get_version_support("0.32.0") == VersionSupport.TESTED
    assert get_version_support("v0.32.0") == VersionSupport.TESTED


def test_version_support_unsupported_old():
    assert get_version_support("0.31.0") == VersionSupport.UNSUPPORTED_OLD


def test_version_support_untested_new():
    assert get_version_support("0.33.0") == VersionSupport.UNTESTED_NEW


def test_update_decision_allows_tested_version():
    manager = BinaryManager()

    decision = manager.evaluate_update(
        current_version="0.31.0",
        latest_version="0.32.0",
        allow_untested=False,
        release_notes="",
    )

    assert decision.allowed is True
    assert decision.requires_confirmation is True


def test_update_decision_blocks_untested_by_default():
    manager = BinaryManager()

    decision = manager.evaluate_update(
        current_version="0.32.0",
        latest_version="0.33.0",
        allow_untested=False,
        release_notes="",
    )

    assert decision.allowed is False


def test_update_decision_allows_untested_when_enabled():
    manager = BinaryManager()

    decision = manager.evaluate_update(
        current_version="0.32.0",
        latest_version="0.33.0",
        allow_untested=True,
        release_notes="",
    )

    assert decision.allowed is True
    assert decision.requires_confirmation is True


def test_binary_manager_downgrade_prevention():
    from core.binary_manager import BinaryManager

    bm = BinaryManager()
    decision = bm.evaluate_update(current_version="0.33.0", latest_version="0.32.0")
    assert decision.allowed is False
    assert "newer version" in decision.message


def test_binary_manager_get_release_asset_url(monkeypatch):
    from core.binary_manager import BinaryManager

    bm = BinaryManager(os_name="linux", arch="x86_64")

    import json

    class MockResponse:
        status_code = 200
        headers: dict = {}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def iter_content(self, chunk_size=65536):
            payload = {
                "assets": [
                    {
                        "name": "immich-go_0.32.0_linux_x86_64.tar.gz",
                        "browser_download_url": "https://github.com/simulot/immich-go/releases/download/v0.32.0/immich-go_0.32.0_linux_x86_64.tar.gz",
                    }
                ]
            }
            yield json.dumps(payload).encode("utf-8")

    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.setattr(
        "requests.get",
        lambda url, timeout=10, allow_redirects=False, stream=False: MockResponse(),
    )
    url = bm.get_release_asset_url("0.32.0")
    assert "immich-go_0.32.0_linux_x86_64.tar.gz" in url


def test_binary_manager_get_download_url_matches_upstream_asset_naming():
    from core.binary_manager import BinaryManager

    assert (
        BinaryManager(os_name="linux", arch="x86_64").get_download_url("0.32.0")
        == "https://github.com/simulot/immich-go/releases/download/v0.32.0/immich-go_Linux_x86_64.tar.gz"
    )
    assert (
        BinaryManager(os_name="win32", arch="amd64").get_download_url("0.32.0")
        == "https://github.com/simulot/immich-go/releases/download/v0.32.0/immich-go_Windows_x86_64.zip"
    )
    assert (
        BinaryManager(os_name="darwin", arch="arm64").get_download_url("0.32.0")
        == "https://github.com/simulot/immich-go/releases/download/v0.32.0/immich-go_Darwin_arm64.tar.gz"
    )


def test_binary_manager_sends_github_token_when_present(monkeypatch):
    from core.binary_manager import BinaryManager

    seen_headers: list[dict | None] = []

    class MockResponse:
        status_code = 200
        headers: dict = {}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def iter_content(self, chunk_size=65536):
            yield b'{"assets": []}'

    def _fake_get(_url, timeout=10, headers=None, allow_redirects=False, stream=False):
        assert allow_redirects is False
        seen_headers.append(headers)
        return MockResponse()

    monkeypatch.setenv("GITHUB_TOKEN", "ghp_test_token")
    monkeypatch.setattr("requests.get", _fake_get)
    bm = BinaryManager(os_name="linux", arch="x86_64")
    bm._fetch_release_json("0.32.0")
    assert seen_headers and seen_headers[0]["Authorization"] == "Bearer ghp_test_token"


def test_binary_manager_strips_auth_header_on_cross_host_redirect(monkeypatch):
    from core.binary_manager import GITHUB_DOWNLOAD_HOSTS, github_safe_get

    seen: list[tuple[str, dict | None]] = []

    class _Redirect:
        status_code = 302
        headers = {"Location": "https://objects.githubusercontent.com/asset"}

        def close(self):
            pass

    class _Final:
        status_code = 200
        headers = {}

    def _fake_get(url, timeout=15, headers=None, allow_redirects=False, stream=False):
        assert allow_redirects is False
        seen.append((url, headers))
        return _Redirect() if len(seen) == 1 else _Final()

    res = github_safe_get(
        "https://github.com/simulot/immich-go/releases/download/v0.32.0/a",
        allowed_hosts=GITHUB_DOWNLOAD_HOSTS,
        http_get=_fake_get,
        headers={
            "Authorization": "Bearer secret",
            "Accept": "application/octet-stream",
        },
    )
    assert res.status_code == 200
    assert seen[0][1] is not None and "Authorization" in seen[0][1]
    assert seen[1][1] is not None and "Authorization" not in seen[1][1]


def test_binary_manager_chmod_no_follow_rejects_symlink(tmp_path):
    import os

    from core.binary_manager import _chmod_no_follow

    if os.name != "posix":
        pytest.skip("POSIX symlink test")
    target = tmp_path / "real"
    target.write_text("x", encoding="utf-8")
    target.chmod(0o644)
    link = tmp_path / "link"
    link.symlink_to(target)
    with pytest.raises(OSError):
        _chmod_no_follow(str(link), 0o755)
    assert (target.stat().st_mode & 0o777) == 0o644


@pytest.mark.parametrize("initial_mode", [0o000, 0o200])
def test_binary_manager_repairs_unreadable_owned_binary_permissions(
    tmp_path, monkeypatch, initial_mode
):
    import os
    import stat

    from core.binary_manager import BinaryManager

    if os.name != "posix":
        pytest.skip("POSIX permission semantics")
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        pytest.skip("root ignores mode 0000/0200 read checks")

    binary = tmp_path / "0.32.0" / "immich-go"
    binary.parent.mkdir(parents=True)
    binary.write_text("#!/bin/sh\necho immich-go version 0.32.0\n", encoding="utf-8")
    os.chmod(binary, initial_mode)
    try:
        bm = BinaryManager(base_dir=str(tmp_path), os_name="linux", arch="x86_64")
        bm.select_version("0.32.0", str(binary), sha256="dummy")
        monkeypatch.setattr(
            "core.binary_manager.subprocess.run",
            lambda *_a, **_k: MagicMock(stdout="immich-go version 0.32.0\n", stderr=""),
        )

        # check_binary path
        status = bm.check_binary()
        assert status.version_text == "0.32.0"
        assert stat.S_IMODE(binary.stat().st_mode) == 0o755

        # verify_extracted_binary path
        os.chmod(binary, initial_mode)
        assert (
            bm.verify_extracted_binary(str(binary), expected_version="0.32.0") is True
        )
        assert stat.S_IMODE(binary.stat().st_mode) == 0o755

        # FIFO must fail fast without blocking on open
        if initial_mode == 0o000 and hasattr(os, "mkfifo"):
            from core.binary_manager import _chmod_no_follow

            fifo = tmp_path / "named_pipe"
            os.mkfifo(fifo, 0o600)
            with pytest.raises(OSError, match="non-regular"):
                _chmod_no_follow(str(fifo), 0o755)
    finally:
        if binary.exists():
            os.chmod(binary, 0o755)


def test_binary_manager_verify_extracted_binary(tmp_path):
    from core.binary_manager import BinaryManager

    bm = BinaryManager()
    # Nonexistent file
    assert bm.verify_extracted_binary(str(tmp_path / "nonexistent")) is False


def test_binary_manager_download_and_install_cancellation(tmp_path):
    """Fix 1.3: download_and_install respects cancellation and cleans up temp files."""
    from core.binary_manager import BinaryManager

    bm = BinaryManager(base_dir=str(tmp_path))

    # Mock get_release_asset_url to return a valid GitHub URL
    with patch.object(
        bm,
        "get_release_asset_url",
        return_value="https://github.com/simulot/immich-go/releases/download/v0.32.0/immich-go.tar.gz",
    ):
        # Mock requests.get to return a streaming dummy response
        mock_res = MagicMock()
        mock_res.headers = {"content-length": "100"}
        mock_res.iter_content.return_value = [b"dummy data chunk"]
        mock_res.__enter__.return_value = mock_res

        with patch("requests.get", return_value=mock_res):
            success, msg = bm.download_and_install(
                version="0.32.0",
                cancel_check=lambda: True,  # cancel immediately
            )
            assert success is False
            assert "cancelled" in msg.lower()

    # Ensure no leftover temp archive or binary exists
    v_dir = tmp_path / "0.32.0"
    assert list(v_dir.glob(".*")) == []


def _make_tar_gz_archive(content: bytes = b"#!/bin/sh\necho 0.32.0\n") -> bytes:
    import io
    import tarfile

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        data = content
        info = tarfile.TarInfo(name="immich-go")
        info.size = len(data)
        info.mode = 0o755
        tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def test_binary_manager_checksum_verification_pass(tmp_path):
    from core.binary_manager import BinaryManager, calculate_sha256

    archive_bytes = _make_tar_gz_archive()
    archive_name = "immich-go_0.32.0_linux_x86_64.tar.gz"
    url = (
        f"https://github.com/simulot/immich-go/releases/download/v0.32.0/{archive_name}"
    )
    checksums = {archive_name: calculate_sha256(archive_bytes)}

    bm = BinaryManager(base_dir=str(tmp_path), os_name="linux", arch="x86_64")

    mock_res = MagicMock()
    mock_res.headers = {"content-length": str(len(archive_bytes))}
    mock_res.iter_content.return_value = [archive_bytes]
    mock_res.__enter__.return_value = mock_res

    with (
        patch.object(bm, "get_release_asset_url", return_value=url),
        patch.object(bm, "fetch_checksums", return_value=checksums),
        patch("requests.get", return_value=mock_res),
        patch.object(bm, "verify_extracted_binary", return_value=True),
    ):
        success, msg = bm.download_and_install(version="0.32.0")
        assert success is True
        assert "Successfully installed" in msg


def test_binary_manager_checksum_verification_fail(tmp_path):
    from core.binary_manager import BinaryManager

    archive_bytes = _make_tar_gz_archive()
    archive_name = "immich-go_0.32.0_linux_x86_64.tar.gz"
    url = (
        f"https://github.com/simulot/immich-go/releases/download/v0.32.0/{archive_name}"
    )
    checksums = {
        archive_name: "0000000000000000000000000000000000000000000000000000000000000000"
    }

    bm = BinaryManager(base_dir=str(tmp_path), os_name="linux", arch="x86_64")

    mock_res = MagicMock()
    mock_res.headers = {"content-length": str(len(archive_bytes))}
    mock_res.iter_content.return_value = [archive_bytes]
    mock_res.__enter__.return_value = mock_res

    with (
        patch.object(bm, "get_release_asset_url", return_value=url),
        patch.object(bm, "fetch_checksums", return_value=checksums),
        patch("requests.get", return_value=mock_res),
    ):
        success, msg = bm.download_and_install(version="0.32.0")
        assert success is False
        assert "checksum verification failed" in msg.lower()


def test_binary_manager_checksum_missing_checksums_txt(tmp_path):
    from core.binary_manager import BinaryManager

    archive_bytes = _make_tar_gz_archive()
    archive_name = "immich-go_0.32.0_linux_x86_64.tar.gz"
    url = (
        f"https://github.com/simulot/immich-go/releases/download/v0.32.0/{archive_name}"
    )

    bm = BinaryManager(base_dir=str(tmp_path), os_name="linux", arch="x86_64")

    mock_res = MagicMock()
    mock_res.headers = {"content-length": str(len(archive_bytes))}
    mock_res.iter_content.return_value = [archive_bytes]
    mock_res.__enter__.return_value = mock_res

    with (
        patch.object(bm, "get_release_asset_url", return_value=url),
        patch.object(bm, "fetch_checksums", return_value={}),
        patch("requests.get", return_value=mock_res),
    ):
        success, msg = bm.download_and_install(version="0.32.0")
        assert success is False
        assert "checksums.txt" in msg.lower()


def test_binary_manager_checksum_tampered_archive(tmp_path):
    from core.binary_manager import BinaryManager, calculate_sha256

    good_bytes = _make_tar_gz_archive(b"good binary")
    tampered_bytes = _make_tar_gz_archive(b"tampered binary")
    archive_name = "immich-go_0.32.0_linux_x86_64.tar.gz"
    url = (
        f"https://github.com/simulot/immich-go/releases/download/v0.32.0/{archive_name}"
    )
    checksums = {archive_name: calculate_sha256(good_bytes)}

    bm = BinaryManager(base_dir=str(tmp_path), os_name="linux", arch="x86_64")

    mock_res = MagicMock()
    mock_res.headers = {"content-length": str(len(tampered_bytes))}
    mock_res.iter_content.return_value = [tampered_bytes]
    mock_res.__enter__.return_value = mock_res

    with (
        patch.object(bm, "get_release_asset_url", return_value=url),
        patch.object(bm, "fetch_checksums", return_value=checksums),
        patch("requests.get", return_value=mock_res),
    ):
        success, msg = bm.download_and_install(version="0.32.0")
        assert success is False
        assert "checksum verification failed" in msg.lower()


def test_check_binary_help_all_11_tabs(tmp_path, monkeypatch):
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        result = MagicMock()
        result.returncode = 0
        result.stdout = "Flags:\n      --dry-run\n      --server string\n"
        result.stderr = ""
        return result

    monkeypatch.setattr("core.cli_contract.subprocess.run", fake_run)
    check_binary_help(tmp_path / "immich-go")
    assert len(calls) == 11


def test_load_binary_metadata_migration_non_dict_record(tmp_path):
    """Regression test: load_binary_metadata handles non-dict version entries during migration."""
    import json

    from core.binary_manager import load_binary_metadata

    metadata_path = tmp_path / "metadata.json"

    # Create a metadata file with schema_version 1 (or missing)
    # where 'versions' contains both a dict record and a non-dict (string) record
    corrupt_meta = {
        "schema_version": 1,
        "selected_version": "0.32.0",
        "manual_path": "",
        "versions": {
            "0.32.0": {
                "path": "/some/path/immich-go",
                "downloaded_at": "2024-01-01T00:00:00Z",
            },
            "0.31.0": "some-string-value",  # Non-dict entry
        },
    }

    with open(metadata_path, "w", encoding="utf-8") as f:
        json.dump(corrupt_meta, f)

    # This should not raise AttributeError
    result = load_binary_metadata(str(metadata_path))

    # Verify migration completed
    assert result["schema_version"] == 2

    # Verify dict record got defaults applied
    assert "gui_tested" in result["versions"]["0.32.0"]
    assert "support_status" in result["versions"]["0.32.0"]
    assert "sha256" in result["versions"]["0.32.0"]
    assert "release_url" in result["versions"]["0.32.0"]

    # Verify non-dict entry was left as-is (not modified, no crash)
    assert result["versions"]["0.31.0"] == "some-string-value"


def test_binary_ui_check_for_updates_async(qapp, monkeypatch):
    from PySide6.QtCore import QThreadPool
    from PySide6.QtWidgets import QApplication

    from core.models import BinaryStatus
    from gui.mixins.binary_ui import BinaryUIMixin

    class _Btn:
        def __init__(self):
            self.enabled = True
            self.text = "Check for Updates"

        def setEnabled(self, v):
            self.enabled = v

        def setText(self, t):
            self.text = t

    class _Host(BinaryUIMixin):
        def __init__(self, manager):
            self.binary_manager = manager
            self.btn_check_updates = _Btn()
            self.current_version = "0.32.0"
            self.check_calls = 0

        def check_binary_version(self):
            self.check_calls += 1

    bm = MagicMock()
    bm.check_binary.return_value = BinaryStatus(
        state="ok",
        card_text="Binary: 0.32.0 (tested)",
        version_text="0.32.0",
        support=VersionSupport.TESTED,
    )
    bm.get_latest_version.return_value = "0.32.0"

    info_mock = MagicMock()
    monkeypatch.setattr("gui.mixins.binary_ui.QMessageBox.information", info_mock)

    host = _Host(bm)
    host.check_for_updates()
    QThreadPool.globalInstance().waitForDone()
    QApplication.processEvents()

    assert host.btn_check_updates.enabled is True
    assert host.btn_check_updates.text == "Check for Updates"
    assert host.check_calls == 1
    bm.get_latest_version.assert_called_once()
    bm.get_release_notes.assert_not_called()
    info_mock.assert_called_once()


def test_binary_manager_subprocess_scrubs_tokens(tmp_path, monkeypatch):
    from core.binary_manager import BinaryManager

    monkeypatch.setenv("GITHUB_TOKEN", "ghs_secret_1")
    monkeypatch.setenv("GH_TOKEN", "ghp_secret_2")
    monkeypatch.setenv("IMMICH_GO_GUI_API_KEY", "immich_secret_3")
    monkeypatch.setenv("KEEP_BENIGN_VAR", "ok")

    bin_path = tmp_path / ("immich-go.exe" if os.name == "nt" else "immich-go")
    bin_path.write_text("stub", encoding="utf-8")

    observed_envs: list[dict[str, str]] = []

    def fake_run(cmd, **kwargs):
        observed_envs.append(dict(kwargs.get("env") or {}))
        res = MagicMock()
        res.stdout = "immich-go version 0.32.0"
        res.stderr = ""
        res.returncode = 0
        return res

    bm = BinaryManager(base_dir=str(tmp_path))
    with (
        patch.object(bm, "resolve_binary_path", return_value=str(bin_path)),
        patch("core.binary_manager.subprocess.run", side_effect=fake_run),
    ):
        status = bm.check_binary()
        assert status.state == "ok"
        assert bm.verify_extracted_binary(str(bin_path)) is True

    assert len(observed_envs) == 2
    for env in observed_envs:
        assert "GITHUB_TOKEN" not in env
        assert "GH_TOKEN" not in env
        assert "IMMICH_GO_GUI_API_KEY" not in env
        assert env.get("KEEP_BENIGN_VAR") == "ok"


def test_clean_version_rejects_path_traversal():
    from core.binary_manager import clean_version

    assert clean_version("../1.0.0") == ""
    assert clean_version("0.32.0") == "0.32.0"
    assert clean_version("v0.32.0") == "0.32.0"
    assert clean_version("0.32.0, built with go1.22") == "0.32.0"
    assert clean_version("0.32.0/../evil") == ""
    assert clean_version("0.32.0-beta.1") == "0.32.0-beta.1"


def test_parse_version_output_preserves_multi_hyphen_prerelease():
    from core.binary_manager import clean_version, parse_version_output

    assert parse_version_output("immich-go version 0.33.0-rc-1") == "0.33.0-rc-1"
    assert parse_version_output("immich-go version 0.33.0-rc") == "0.33.0-rc"
    assert parse_version_output("immich-go version 0.32.0abc") == ""
    assert parse_version_output("immich-go version 0.32.0_linux") == ""
    assert parse_version_output("v0.32.0") == "0.32.0"
    assert clean_version("vv") == ""
    assert clean_version("v") == ""


def test_verify_extracted_binary_enforces_expected_version(tmp_path):
    from core.binary_manager import BinaryManager

    bm = BinaryManager(base_dir=str(tmp_path))
    bin_path = tmp_path / "immich-go"
    bin_path.write_text("stub", encoding="utf-8")

    def _run(cmd, **kwargs):
        res = MagicMock()
        res.stdout = "immich-go version 0.31.0"
        res.stderr = ""
        res.returncode = 0
        return res

    with patch("core.binary_manager.subprocess.run", side_effect=_run):
        assert (
            bm.verify_extracted_binary(str(bin_path), expected_version="0.32.0")
            is False
        )
        assert bm.verify_extracted_binary(str(bin_path)) is True

    def _empty_run(cmd, **kwargs):
        res = MagicMock()
        res.stdout = ""
        res.stderr = ""
        res.returncode = 0
        return res

    with patch("core.binary_manager.subprocess.run", side_effect=_empty_run):
        assert (
            bm.verify_extracted_binary(str(bin_path), expected_version="invalid")
            is False
        )


def test_download_and_install_rejects_wrong_version(tmp_path):
    from core.binary_manager import BinaryManager, calculate_sha256

    archive_bytes = _make_tar_gz_archive()
    archive_name = "immich-go_0.32.0_linux_x86_64.tar.gz"
    url = (
        f"https://github.com/simulot/immich-go/releases/download/v0.32.0/{archive_name}"
    )
    checksums = {archive_name: calculate_sha256(archive_bytes)}

    bm = BinaryManager(base_dir=str(tmp_path), os_name="linux", arch="x86_64")
    mock_res = MagicMock()
    mock_res.headers = {"content-length": str(len(archive_bytes))}
    mock_res.iter_content.return_value = [archive_bytes]
    mock_res.__enter__.return_value = mock_res

    with (
        patch.object(bm, "get_release_asset_url", return_value=url),
        patch.object(bm, "fetch_checksums", return_value=checksums),
        patch("requests.get", return_value=mock_res),
        patch.object(bm, "verify_extracted_binary", return_value=False) as verify,
    ):
        success, msg = bm.download_and_install(version="0.32.0")

    assert success is False
    assert "failed post-install verification" in msg
    verify.assert_called_once_with(verify.call_args.args[0], expected_version="0.32.0")
    assert not (tmp_path / "0.32.0" / "immich-go").exists()
    assert list((tmp_path / "0.32.0").glob(".*")) == []


def test_download_and_install_ignores_planted_download_tmp_symlink(tmp_path):
    from core.binary_manager import BinaryManager, calculate_sha256

    archive_bytes = _make_tar_gz_archive()
    archive_name = "immich-go_0.32.0_linux_x86_64.tar.gz"
    url = (
        f"https://github.com/simulot/immich-go/releases/download/v0.32.0/{archive_name}"
    )
    checksums = {archive_name: calculate_sha256(archive_bytes)}

    bm = BinaryManager(base_dir=str(tmp_path), os_name="linux", arch="x86_64")
    version_dir = tmp_path / "0.32.0"
    version_dir.mkdir(parents=True)
    victim = tmp_path / "victim.txt"
    victim.write_text("keep me", encoding="utf-8")
    try:
        (version_dir / "download.tmp").symlink_to(victim)
    except OSError:
        pytest.skip("symlinks unavailable on this platform/privilege level")

    mock_res = MagicMock()
    mock_res.headers = {"content-length": str(len(archive_bytes))}
    mock_res.iter_content.return_value = [archive_bytes]
    mock_res.__enter__.return_value = mock_res

    with (
        patch.object(bm, "get_release_asset_url", return_value=url),
        patch.object(bm, "fetch_checksums", return_value=checksums),
        patch("requests.get", return_value=mock_res),
        patch.object(bm, "verify_extracted_binary", return_value=True),
    ):
        success, msg = bm.download_and_install(version="0.32.0")

    assert success is True
    assert victim.read_text(encoding="utf-8") == "keep me"
    assert (version_dir / "download.tmp").is_symlink()
    assert list(version_dir.glob(".*")) == []


def test_download_and_install_rejects_oversized_archive(tmp_path, monkeypatch):
    from core import binary_manager
    from core.binary_manager import BinaryManager

    monkeypatch.setattr(binary_manager, "MAX_BINARY_ARCHIVE_BYTES", 10)
    bm = BinaryManager(base_dir=str(tmp_path), os_name="linux", arch="x86_64")
    mock_res = MagicMock()
    mock_res.headers = {"content-length": "11"}
    mock_res.__enter__.return_value = mock_res

    with (
        patch.object(
            bm,
            "get_release_asset_url",
            return_value="https://github.com/simulot/immich-go/releases/download/v0.32.0/a.tar.gz",
        ),
        patch("requests.get", return_value=mock_res),
    ):
        success, msg = bm.download_and_install(version="0.32.0")

    assert success is False
    assert "maximum allowed size" in msg


def test_download_and_install_mkstemp_failure_returns_false(tmp_path, monkeypatch):
    """mkstemp OSError must return (False, ...) so InstallWorker can emit."""
    from core import binary_manager
    from core.binary_manager import BinaryManager

    def _boom(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(binary_manager.tempfile, "mkstemp", _boom)
    bm = BinaryManager(base_dir=str(tmp_path), os_name="linux", arch="x86_64")
    success, msg = bm.download_and_install(version="0.32.0")
    assert success is False
    assert "disk full" in msg


def test_save_binary_metadata_leaves_no_tmp_residue(tmp_path):
    from core.binary_manager import save_binary_metadata

    path = tmp_path / "metadata.json"
    save_binary_metadata({"schema_version": 2}, str(path))
    save_binary_metadata({"schema_version": 2, "n": 2}, str(path))

    assert path.exists()
    assert list(tmp_path.glob("*.tmp")) == []
    assert list(tmp_path.glob(".*.tmp")) == []
    assert [p.name for p in tmp_path.iterdir()] == ["metadata.json"]


def test_update_binary_reentrancy_guard(qapp, monkeypatch):
    from gui.mixins.binary_ui import BinaryUIMixin

    class _Host(BinaryUIMixin):
        def __init__(self):
            self.binary_manager = MagicMock()

        def _update_binary_impl(self, version=None, force_download=False):
            # Simulate a second call while the first is still "active".
            assert self.update_binary("0.32.0") is False
            return True

    host = _Host()
    assert host.update_binary("0.32.0") is True
    assert getattr(host, "_binary_update_active", False) is False


def test_download_and_install_second_mkstemp_failure_closes_first_fd(
    tmp_path, monkeypatch
):
    import os

    from core import binary_manager
    from core.binary_manager import BinaryManager

    real_mkstemp = binary_manager.tempfile.mkstemp
    created_fds: list[int] = []
    calls = {"n": 0}

    def _fail_second(*a, **k):
        calls["n"] += 1
        if calls["n"] == 2:
            raise OSError("no temp slots")
        fd, name = real_mkstemp(*a, **k)
        created_fds.append(fd)
        return fd, name

    monkeypatch.setattr(binary_manager.tempfile, "mkstemp", _fail_second)
    bm = BinaryManager(base_dir=str(tmp_path), os_name="linux", arch="x86_64")
    success, msg = bm.download_and_install(version="0.32.0")
    assert success is False
    assert "no temp slots" in msg
    assert len(created_fds) == 1
    with pytest.raises(OSError):
        os.fstat(created_fds[0])
    assert list((tmp_path / "0.32.0").glob(".*")) == []


def test_download_and_install_streaming_chunk_and_extract_caps(tmp_path, monkeypatch):
    from core import binary_manager
    from core.binary_manager import BinaryManager, calculate_sha256

    archive_bytes = _make_tar_gz_archive(b"#!/bin/sh\necho 0.32.0\n" + b"#" * 64)
    archive_name = "immich-go_0.32.0_linux_x86_64.tar.gz"
    url = (
        f"https://github.com/simulot/immich-go/releases/download/v0.32.0/{archive_name}"
    )
    checksums = {archive_name: calculate_sha256(archive_bytes)}

    bm = BinaryManager(base_dir=str(tmp_path), os_name="linux", arch="x86_64")
    mock_res = MagicMock()
    mock_res.headers = {"content-length": ""}  # missing/empty header
    mock_res.iter_content.return_value = [archive_bytes]
    mock_res.__enter__.return_value = mock_res

    # Compressed chunk cap (when content-length is missing/empty)
    monkeypatch.setattr(binary_manager, "MAX_BINARY_ARCHIVE_BYTES", 10)
    with (
        patch.object(bm, "get_release_asset_url", return_value=url),
        patch("requests.get", return_value=mock_res),
    ):
        success, msg = bm.download_and_install(version="0.32.0")
    assert success is False
    assert "maximum allowed size" in msg

    # Decompressed binary cap
    monkeypatch.setattr(binary_manager, "MAX_BINARY_ARCHIVE_BYTES", 1024 * 1024)
    monkeypatch.setattr(binary_manager, "MAX_BINARY_EXTRACTED_BYTES", 16)
    mock_res.iter_content.return_value = [archive_bytes]
    with (
        patch.object(bm, "get_release_asset_url", return_value=url),
        patch.object(bm, "fetch_checksums", return_value=checksums),
        patch("requests.get", return_value=mock_res),
    ):
        success, msg = bm.download_and_install(version="0.32.0")
    assert success is False
    assert "Extracted binary exceeds" in msg
    assert list((tmp_path / "0.32.0").glob(".*")) == []


def test_fetch_checksums_preserves_paths_and_rejects_conflicting_entries(tmp_path):
    from core.app_update import parse_sha256_manifest
    from core.binary_manager import BinaryManager

    exact_hash = "a" * 64
    sub_hash = "b" * 64
    alt_hash = "c" * 64
    archive = "immich-go_Linux_x86_64.tar.gz"
    manifest = (
        f"{exact_hash}  {archive}\n"
        f"{sub_hash}  sub/{archive}\n"
        f"{alt_hash}  conflict.tar.gz\n"
        f"{sub_hash}  ./conflict.tar.gz\n"
        f"{sub_hash}  only_sub/nested.tar.gz\n"
    )

    bm = BinaryManager(base_dir=str(tmp_path), os_name="linux", arch="x86_64")
    mock_res = MagicMock()
    mock_res.headers = {"content-length": str(len(manifest))}
    mock_res.iter_content.return_value = [manifest.encode("utf-8")]
    mock_res.__enter__.return_value = mock_res

    with (
        patch.object(
            bm,
            "get_checksums_url",
            return_value="https://github.com/simulot/immich-go/releases/download/v0.32.0/checksums.txt",
        ),
        patch("requests.get", return_value=mock_res),
    ):
        checksums = bm.fetch_checksums("0.32.0")

    assert checksums[archive] == exact_hash
    assert checksums[f"sub/{archive}"] == sub_hash
    assert "conflict.tar.gz" not in checksums
    assert "nested.tar.gz" not in checksums
    assert checksums["only_sub/nested.tar.gz"] == sub_hash

    # Default basename mode (AppImage) also rejects conflicting basenames.
    basename_entries = parse_sha256_manifest(
        f"{exact_hash}  {archive}\n{sub_hash}  sub/{archive}\n"
    )
    assert archive not in basename_entries
