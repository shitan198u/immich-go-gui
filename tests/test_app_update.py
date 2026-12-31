"""Unit tests for GUI application update checks."""

from unittest.mock import MagicMock, patch

import pytest
from PySide6.QtWidgets import QMessageBox

from core.app_update import (
    GuiReleaseAsset,
    GuiReleaseInfo,
    clean_gui_release_version,
    extract_base_semver,
    get_latest_gui_release,
    is_parseable_semver,
    is_update_available,
)
from core.appimage_update import AppImageUpdateResult
from gui.mixins.app_update import AppUpdateMixin, clean_display_version


def _drain_update_check() -> None:
    """Wait for the off-thread update check to finish and deliver its result."""
    from PySide6.QtCore import QThreadPool
    from PySide6.QtWidgets import QApplication

    QThreadPool.globalInstance().waitForDone()
    QApplication.processEvents()


def test_is_update_available_compares_versions():
    assert is_update_available("1.0.0", "1.1.0") is True
    assert is_update_available("1.1.0", "1.1.0") is False
    assert is_update_available("v1.2.0", "1.1.9") is False


def test_is_update_available_handles_dev_suffix():
    assert is_update_available("1.4.3-dev", "1.4.3") is False
    assert is_update_available("1.4.3-dev", "1.5.0") is True
    assert is_update_available("1.4.3-dev", "1.4.2") is False


def test_extract_base_semver():
    assert extract_base_semver("1.4.3-dev") == "1.4.3"
    assert extract_base_semver("v1.2.0") == "1.2.0"
    assert extract_base_semver("1.0.0-rc1") == "1.0.0"
    assert extract_base_semver("dev") == "dev"


def test_clean_gui_release_version_empty_after_prefix():
    assert clean_gui_release_version("v") == ""
    assert clean_gui_release_version("vv") == ""
    assert clean_gui_release_version("immich-go-gui-") == ""
    assert clean_gui_release_version("immich-go-gui-vv") == ""
    assert clean_gui_release_version("v../1.0.0") == ""
    assert clean_gui_release_version("../1.0.0") == ""
    assert is_parseable_semver("v") is False
    assert is_parseable_semver("immich-go-gui-") is False
    assert clean_gui_release_version("dev") == "dev"


def test_clean_gui_release_version_strips_release_please_tag():
    assert clean_gui_release_version("immich-go-gui-v1.2.0") == "1.2.0"
    assert clean_gui_release_version("v1.2.1") == "1.2.1"


def test_clean_gui_release_version_preserves_multi_hyphen_prerelease_and_build():
    assert clean_gui_release_version("1.2.3-rc-1") == "1.2.3-rc-1"
    assert clean_gui_release_version("immich-go-gui-v1.2.3-rc-1") == "1.2.3-rc-1"
    assert clean_gui_release_version("1.2.3+build.1") == "1.2.3+build.1"
    assert clean_gui_release_version("1.2.3-rc-1+build.1") == "1.2.3-rc-1+build.1"


def test_is_update_available_dev_build_never_reports_update():
    assert is_parseable_semver("dev") is False
    assert is_update_available("dev", "1.2.0") is False
    assert is_update_available("dev", "immich-go-gui-v1.2.0") is False


@patch("core.app_update.requests.get")
def test_get_latest_gui_release_parses_release_please_tag(mock_get):
    import json

    payload = {
        "tag_name": "immich-go-gui-v1.2.0",
        "html_url": "https://github.com/shitan198u/immich-go-gui/releases/tag/immich-go-gui-v1.2.0",
        "assets": [
            {
                "name": "Immich-Go-GUI-1.2.0-x86_64.AppImage",
                "browser_download_url": "https://github.com/shitan198u/immich-go-gui/releases/download/immich-go-gui-v1.2.0/Immich-Go-GUI-1.2.0-x86_64.AppImage",
                "size": 12345,
            },
            {
                "name": "Immich-Go-GUI-1.2.0-linux-SHA256SUMS.txt",
                "browser_download_url": "https://objects.githubusercontent.com/Immich-Go-GUI-1.2.0-linux-SHA256SUMS.txt",
                "size": 512,
            },
        ],
    }
    resp = MagicMock(status_code=200, headers={})
    resp.iter_content.return_value = [json.dumps(payload).encode("utf-8")]
    resp.raise_for_status = MagicMock()
    mock_get.return_value.__enter__.return_value = resp

    release = get_latest_gui_release()
    assert release is not None
    assert release.version == "1.2.0"
    assert [a.name for a in release.assets] == [
        "Immich-Go-GUI-1.2.0-x86_64.AppImage",
        "Immich-Go-GUI-1.2.0-linux-SHA256SUMS.txt",
    ]
    from core.app_update import find_appimage_asset

    assert find_appimage_asset(release, "1.2.0") is not None


class _StatusLabel:
    def __init__(self):
        self._text = ""

    def setText(self, text):
        self._text = text

    def text(self):
        return self._text

    def setStyleSheet(self, _style):
        pass


class _UpdateHost(AppUpdateMixin):
    def __init__(self):
        self.lbl_app_update_status = _StatusLabel()


def test_check_for_application_updates_up_to_date(qapp, monkeypatch):
    host = _UpdateHost()
    monkeypatch.setattr(
        "gui.mixins.app_update._gui_version",
        lambda: "1.2.0",
    )
    monkeypatch.setattr(
        "gui.mixins.app_update.get_latest_gui_release",
        lambda: GuiReleaseInfo(
            tag="v1.2.0",
            version="1.2.0",
            html_url="https://example.com/release",
        ),
    )
    monkeypatch.setattr("gui.mixins.app_update.QMessageBox", MagicMock())
    host.check_for_application_updates()
    _drain_update_check()
    assert host.lbl_app_update_status.text().startswith("Up to date")
    assert host.app_update_status_state() == "ok"


def test_check_for_application_updates_available(qapp, monkeypatch):
    host = _UpdateHost()
    monkeypatch.setattr(
        "gui.mixins.app_update._gui_version",
        lambda: "1.1.0",
    )
    monkeypatch.setattr(
        "gui.mixins.app_update.get_latest_gui_release",
        lambda: GuiReleaseInfo(
            tag="v1.2.0",
            version="1.2.0",
            html_url="https://example.com/release",
        ),
    )
    monkeypatch.setattr("gui.mixins.app_update.QMessageBox", MagicMock())
    host.check_for_application_updates()
    _drain_update_check()
    assert host.app_update_status_state() == "warn"


def test_check_for_application_updates_dev_build(qapp, monkeypatch):
    host = _UpdateHost()
    monkeypatch.setattr(
        "gui.mixins.app_update._gui_version",
        lambda: "dev",
    )
    monkeypatch.setattr(
        "gui.mixins.app_update.get_latest_gui_release",
        lambda: GuiReleaseInfo(
            tag="immich-go-gui-v1.2.0",
            version="1.2.0",
            html_url="https://example.com/release",
        ),
    )
    monkeypatch.setattr("gui.mixins.app_update.QMessageBox", MagicMock())
    host.check_for_application_updates()
    _drain_update_check()
    assert host.lbl_app_update_status.text().startswith("Development build")
    assert "1.2.0" in host.lbl_app_update_status.text()
    assert host.app_update_status_state() == "default"


def test_check_for_application_updates_semver_dev_build_up_to_date(qapp, monkeypatch):
    host = _UpdateHost()
    monkeypatch.setattr(
        "gui.mixins.app_update._gui_version",
        lambda: "1.4.3-dev",
    )
    monkeypatch.setattr(
        "gui.mixins.app_update.get_latest_gui_release",
        lambda: GuiReleaseInfo(
            tag="v1.4.3",
            version="1.4.3",
            html_url="https://example.com/release",
        ),
    )
    monkeypatch.setattr("gui.mixins.app_update.QMessageBox", MagicMock())
    host.check_for_application_updates()
    _drain_update_check()
    assert host.lbl_app_update_status.text().startswith("Up to date")
    assert host.app_update_status_state() == "ok"


def test_check_for_application_updates_semver_dev_build_update_available(
    qapp, monkeypatch
):
    host = _UpdateHost()
    monkeypatch.setattr(
        "gui.mixins.app_update._gui_version",
        lambda: "1.4.3-dev",
    )
    monkeypatch.setattr(
        "gui.mixins.app_update.get_latest_gui_release",
        lambda: GuiReleaseInfo(
            tag="v1.5.0",
            version="1.5.0",
            html_url="https://example.com/release",
        ),
    )
    monkeypatch.setattr("gui.mixins.app_update.QMessageBox", MagicMock())
    host.check_for_application_updates()
    _drain_update_check()
    assert host.lbl_app_update_status.text().startswith("Update available")
    assert host.app_update_status_state() == "warn"


def test_check_for_application_updates_network_error(qapp, monkeypatch):
    host = _UpdateHost()
    monkeypatch.setattr(
        "gui.mixins.app_update._gui_version",
        lambda: "1.2.0",
    )
    monkeypatch.setattr(
        "gui.mixins.app_update.get_latest_gui_release",
        lambda: None,
    )
    monkeypatch.setattr("gui.mixins.app_update.QMessageBox", MagicMock())
    host.check_for_application_updates()
    _drain_update_check()
    assert host.lbl_app_update_status.text() == "Could not check for updates."
    assert host.app_update_status_state() == "err"


def test_check_for_application_updates_opens_download_page(qapp, monkeypatch):
    host = _UpdateHost()
    monkeypatch.setattr(
        "gui.mixins.app_update._gui_version",
        lambda: "1.1.0",
    )
    release_url = "https://github.com/shitan198u/immich-go-gui/releases/tag/v1.2.0"
    monkeypatch.setattr(
        "gui.mixins.app_update.get_latest_gui_release",
        lambda: GuiReleaseInfo(
            tag="v1.2.0",
            version="1.2.0",
            html_url=release_url,
        ),
    )
    open_mock = MagicMock()
    monkeypatch.setattr("gui.mixins.app_update.webbrowser.open", open_mock)

    msgbox_mock = MagicMock()
    msgbox_mock.ButtonRole = QMessageBox.ButtonRole
    msgbox_mock.StandardButton = QMessageBox.StandardButton
    msg = MagicMock()
    open_btn = MagicMock()
    msg.addButton.return_value = open_btn
    msg.clickedButton.return_value = open_btn
    msgbox_mock.return_value = msg
    monkeypatch.setattr("gui.mixins.app_update.QMessageBox", msgbox_mock)

    host.check_for_application_updates()
    _drain_update_check()
    open_mock.assert_called_once_with(release_url)


def test_check_for_application_updates_refuses_untrusted_download_page(
    qapp, monkeypatch
):
    host = _UpdateHost()
    monkeypatch.setattr("gui.mixins.app_update._gui_version", lambda: "1.1.0")
    monkeypatch.setattr(
        "gui.mixins.app_update.get_latest_gui_release",
        lambda: GuiReleaseInfo(
            tag="v1.2.0",
            version="1.2.0",
            html_url="https://github.com.evil.example/releases/tag/v1.2.0",
        ),
    )
    open_mock = MagicMock()
    monkeypatch.setattr("gui.mixins.app_update.webbrowser.open", open_mock)

    msgbox_mock = MagicMock()
    msgbox_mock.ButtonRole = QMessageBox.ButtonRole
    msgbox_mock.StandardButton = QMessageBox.StandardButton
    msg = MagicMock()
    open_btn = MagicMock()
    msg.addButton.return_value = open_btn
    msg.clickedButton.return_value = open_btn
    msgbox_mock.return_value = msg
    monkeypatch.setattr("gui.mixins.app_update.QMessageBox", msgbox_mock)

    host.check_for_application_updates()
    _drain_update_check()
    open_mock.assert_not_called()
    msgbox_mock.warning.assert_called_once()


def test_check_for_application_updates_offers_appimage_update(
    qapp, monkeypatch, tmp_path
):
    """AppImage-capable host gets a Download & Update button; it starts the update."""
    host = _UpdateHost()
    target = tmp_path / "Immich-Go-GUI-1.1.0-x86_64.AppImage"
    target.write_bytes(b"old")
    target.chmod(0o755)
    monkeypatch.setenv("APPIMAGE", str(target))
    monkeypatch.setattr(
        "gui.mixins.app_update._gui_version",
        lambda: "1.1.0",
    )
    monkeypatch.setattr(
        "gui.mixins.app_update.get_latest_gui_release",
        lambda: GuiReleaseInfo(
            tag="v1.2.0",
            version="1.2.0",
            html_url="https://example.com/release",
        ),
    )
    msgbox_mock = MagicMock()
    msgbox_mock.ButtonRole = QMessageBox.ButtonRole
    msgbox_mock.StandardButton = QMessageBox.StandardButton
    msg = MagicMock()
    update_btn = MagicMock()
    open_btn = MagicMock()
    msg.addButton.side_effect = [update_btn, open_btn, MagicMock()]
    msg.clickedButton.return_value = update_btn
    msgbox_mock.return_value = msg
    monkeypatch.setattr("gui.mixins.app_update.QMessageBox", msgbox_mock)
    monkeypatch.setattr("gui.mixins.app_update.QProgressDialog", MagicMock())
    started = MagicMock()
    monkeypatch.setattr("gui.mixins.app_update.update_appimage", started)

    host.check_for_application_updates()
    _drain_update_check()
    from PySide6.QtCore import QThreadPool
    from PySide6.QtWidgets import QApplication

    QThreadPool.globalInstance().waitForDone()
    QApplication.processEvents()
    # First addButton call is the AppImage Download & Update button.
    assert msg.addButton.call_args_list[0].args[0] == "Download & Update"
    started.assert_called_once()


def test_clean_display_version_strips_v_prefix():
    assert clean_display_version("v1.2.3") == "1.2.3"
    assert clean_display_version("immich-go-gui-v1.2.0") == "1.2.0"


def test_start_appimage_update_rejected_while_active(qapp, monkeypatch):
    host = _UpdateHost()
    host._appimage_update_active = True
    pool = MagicMock()
    monkeypatch.setattr(
        "gui.mixins.app_update.QThreadPool.globalInstance", lambda: pool
    )
    host._start_appimage_update(
        GuiReleaseInfo(
            tag="v1.2.0", version="1.2.0", html_url="https://example.invalid"
        )
    )
    pool.start.assert_not_called()
    assert host._appimage_update_active is True


def test_check_for_application_updates_rejected_while_update_active(qapp, monkeypatch):
    host = _UpdateHost()
    host._appimage_update_active = True
    monkeypatch.setattr("gui.mixins.app_update._gui_version", lambda: "1.2.0")
    pool = MagicMock()
    monkeypatch.setattr(
        "gui.mixins.app_update.QThreadPool.globalInstance", lambda: pool
    )
    host.check_for_application_updates()
    pool.start.assert_not_called()
    assert not hasattr(host, "_pending_update_check")


def test_handle_appimage_update_result_clears_active_flag(qapp, monkeypatch):
    host = _UpdateHost()
    host._appimage_update_active = True
    host._appimage_update_progress = MagicMock()
    monkeypatch.setattr("gui.mixins.app_update.QMessageBox", MagicMock())
    host._handle_appimage_update_result(AppImageUpdateResult(False, "nope"))
    assert host._appimage_update_active is False
    assert host._appimage_update_progress is None


def test_relaunch_and_quit_close_rejected_keeps_pending_for_deferred_close(
    qapp, monkeypatch
):
    host = _UpdateHost()
    host.close = MagicMock(return_value=False)
    popen = MagicMock()
    monkeypatch.setattr("gui.mixins.app_update.subprocess.Popen", popen)
    host._relaunch_and_quit(["/tmp/new.AppImage"])
    popen.assert_not_called()
    host.close.assert_called_once()
    assert host._pending_restart_command == ["/tmp/new.AppImage"]
    assert host._restart_intent is False


def test_launch_pending_restart_popen_failure_reports_and_quits(qapp, monkeypatch):
    host = _UpdateHost()
    host._pending_restart_command = ["/tmp/new.AppImage"]
    monkeypatch.setattr(
        "gui.mixins.app_update.subprocess.Popen",
        MagicMock(side_effect=OSError("boom")),
    )
    critical = MagicMock()
    monkeypatch.setattr("gui.mixins.app_update.QMessageBox.critical", critical)
    app = MagicMock()
    monkeypatch.setattr("PySide6.QtWidgets.QApplication.instance", lambda: app)
    host._launch_pending_restart()
    critical.assert_called_once()
    assert "Update Restart Failed" in critical.call_args.args[1]
    app.quit.assert_called_once()
    assert host._pending_restart_command is None


def test_relaunch_and_quit_launches_only_after_close_accepted(qapp, monkeypatch):
    host = _UpdateHost()
    host.close = MagicMock(return_value=True)
    popen = MagicMock()
    monkeypatch.setattr("gui.mixins.app_update.subprocess.Popen", popen)
    host._relaunch_and_quit(["/tmp/new.AppImage"])
    host.close.assert_called_once()
    popen.assert_called_once()
    assert host._pending_restart_command is None
    assert not getattr(host, "_force_close", False)


def test_launch_pending_restart_launches_once(qapp, monkeypatch):
    host = _UpdateHost()
    host._pending_restart_command = ["/tmp/new.AppImage"]
    popen = MagicMock()
    monkeypatch.setattr("gui.mixins.app_update.subprocess.Popen", popen)
    host._launch_pending_restart()
    popen.assert_called_once()
    assert host._pending_restart_command is None
    host._launch_pending_restart()
    popen.assert_called_once()


def test_cancel_requested_keeps_dialog_visible(qapp):
    import threading

    host = _UpdateHost()
    host._appimage_update_cancel = threading.Event()
    host._appimage_update_progress = MagicMock()
    host._on_appimage_update_cancel_requested()
    assert host._appimage_update_cancel.is_set()
    host._appimage_update_progress.setLabelText.assert_called_once_with("Cancelling…")
    host._appimage_update_progress.show.assert_called_once()


def test_start_appimage_update_cancel_button_sets_cancel_event(qapp, monkeypatch):
    from PySide6.QtWidgets import QPushButton, QWidget

    class _WidgetUpdateHost(QWidget, AppUpdateMixin):
        def __init__(self):
            QWidget.__init__(self)
            self.lbl_app_update_status = _StatusLabel()

    host = _WidgetUpdateHost()
    pool = MagicMock()
    monkeypatch.setattr(
        "gui.mixins.app_update.QThreadPool.globalInstance", lambda: pool
    )
    host._start_appimage_update(
        GuiReleaseInfo(
            tag="v1.2.0", version="1.2.0", html_url="https://example.invalid"
        )
    )
    progress = host._appimage_update_progress
    assert progress is not None
    cancel_btn = next(
        button
        for button in progress.findChildren(QPushButton)
        if button.text() == "Cancel"
    )
    cancel_btn.click()
    qapp.processEvents()
    assert host._appimage_update_cancel.is_set()
    assert progress.labelText() == "Cancelling…"
    assert progress.isVisible()
    host._appimage_update_active = False
    progress.close()
    host.close()


def test_start_appimage_update_close_event_requests_cancel(qapp, monkeypatch):
    from PySide6.QtWidgets import QWidget

    class _WidgetUpdateHost(QWidget, AppUpdateMixin):
        def __init__(self):
            QWidget.__init__(self)
            self.lbl_app_update_status = _StatusLabel()

    host = _WidgetUpdateHost()
    pool = MagicMock()
    monkeypatch.setattr(
        "gui.mixins.app_update.QThreadPool.globalInstance", lambda: pool
    )
    host._start_appimage_update(
        GuiReleaseInfo(
            tag="v1.2.0", version="1.2.0", html_url="https://example.invalid"
        )
    )
    progress = host._appimage_update_progress
    progress.close()
    qapp.processEvents()
    assert host._appimage_update_cancel.is_set()
    assert progress.labelText() == "Cancelling…"
    assert progress.isVisible()
    host._appimage_update_active = False
    progress.close()
    host.close()


def test_launch_pending_restart_restores_ld_library_path(qapp, monkeypatch):
    """Replacement AppImage launch must not inherit the old mount's LD_LIBRARY_PATH."""
    host = _UpdateHost()
    host._pending_restart_command = ["/tmp/new.AppImage"]
    monkeypatch.setenv("LD_LIBRARY_PATH", "/tmp/.mount_OLD/usr/lib")
    monkeypatch.setenv("IMMICH_GO_GUI_UNSET_LD_LIBRARY_PATH", "1")
    monkeypatch.delenv("IMMICH_GO_GUI_ORIG_LD_LIBRARY_PATH", raising=False)
    seen = {}

    def _fake_popen(cmd, **kwargs):
        seen["cmd"] = cmd
        seen["env"] = kwargs.get("env")
        return MagicMock()

    monkeypatch.setattr("gui.mixins.app_update.subprocess.Popen", _fake_popen)
    monkeypatch.setattr(
        "PySide6.QtWidgets.QApplication.quit", staticmethod(lambda: None)
    )
    host._launch_pending_restart()
    assert seen["cmd"] == ["/tmp/new.AppImage"]
    assert seen["env"] is not None
    assert "LD_LIBRARY_PATH" not in seen["env"]
    assert "IMMICH_GO_GUI_UNSET_LD_LIBRARY_PATH" not in seen["env"]


@patch("core.app_update.requests.get")
def test_get_latest_gui_release_retains_usable_assets_from_mixed_metadata(mock_get):
    import json

    url = "https://github.com/shitan198u/immich-go-gui/releases/download/v1.2.0/app.AppImage"
    payload = {
        "tag_name": "v1.2.0",
        "assets": [
            None,
            {"name": "no-url.AppImage"},
            {"browser_download_url": url},
            {
                "name": " app.AppImage ",
                "browser_download_url": f" {url} ",
                "size": "42",
            },
            {"name": "checksums.txt", "browser_download_url": url, "size": "unknown"},
            {
                "name": "evil-host.AppImage",
                "browser_download_url": "https://github.com.evil.example/evil.AppImage",
            },
            {
                "name": "http-downgrade.AppImage",
                "browser_download_url": "http://github.com/shitan198u/immich-go-gui/releases/download/v1.2.0/a",
            },
        ],
    }
    resp = MagicMock(status_code=200, headers={})
    resp.iter_content.return_value = [json.dumps(payload).encode("utf-8")]
    resp.raise_for_status = MagicMock()
    mock_get.return_value.__enter__.return_value = resp

    release = get_latest_gui_release()

    assert release is not None
    assert release.assets == [
        GuiReleaseAsset("app.AppImage", url),
        GuiReleaseAsset("checksums.txt", url),
    ]


@pytest.mark.parametrize(
    "answer",
    [QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.No],
    ids=["restart", "stay-open"],
)
def test_successful_appimage_update_restarts_only_with_consent(
    qapp, monkeypatch, answer
):
    host = _UpdateHost()
    host._appimage_update_active = True
    host._appimage_update_progress = progress = MagicMock()
    host.btn_check_app_updates = MagicMock()
    host._relaunch_and_quit = MagicMock()
    question = MagicMock(return_value=answer)
    monkeypatch.setattr(QMessageBox, "question", question)
    command = ["/tmp/new.AppImage"]

    host._handle_appimage_update_result(AppImageUpdateResult(True, "Updated", command))

    progress.close.assert_called_once()
    host.btn_check_app_updates.setEnabled.assert_called_once_with(True)
    assert host.app_update_status_state() == "ok"
    question.assert_called_once()
    if answer == QMessageBox.StandardButton.Yes:
        host._relaunch_and_quit.assert_called_once_with(command)
    else:
        host._relaunch_and_quit.assert_not_called()


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://github.com/shitan198u/immich-go-gui/releases/tag/v1.0.0", True),
        ("https://objects.githubusercontent.com/abc/def", True),
        ("https://release-assets.githubusercontent.com/abc/def", True),
        ("http://github.com/shitan198u/immich-go-gui", False),
        ("https://github.com.evil.example/a", False),
        ("https://evilgithub.com/a", False),
        ("https://github.com./a", False),
        ("https://user@github.com/a", False),
        ("https://github.com:8443/a", False),
        ("https://api.github.com/repos/a/b", False),
    ],
)
def test_is_allowed_github_url_strict_allowlist(url, expected):
    from core.binary_manager import GITHUB_DOWNLOAD_HOSTS, is_allowed_github_url

    assert is_allowed_github_url(url, allowed_hosts=GITHUB_DOWNLOAD_HOSTS) is expected


@pytest.mark.parametrize(
    ("tag", "expected"),
    [
        ("v1.2.3", True),
        ("immich-go-gui-v1.2.3-rc.1+build.4", True),
        ("", False),
        ("v1.2.3|evil", False),
        ("v1..2.3", False),
        ("v1.2.3\n", False),
        ("v1.2.3 extra", False),
        ("../v1.2.3", False),
    ],
)
def test_is_valid_release_tag(tag, expected):
    from core.app_update import is_valid_release_tag

    assert is_valid_release_tag(tag) is expected


@patch("core.app_update.requests.get")
def test_get_latest_gui_release_rejects_injected_tag_and_untrusted_html_url(mock_get):
    import json

    for payload in (
        {"tag_name": "v1.2.0|injected", "html_url": "https://github.com/a/b"},
        {"tag_name": "v1.2.0", "html_url": "https://evil.example/releases/v1.2.0"},
        {"tag_name": "v1.2.0", "html_url": "http://github.com/a/b"},
    ):
        resp = MagicMock(status_code=200, headers={})
        resp.iter_content.return_value = [json.dumps(payload).encode("utf-8")]
        resp.raise_for_status = MagicMock()
        mock_get.return_value.__enter__.return_value = resp
        assert get_latest_gui_release() is None


def test_get_latest_gui_release_rejects_oversized_api_response(monkeypatch):
    import json

    from core import app_update

    payload = json.dumps({"tag_name": "v1.2.0", "body": "x" * 64}).encode("utf-8")
    assert len(payload) > 32

    resp = MagicMock(status_code=200, headers={})
    resp.iter_content.return_value = [payload]
    resp.raise_for_status = MagicMock()
    with patch("core.app_update.requests.get") as mock_get:
        mock_get.return_value.__enter__.return_value = resp
        monkeypatch.setattr(app_update, "MAX_GITHUB_API_BYTES", 32)
        assert get_latest_gui_release() is None

        # Same valid JSON succeeds when the byte limit accommodates it.
        monkeypatch.setattr(app_update, "MAX_GITHUB_API_BYTES", len(payload))
        release = get_latest_gui_release()
        assert release is not None
        assert release.version == "1.2.0"


def test_download_file_rejects_redirect_downgrade_and_allows_github_cdn(tmp_path):
    from core.app_update import download_file

    dest = tmp_path / "dl.part"
    redir_http = MagicMock(
        status_code=302,
        headers={"Location": "http://objects.githubusercontent.com/file"},
    )
    with patch("core.app_update.requests.get", return_value=redir_http) as mock_get:
        assert not download_file(
            "https://github.com/shitan198u/immich-go-gui/releases/download/v1.0.0/a",
            dest,
        )
        assert mock_get.call_args.kwargs["allow_redirects"] is False
    assert not dest.exists()

    redir_ok = MagicMock(
        status_code=302,
        headers={"Location": "https://objects.githubusercontent.com/file"},
    )
    final_ok = MagicMock(status_code=200, headers={"content-length": "3"})
    final_ok.iter_content.return_value = [b"abc"]
    final_ok.__enter__.return_value = final_ok
    with patch(
        "core.app_update.requests.get", side_effect=[redir_ok, final_ok]
    ) as mock_get:
        assert download_file(
            "https://github.com/shitan198u/immich-go-gui/releases/download/v1.0.0/a",
            dest,
        )
        assert mock_get.call_count == 2
        assert mock_get.call_args_list[0].kwargs["allow_redirects"] is False
        assert mock_get.call_args_list[1].kwargs["allow_redirects"] is False
    assert dest.read_bytes() == b"abc"


def test_handle_appimage_update_result_distinguishes_download_error_from_cancel(gui):
    statuses: list[tuple[str, str]] = []
    warnings: list[tuple] = []
    infos: list[tuple] = []
    gui._set_app_update_status = lambda msg, state: statuses.append((msg, state))

    with (
        patch.object(QMessageBox, "warning", lambda *a: warnings.append(a)),
        patch.object(QMessageBox, "information", lambda *a: infos.append(a)),
    ):
        gui._handle_appimage_update_result(
            AppImageUpdateResult(
                False, "Download failed or was cancelled.", cancelled=False
            )
        )
        gui._handle_appimage_update_result(
            AppImageUpdateResult(False, "Update cancelled.", cancelled=True)
        )

    assert statuses == [
        ("Update failed — see message", "err"),
        ("Update cancelled", "default"),
    ]
    assert len(warnings) == 1
    assert len(infos) == 1
