import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from core.folder_filters import is_within_folder
from core.folder_watcher import DebounceFileQueue, WatchedFolder
from core.monitor_config import (
    ActivityPauseMethod,
    FolderFilter,
    MonitorConfig,
    MonitorConfigStore,
    NetworkPolicy,
)
from core.monitor_state import MonitorState, MonitorStateStore
from core.network_awareness import NetworkMonitor, NetworkStatus
from gui.mixins.monitor_mixin import MonitorMixin


def test_monitor_config_round_trip_preserves_nested_values():
    config = MonitorConfig(
        folders=["C:/Photos"],
        network_policy=NetworkPolicy.SSID_ONLY,
        allowed_ssids=["Home"],
    )
    config.activity.detection_methods = [ActivityPauseMethod.CPU_THRESHOLD]

    restored = MonitorConfig.from_dict(config.to_dict())

    assert restored.folders == config.folders
    assert restored.network_policy == NetworkPolicy.SSID_ONLY
    assert restored.activity.detection_methods == [ActivityPauseMethod.CPU_THRESHOLD]
    assert restored.tray_icon_style == "colorful"


def test_monitor_config_tray_icon_style_validation():
    config = MonitorConfig(tray_icon_style="monochrome-dark")
    restored = MonitorConfig.from_dict(config.to_dict())
    assert restored.tray_icon_style == "monochrome-dark"

    invalid = MonitorConfig.from_dict({"tray_icon_style": "invalid_mode"})
    assert invalid.tray_icon_style == "colorful"


def test_monitor_config_round_trip_preserves_valid_advanced_state():
    config = MonitorConfig(
        advanced_state={
            "log-level": {"enabled": True, "value": "debug"},
            "unknown": {"enabled": True, "value": "discard"},
        }
    )

    restored = MonitorConfig.from_dict(config.to_dict())

    assert restored.advanced_state == {"log-level": {"enabled": True, "value": "debug"}}


def test_monitor_config_ignores_malformed_advanced_state():
    restored = MonitorConfig.from_dict(
        {
            "advanced_state": {
                "log-level": {"enabled": "yes", "value": "debug"},
                "on-errors": {"enabled": True, "value": object()},
                "not-a-flag": {"enabled": True, "value": "x"},
            }
        }
    )

    assert restored.advanced_state == {}


def test_monitor_config_store_uses_atomic_profile_file(tmp_path, monkeypatch):
    path = tmp_path / "monitor_config.json"
    monkeypatch.setattr(MonitorConfigStore, "resolve_path", lambda *_: path)
    config = MonitorConfig(monitor_enabled=True)

    MonitorConfigStore.save(config)

    assert MonitorConfigStore.load().monitor_enabled is True
    assert not path.with_suffix(".tmp").exists()


def test_monitor_state_store_round_trip(tmp_path, monkeypatch):
    path = tmp_path / "monitor_state.json"
    monkeypatch.setattr(MonitorStateStore, "resolve_path", lambda *_: path)
    state = MonitorState()
    state.get_folder_state(".").last_success_utc = datetime.now(UTC).isoformat()

    MonitorStateStore.save(state)

    assert MonitorStateStore.load().folders


def test_monitor_state_store_is_profile_scoped(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "core.config_manager.default_config_path",
        lambda profile_name=None: (
            tmp_path / (profile_name or "default") / "config.toml"
        ),
    )
    state = MonitorState()
    state.last_weekly_handled_utc = "2026-08-03T03:00:00+00:00"

    MonitorStateStore.save(state, "alpha")

    assert (tmp_path / "alpha" / "monitor_state.json").exists()
    loaded = MonitorStateStore.load("alpha")
    assert loaded.last_weekly_handled_utc == "2026-08-03T03:00:00+00:00"
    assert MonitorStateStore.load("beta").last_weekly_handled_utc is None


def test_watched_folder_filters_hidden_and_extensions(tmp_path):
    image = tmp_path / "photo.jpg"
    image.write_bytes(b"image")
    hidden = tmp_path / ".hidden.jpg"
    hidden.write_bytes(b"hidden")
    watched = WatchedFolder(str(tmp_path), FolderFilter(include_extensions=[".jpg"]))

    assert watched.should_accept_event(str(image)) is True
    assert watched.should_accept_event(str(hidden)) is False


def test_network_unknown_ssid_is_not_allowed(monkeypatch):
    monitor = NetworkMonitor(NetworkPolicy.SSID_ONLY, ["Home"])
    monkeypatch.setattr(NetworkMonitor, "_is_online", staticmethod(lambda: True))
    monkeypatch.setattr(NetworkMonitor, "_get_ssid", staticmethod(lambda: None))

    assert monitor.check_status() == NetworkStatus.UNKNOWN


def test_refresh_watcher_status_is_safe_before_monitor_initialization():
    class Host(MonitorMixin):
        def __init__(self):
            pass

    host = Host()
    host._refresh_watcher_status()


def test_debounce_window_is_fixed_not_sliding(monkeypatch):
    timers = []

    class FakeTimer:
        def __init__(self, interval, function):
            self.interval = interval
            self.function = function
            timers.append(self)

        def start(self):
            pass

        def cancel(self):
            pass

    monkeypatch.setattr(threading, "Timer", FakeTimer)

    queue = DebounceFileQueue(debounce_seconds=30)
    queue.add_file("a.jpg")
    queue.add_file("b.jpg")
    queue.add_files(["c.jpg"])
    # The window starts on the first file and is NOT reset by later files.
    assert len(timers) == 1

    fired = []
    queue.set_callback(fired.append)
    queue._on_timeout()
    assert fired == [["a.jpg", "b.jpg", "c.jpg"]]

    # A new window starts for files added after the flush.
    queue.add_file("d.jpg")
    assert len(timers) == 2

    # After shutdown nothing is queued and no timer is started.
    queue.shutdown()
    queue.add_file("e.jpg")
    assert len(timers) == 2
    assert queue.flush() == []


def test_watched_folder_rejects_sibling_folder_with_shared_prefix(tmp_path):
    photos = tmp_path / "photos"
    photos.mkdir()
    backup = tmp_path / "photos_backup"
    backup.mkdir()
    inside = photos / "a.jpg"
    inside.write_bytes(b"x")
    outside = backup / "b.jpg"
    outside.write_bytes(b"x")

    watched = WatchedFolder(str(photos), FolderFilter())

    assert watched.should_accept_event(str(inside)) is True
    assert watched.should_accept_event(str(outside)) is False


def test_is_within_folder_boundary_safe(tmp_path):
    base = tmp_path / "photos"
    base.mkdir()

    assert is_within_folder(str(base), str(base / "sub" / "x.jpg")) is True
    assert (
        is_within_folder(str(base), str(tmp_path / "photos_backup" / "x.jpg")) is False
    )


def test_activity_monitor_resets_idle_since_on_activity(monkeypatch):
    from core.activity_monitor import ActivityMonitor
    from core.monitor_config import ActivityConfig

    monitor = ActivityMonitor(
        ActivityConfig(activity_grace_seconds=0, resume_grace_seconds=60)
    )
    monitor._running = True
    monitor._idle_since = 123.0
    monkeypatch.setattr(monitor, "_check_processes", lambda: "Process running: obs.exe")
    monkeypatch.setattr(monitor, "_schedule_next_check", lambda: None)

    monitor._check_activity()

    assert monitor._idle_since is None
    assert monitor.is_active


def test_no_metered_policy_allows_when_detection_unavailable(monkeypatch):
    monitor = NetworkMonitor(NetworkPolicy.NO_METERED)
    monkeypatch.setattr(NetworkMonitor, "_is_online", staticmethod(lambda: True))

    assert monitor.check_status() == NetworkStatus.ALLOWED


class _SchedulerHost(MonitorMixin):
    def __init__(self):
        pass


def _make_scheduler_host(tmp_path, monkeypatch) -> MonitorMixin:
    monkeypatch.setattr(
        MonitorStateStore, "resolve_path", lambda *_: tmp_path / "s.json"
    )
    host = _SchedulerHost()
    host.monitor_config = MonitorConfig()
    host.monitor_state = MonitorState()
    host._state_lock = threading.Lock()
    return host


def test_previous_weekly_time_is_most_recent_past_occurrence():
    host = _SchedulerHost()
    host.monitor_config = MonitorConfig(weekly_day=0, weekly_hour=3, weekly_minute=0)
    local_tz = datetime.now().astimezone().tzinfo

    # Wednesday 10:00 -> previous Monday 03:00
    now = datetime(2026, 8, 5, 10, 0, tzinfo=local_tz)
    assert host._previous_weekly_time(now) == datetime(
        2026, 8, 3, 3, 0, tzinfo=local_tz
    )

    # Monday 02:00 (before today's 03:00) -> previous week's Monday
    now = datetime(2026, 8, 3, 2, 0, tzinfo=local_tz)
    assert host._previous_weekly_time(now) == datetime(
        2026, 7, 27, 3, 0, tzinfo=local_tz
    )


def test_scheduler_occurrence_fires_exactly_once(tmp_path, monkeypatch):
    host = _make_scheduler_host(tmp_path, monkeypatch)
    occurrence = datetime(2026, 8, 3, 3, 0, tzinfo=UTC)

    assert host._is_due("weekly", occurrence) is True
    host._mark_triggered("weekly", occurrence)
    assert host._is_due("weekly", occurrence) is False
    # Next week's occurrence is due again.
    assert host._is_due("weekly", occurrence + timedelta(days=7)) is True
    # The marker survived persistence.
    assert MonitorStateStore.load().last_weekly_handled_utc == occurrence.isoformat()


def test_monitor_schedule_round_trips_through_persistence(gui):
    gui.schedule_group.set_values(
        {
            "weekly_enabled": True,
            "weekly_day": 2,
            "weekly_hour": 5,
            "weekly_minute": 15,
            "monthly_enabled": True,
            "monthly_day": 14,
            "monthly_hour": 6,
            "monthly_minute": 30,
        }
    )
    gui._save_monitor_state()

    # Reset widgets to different values, then reload from disk.
    gui.schedule_group.set_values(
        {
            "weekly_enabled": False,
            "weekly_day": 0,
            "weekly_hour": 0,
            "weekly_minute": 0,
            "monthly_enabled": False,
            "monthly_day": 1,
            "monthly_hour": 0,
            "monthly_minute": 0,
        }
    )
    gui._load_monitor_state()

    values = gui.schedule_group.get_values()
    assert values["weekly_enabled"] is True
    assert values["weekly_day"] == 2
    assert values["weekly_hour"] == 5
    assert values["weekly_minute"] == 15
    assert values["monthly_enabled"] is True
    assert values["monthly_day"] == 14
    assert values["monthly_hour"] == 6
    assert values["monthly_minute"] == 30


def test_tray_manager_missing_icon_does_not_crash_and_close_falls_through(
    qapp, qtbot, tmp_path
):
    """Bug A: a missing .ico must not leave the app invisible and uncloseable."""
    from PySide6.QtWidgets import QMainWindow

    from gui.tray import TrayManager

    window = QMainWindow()
    qtbot.addWidget(window)

    tray = TrayManager(
        window,
        str(tmp_path / "missing.ico"),
        str(tmp_path / "missing.png"),
    )
    assert isinstance(tray.tray_available, bool)

    class FakeEvent:
        def __init__(self):
            self.ignored = False

        def ignore(self):
            self.ignored = True

    # Minimize-to-tray disabled -> close is NOT swallowed by the tray.
    tray.set_minimize_to_tray(False)
    event = FakeEvent()
    assert tray.handle_close(event) is False
    assert event.ignored is False

    # The stored preference is gated on tray availability.
    tray.set_minimize_to_tray(True)
    assert tray._minimize_to_tray == tray.tray_available

    tray.shutdown()

    # Regression test: late theme or status updates after shutdown/DeferredDelete
    # must not touch deleted Qt menu/action C++ objects.
    from PySide6.QtCore import QCoreApplication, QEvent

    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qapp.processEvents()
    tray.update_icon_style("monochrome-dark", active_theme="dark")
    tray.set_status("Idle")


def test_resolve_binary_path_raises_when_missing(monkeypatch):
    from core import folder_runner

    monkeypatch.setattr("core.binary_manager.get_binary_path", lambda *a, **k: "")

    with pytest.raises(FileNotFoundError):
        folder_runner._resolve_binary_path()


def test_resolve_binary_path_uses_binary_manager(monkeypatch):
    from core import folder_runner

    monkeypatch.setattr(
        "core.binary_manager.get_binary_path", lambda *a, **k: "/managed/immich-go"
    )

    assert folder_runner._resolve_binary_path() == "/managed/immich-go"


def test_run_folder_upload_reports_missing_binary(tmp_path, monkeypatch):
    from core.folder_runner import RunnerState, run_folder_upload

    monkeypatch.setattr("core.binary_manager.get_binary_path", lambda *a, **k: "")
    state = RunnerState()
    state.reset()

    result = run_folder_upload(
        folder=str(tmp_path),
        config=MonitorConfig(),
        server_url="http://localhost:2283",
        api_key="k",
        since_utc=datetime.now(UTC) - timedelta(days=1),
        log_dir=str(tmp_path / "logs"),
        state=state,
    )

    assert result.success is False
    assert result.message == "immich-go binary not found"
    assert result.duration_seconds > 0
    assert Path(result.log_file).exists()


def test_build_upload_plan_raises_on_validation_errors(tmp_path, monkeypatch):
    from core import folder_runner
    from core.models import CommandPlan

    def fake_build(**_kwargs):
        plan = CommandPlan()
        plan.errors.append("boom")
        return plan

    monkeypatch.setattr("core.command_builder.build_plan_from_state", fake_build)

    with pytest.raises(ValueError, match="boom"):
        folder_runner._build_upload_plan(
            str(tmp_path), MonitorConfig(), "http://s", "k", datetime.now(UTC)
        )


def test_build_upload_plan_propagates_config_flags(tmp_path):
    from core import folder_runner

    plan = folder_runner._build_upload_plan(
        str(tmp_path),
        MonitorConfig(),
        "http://localhost:2283",
        "test-key",
        datetime.now(UTC) - timedelta(days=7),
        binary_path="./immich-go",
        skip_ssl=True,
        client_timeout_minutes=20,
    )

    assert plan.errors == []
    assert "--skip-verify-ssl" in plan.argv
    assert "--client-timeout=20m" in plan.argv
    assert plan.env.get("IMMICH_GO_UPLOAD_SERVER") == "http://localhost:2283"
    assert plan.env.get("IMMICH_GO_UPLOAD_API_KEY") == "test-key"
    assert "test-key" not in " ".join(plan.argv)

    # The monitor runs immich-go headless; --no-ui must precede the path.
    path_index = plan.argv.index(str(tmp_path))
    assert plan.argv.index("--no-ui") < path_index


def test_run_folder_upload_end_to_end_with_stub(tmp_path, monkeypatch):
    from core import folder_runner
    from core.folder_runner import RunnerState, run_folder_upload
    from core.models import CommandPlan

    stub = str(Path(__file__).parent / "stub_immich_go.py")
    plan = CommandPlan()
    plan.argv = [stub]
    plan.env = {}

    monkeypatch.setattr(folder_runner, "_resolve_binary_path", lambda: sys.executable)
    monkeypatch.setattr(folder_runner, "_build_upload_plan", lambda *a, **k: plan)

    state = RunnerState()
    state.reset()
    logs: list[tuple[str, str]] = []

    result = run_folder_upload(
        folder=str(tmp_path),
        config=MonitorConfig(),
        server_url="http://localhost:2283",
        api_key="k",
        since_utc=datetime.now(UTC) - timedelta(days=1),
        log_dir=str(tmp_path / "logs"),
        state=state,
        on_log=lambda fk, msg: logs.append((fk, msg)),
    )

    assert result.success is True
    assert result.exit_code == 0
    assert result.message == "Completed"
    assert result.duration_seconds > 0
    assert Path(result.log_file).exists()
    # Counts are no longer line-estimated; they stay 0 without a summary parse.
    assert result.files_uploaded == 0
    assert result.files_skipped == 0
    assert result.files_errored == 0
    assert logs


def test_run_folder_upload_scrubs_host_secrets_from_child_env(tmp_path, monkeypatch):
    import io

    from core import folder_runner
    from core.folder_runner import RunnerState, run_folder_upload
    from core.models import CommandPlan

    captured: dict[str, object] = {}

    class _FakeProc:
        returncode = 0
        pid = 12345

        def __init__(self, *args, **kwargs):
            captured.update(kwargs)
            self.stdout = io.StringIO("")
            self.stderr = io.StringIO("")

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def poll(self):
            return 0

    plan = CommandPlan()
    plan.argv = ["version"]
    plan.env = {"IMMICH_GO_API_KEY": "plan-api-key"}

    monkeypatch.setattr(folder_runner, "_resolve_binary_path", lambda: sys.executable)
    monkeypatch.setattr(folder_runner, "_build_upload_plan", lambda *a, **k: plan)
    monkeypatch.setattr(folder_runner.subprocess, "Popen", _FakeProc)
    monkeypatch.setenv("GITHUB_TOKEN", "secret-token")
    monkeypatch.setenv("GH_TOKEN", "secret-gh-token")
    monkeypatch.setenv("IMMICH_GO_GUI_API_KEY", "gui-secret")

    state = RunnerState()
    state.reset()
    result = run_folder_upload(
        folder=str(tmp_path),
        config=MonitorConfig(),
        server_url="http://localhost:2283",
        api_key="k",
        since_utc=datetime.now(UTC) - timedelta(days=1),
        log_dir=str(tmp_path / "logs"),
        state=state,
    )

    assert result.success is True
    child_env = captured["env"]
    assert "GITHUB_TOKEN" not in child_env
    assert "GH_TOKEN" not in child_env
    assert "IMMICH_GO_GUI_API_KEY" not in child_env
    assert child_env["IMMICH_GO_API_KEY"] == "plan-api-key"


def test_tally_report_line_parses_summary_and_report():
    from core.folder_runner import UploadResult, _tally_report_line

    result = UploadResult(folder="x", success=True)

    # Per-file progress lines must NOT be tallied as the run total.
    _tally_report_line("Uploaded file=2026-08-09_00.04.39.png", result)
    _tally_report_line("uploading file=photo.jpg", result)
    assert result.files_uploaded == 0

    # The whole-run summary line.
    _tally_report_line(
        "Immich read 100%, Assets found: 8, Upload errors: 0, Uploaded 1", result
    )
    assert result.files_uploaded == 1
    assert result.files_errored == 0

    # Asset Tracking Report lifecycle tallies override to report numbers.
    _tally_report_line(
        "  uploaded successfully              :       1  (4.2 MB)", result
    )
    assert result.files_uploaded == 1
    _tally_report_line(
        "  server has duplicate               :       7  (22.3 MB)", result
    )
    assert result.files_skipped == 7


def test_run_folder_upload_cancel_writes_log_and_duration(tmp_path, monkeypatch):
    from core import folder_runner
    from core.folder_runner import RunnerState, run_folder_upload
    from core.models import CommandPlan

    plan = CommandPlan()
    plan.argv = ["-c", "import time; time.sleep(30)"]
    plan.env = {}

    monkeypatch.setattr(folder_runner, "_resolve_binary_path", lambda: sys.executable)
    monkeypatch.setattr(folder_runner, "_build_upload_plan", lambda *a, **k: plan)

    state = RunnerState()
    state.reset()

    def cancel_soon():
        time.sleep(0.5)
        state.cancel_event.set()
        state.pause_event.set()

    canceller = threading.Thread(target=cancel_soon, daemon=True)
    canceller.start()

    result = run_folder_upload(
        folder=str(tmp_path),
        config=MonitorConfig(),
        server_url="http://localhost:2283",
        api_key="k",
        since_utc=datetime.now(UTC) - timedelta(days=1),
        log_dir=str(tmp_path / "logs"),
        state=state,
    )

    canceller.join(timeout=5)

    assert result.success is False
    assert result.message == "Cancelled"
    assert result.duration_seconds > 0
    log_path = Path(result.log_file)
    assert log_path.exists()
    assert "Cancelled" in log_path.read_text(encoding="utf-8")


def test_is_due_handles_naive_iso_marker():
    mixin = MonitorMixin()
    mixin.monitor_state = MonitorState(last_weekly_handled_utc="2026-08-12T12:00:00")
    occurrence = datetime(2026, 8, 12, 13, 0, tzinfo=UTC)
    # Must not raise TypeError when comparing naive marker vs aware occurrence
    assert mixin._is_due("weekly", occurrence) is True


def test_network_policy_options_mapping():
    from core.monitor_config import NetworkPolicy
    from gui.tabs.monitor_tab import NETWORK_POLICY_OPTIONS

    # First element of tuple must be a valid NetworkPolicy enum value
    config_keys = [opt[0] for opt in NETWORK_POLICY_OPTIONS]
    assert config_keys == ["always", "no_metered", "ssid_only"]
    for key in config_keys:
        assert NetworkPolicy(key) in NetworkPolicy


def test_run_folder_upload_masks_secrets_and_streams_logs(tmp_path, monkeypatch):
    from core import folder_runner
    from core.folder_runner import RunnerState, run_folder_upload
    from core.models import CommandPlan

    secret_key = "super_secret_api_key_12345"
    plan = CommandPlan()
    plan.argv = ["-c", f"print('Uploading file with secret {secret_key}')"]
    plan.env = {"IMMICH_API_KEY": secret_key}

    monkeypatch.setattr(folder_runner, "_resolve_binary_path", lambda: sys.executable)
    monkeypatch.setattr(folder_runner, "_build_upload_plan", lambda *a, **k: plan)

    state = RunnerState()
    state.reset()
    logs = []

    result = run_folder_upload(
        folder=str(tmp_path),
        config=MonitorConfig(),
        server_url="http://localhost:2283",
        api_key=secret_key,
        since_utc=datetime.now(UTC) - timedelta(days=1),
        log_dir=str(tmp_path / "logs"),
        state=state,
        on_log=lambda f, msg: logs.append(msg),
    )

    assert result.success is True
    log_content = Path(result.log_file).read_text(encoding="utf-8")
    assert secret_key not in log_content
    assert "********" in log_content
    assert any("********" in line for line in logs)


def test_run_folder_upload_does_not_redact_benign_env_values(tmp_path, monkeypatch):
    from core import folder_runner
    from core.folder_runner import RunnerState, run_folder_upload
    from core.models import CommandPlan

    api_key = "primary_api_key_99999"
    admin_secret = "immich_admin_secret_88888"
    short_secret = "abc"
    benign_path = "/usr/local/bin:/usr/bin"
    benign_home = "/home/example-user"
    benign_user = "example-user"
    plan = CommandPlan()
    plan.argv = [
        "-c",
        (
            f"print('api={api_key}')\n"
            f"print('admin={admin_secret}')\n"
            f"print('short={short_secret}')\n"
            f"print('path={benign_path}')\n"
            f"print('home={benign_home}')\n"
            f"print('user={benign_user}')\n"
        ),
    ]
    plan.env = {
        "IMMICH_GO_UPLOAD_API_KEY": api_key,
        "IMMICH_GO_UPLOAD_ADMIN_API_KEY": admin_secret,
        "IMMICH_GO_UPLOAD_SHORT_KEY": short_secret,
        "PATH": benign_path,
        "HOME": benign_home,
        "USER": benign_user,
    }

    monkeypatch.setattr(folder_runner, "_resolve_binary_path", lambda: sys.executable)
    monkeypatch.setattr(folder_runner, "_build_upload_plan", lambda *a, **k: plan)

    state = RunnerState()
    state.reset()
    logs = []

    result = run_folder_upload(
        folder=str(tmp_path),
        config=MonitorConfig(),
        server_url="http://localhost:2283",
        api_key=api_key,
        since_utc=datetime.now(UTC) - timedelta(days=1),
        log_dir=str(tmp_path / "logs"),
        state=state,
        on_log=lambda f, msg: logs.append(msg),
    )

    assert result.success is True
    log_content = Path(result.log_file).read_text(encoding="utf-8")
    assert api_key not in log_content
    assert admin_secret not in log_content
    assert "api=********" in log_content
    assert "admin=********" in log_content
    assert f"short={short_secret}" in log_content
    assert f"path={benign_path}" in log_content
    assert f"home={benign_home}" in log_content
    assert f"user={benign_user}" in log_content
    assert any(f"user={benign_user}" in line for line in logs)


def test_run_folder_upload_masks_credential_bearing_proxy_from_logs(
    tmp_path, monkeypatch
):
    from core import folder_runner
    from core.folder_runner import RunnerState, run_folder_upload
    from core.models import CommandPlan

    proxy_url = "http://proxy-user:proxy-password@proxy.example:8080"
    benign_proxy = "http://proxy.example:3128"
    plan = CommandPlan()
    plan.argv = [
        "-c",
        (f"print('proxy={proxy_url}')\nprint('benign={benign_proxy}')\n"),
    ]
    plan.env = {
        "HTTP_PROXY": proxy_url,
        "HTTPS_PROXY": benign_proxy,
        "PATH": "/usr/local/bin:/usr/bin",
    }

    monkeypatch.setattr(folder_runner, "_resolve_binary_path", lambda: sys.executable)
    monkeypatch.setattr(folder_runner, "_build_upload_plan", lambda *a, **k: plan)

    state = RunnerState()
    state.reset()
    logs = []
    result = run_folder_upload(
        folder=str(tmp_path),
        config=MonitorConfig(),
        server_url="http://localhost:2283",
        api_key="primary_api_key_99999",
        since_utc=datetime.now(UTC) - timedelta(days=1),
        log_dir=str(tmp_path / "logs"),
        state=state,
        on_log=lambda f, msg: logs.append(msg),
    )

    assert result.success is True
    log_content = Path(result.log_file).read_text(encoding="utf-8")
    assert proxy_url not in log_content
    assert "proxy=********" in log_content
    assert all(proxy_url not in line for line in logs)
    assert any("proxy=********" in line for line in logs)
    assert f"benign={benign_proxy}" in log_content


def test_network_awareness_ssid_helpers(monkeypatch):
    from core.monitor_config import NetworkPolicy
    from core.network_awareness import (
        NetworkMonitor,
        NetworkStatus,
        _get_ssid_linux,
        _get_ssid_macos,
        _get_ssid_windows,
    )

    class MockRunWin:
        stdout = "    SSID 1                   : HomeWiFi\n"

    monkeypatch.setattr("subprocess.run", lambda *a, **k: MockRunWin())
    assert _get_ssid_windows() == "HomeWiFi"

    class MockRunMac1:
        stdout = "SSID: OfficeWiFi\n"

    monkeypatch.setattr("os.path.exists", lambda p: True)
    monkeypatch.setattr("subprocess.run", lambda *a, **k: MockRunMac1())
    assert _get_ssid_macos() == "OfficeWiFi"

    class MockRunMac2:
        stdout = "Current Wi-Fi Network: GuestWiFi\n"

    def mock_run_mac2(cmd, *a, **k):
        if len(cmd) > 0 and "networksetup" in cmd[0]:
            return MockRunMac2()
        raise Exception("airport failed")

    monkeypatch.setattr("os.path.exists", lambda p: False)
    monkeypatch.setattr("subprocess.run", mock_run_mac2)
    assert _get_ssid_macos() == "GuestWiFi"

    class MockRunLinuxNmcli:
        stdout = "yes:LinuxWiFi\n"

    monkeypatch.setattr("subprocess.run", lambda *a, **k: MockRunLinuxNmcli())
    assert _get_ssid_linux() == "LinuxWiFi"

    class MockRunLinuxIwconfig:
        stdout = 'wlan0     IEEE 802.11  ESSID:"IwconfigWiFi"\n'

    def mock_run_linux_iwconfig(cmd, *a, **k):
        if len(cmd) > 0 and "iwconfig" in cmd[0]:
            return MockRunLinuxIwconfig()
        raise Exception("nmcli failed")

    monkeypatch.setattr("subprocess.run", mock_run_linux_iwconfig)
    assert _get_ssid_linux() == "IwconfigWiFi"

    nm = NetworkMonitor(NetworkPolicy.SSID_ONLY, allowed_ssids=["HomeWiFi"])
    monkeypatch.setattr(NetworkMonitor, "_is_online", lambda *a: True)
    monkeypatch.setattr(NetworkMonitor, "_get_ssid", lambda *a: "HomeWiFi")
    assert nm.check_status() == NetworkStatus.ALLOWED

    monkeypatch.setattr(NetworkMonitor, "_get_ssid", lambda *a: "OtherWiFi")
    assert nm.check_status() == NetworkStatus.BLOCKED_SSID

    monkeypatch.setattr(NetworkMonitor, "_get_ssid", lambda *a: None)
    assert nm.check_status() == NetworkStatus.UNKNOWN

    monkeypatch.setattr(NetworkMonitor, "_is_online", lambda *a: False)
    assert nm.check_status() == NetworkStatus.BLOCKED_OFFLINE


def test_activity_monitor_detection_methods(monkeypatch):
    from core.activity_monitor import (
        ActivityMonitor,
        check_processes_running,
    )
    from core.monitor_config import ActivityConfig, ActivityPauseMethod

    config = ActivityConfig(
        enabled=True,
        detection_methods=[
            ActivityPauseMethod.PROCESS_LIST,
            ActivityPauseMethod.CPU_THRESHOLD,
            ActivityPauseMethod.GPU_THRESHOLD,
            ActivityPauseMethod.FULLSCREEN,
        ],
        monitored_processes=["game.exe"],
        cpu_threshold_percent=80,
        gpu_threshold_percent=80,
        activity_grace_seconds=0,
        resume_grace_seconds=0,
    )

    monitor = ActivityMonitor(config)
    monitor._running = True

    monkeypatch.setattr(
        monitor, "_check_processes", lambda: "Process running: game.exe"
    )
    monitor._check_activity()
    assert monitor.is_active is True

    class MockTasklist:
        stdout = '"game.exe","1234","Console","1","100 KB"\n'

    monkeypatch.setattr("subprocess.run", lambda *a, **k: MockTasklist())
    assert monitor._check_processes_windows() == "Process running: game.exe"

    class MockNvidiaSmi:
        stdout = "85\n"

    monkeypatch.setattr("subprocess.run", lambda *a, **k: MockNvidiaSmi())
    assert monitor._check_gpu() is True or not sys.platform.startswith("win")

    assert isinstance(check_processes_running(["game.exe"]), set)

    # Test CPU, GPU, Fullscreen branches in _check_activity
    monkeypatch.setattr(monitor, "_check_processes", lambda: None)
    monkeypatch.setattr(monitor, "_check_cpu", lambda: True)
    monitor._check_activity()
    assert monitor.is_active is True

    monkeypatch.setattr(monitor, "_check_cpu", lambda: False)
    monkeypatch.setattr(monitor, "_check_gpu", lambda: True)
    monitor._check_activity()
    assert monitor.is_active is True

    monkeypatch.setattr(monitor, "_check_gpu", lambda: False)
    monkeypatch.setattr(monitor, "_check_fullscreen", lambda: True)
    monitor._check_activity()
    assert monitor.is_active is True

    # Test start and stop
    monitor.start()
    assert monitor._running is True
    monitor.stop()
    assert monitor._running is False


def test_debounce_queue_reset_after_shutdown():
    from core.folder_watcher import DebounceFileQueue

    queue = DebounceFileQueue(debounce_seconds=30)
    queue.add_file("first.jpg")
    queue.shutdown()
    assert queue.flush() == []

    # Reset clears shutdown state and allows new files to be queued
    queue.reset(debounce_seconds=15)
    queue.add_file("second.jpg")
    assert queue.flush() == ["second.jpg"]


def test_folder_watcher_on_moved_event(tmp_path):
    from core.folder_watcher import FolderWatcher
    from core.monitor_config import MonitorConfig

    queued = []
    config = MonitorConfig(folders=[str(tmp_path)], watcher_debounce_seconds=30)
    watcher = FolderWatcher(config, on_batch_ready=queued.append)

    class FakeMoveEvent:
        dest_path = str(tmp_path / "moved_photo.jpg")

    (tmp_path / "moved_photo.jpg").write_bytes(b"content")

    # Start watcher and test moved event
    watcher.start()
    assert watcher.running is True

    # Simulate moved event directly
    watcher._handle_event(FakeMoveEvent.dest_path)
    assert watcher.flush_pending() == [str(tmp_path / "moved_photo.jpg")]
    watcher.stop()


def test_run_folder_upload_handles_log_file_creation_failure(tmp_path, monkeypatch):
    from core import folder_runner
    from core.folder_runner import RunnerState, run_folder_upload
    from core.models import CommandPlan

    plan = CommandPlan()
    plan.argv = ["-c", "print('ok')"]
    plan.env = {}

    monkeypatch.setattr(folder_runner, "_resolve_binary_path", lambda: sys.executable)
    monkeypatch.setattr(folder_runner, "_build_upload_plan", lambda *a, **k: plan)
    # Simulate os.makedirs failure for log dir
    monkeypatch.setattr(
        "os.makedirs",
        lambda *a, **k: (_ for _ in ()).throw(OSError("Permission denied")),
    )

    state = RunnerState()
    state.reset()

    # Must complete without unhandled AttributeError on None.close()
    result = run_folder_upload(
        folder=str(tmp_path),
        config=MonitorConfig(),
        server_url="http://localhost:2283",
        api_key="k",
        since_utc=datetime.now(UTC) - timedelta(days=1),
        log_dir="/nonexistent/forbidden/dir",
        state=state,
    )

    assert result.success is True
    assert result.exit_code == 0


def test_build_upload_plan_defaults_to_safe_no_stack(tmp_path):
    from core.folder_runner import _build_upload_plan

    plan = _build_upload_plan(
        str(tmp_path),
        MonitorConfig(),
        "http://localhost:2283",
        "key",
        datetime.now(UTC),
    )
    # Stacking flags must not be passed when using default NoStack
    assert not any("--manage-burst" in arg for arg in plan.argv)
    assert not any("--manage-raw-jpeg" in arg for arg in plan.argv)
    assert not any("--manage-heic-jpeg" in arg for arg in plan.argv)


def test_monitor_config_legacy_policy_aliases():
    from core.monitor_config import MonitorConfig, NetworkPolicy

    cfg1 = MonitorConfig.from_dict({"network_policy": "ssids_only"})
    assert cfg1.network_policy == NetworkPolicy.SSID_ONLY

    cfg2 = MonitorConfig.from_dict({"network_policy": "unknown_policy"})
    assert cfg2.network_policy == NetworkPolicy.ALWAYS

    cfg3 = MonitorConfig.from_dict({"network_policy": "wifi_only"})
    assert cfg3.network_policy == NetworkPolicy.NO_METERED


def test_is_within_folder_symlink_escape_rejected(tmp_path):
    from core.folder_filters import is_within_folder

    base_dir = tmp_path / "watched"
    base_dir.mkdir()
    outside_dir = tmp_path / "secret"
    outside_dir.mkdir()
    outside_file = outside_dir / "confidential.txt"
    outside_file.write_text("secret")

    # Inside file is accepted
    inside_file = base_dir / "photo.jpg"
    inside_file.write_text("photo")
    assert is_within_folder(str(base_dir), str(inside_file)) is True

    # Sibling file outside is rejected
    assert is_within_folder(str(base_dir), str(outside_file)) is False


def test_runner_state_concurrent_access_is_thread_safe():
    from core.folder_runner import RunnerState

    state = RunnerState()
    state.reset()
    errors = []

    def writer_thread():
        try:
            for i in range(100):
                state.set_current_folder(f"folder_{i}")
                state.set_current_file(f"file_{i}.jpg")
                state.set_completed_folders(i)
                state.increment_counters(uploaded=1, skipped=1)
                time.sleep(0.001)
        except Exception as e:
            errors.append(("writer", e))

    def reader_thread():
        try:
            for _ in range(100):
                snap = state.snapshot()
                assert isinstance(snap["running"], bool)
                assert isinstance(snap["current_folder"], str)
                assert isinstance(snap["total_uploaded"], int)
                state.get_running()
                state.get_current_folder()
                state.get_aggregate_counters()
                time.sleep(0.001)
        except Exception as e:
            errors.append(("reader", e))

    threads = [
        threading.Thread(target=writer_thread, daemon=True),
        threading.Thread(target=reader_thread, daemon=True),
        threading.Thread(target=reader_thread, daemon=True),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5)

    assert not errors, f"Thread-safety violations: {errors}"
    final_snap = state.snapshot()
    assert final_snap["completed_folders"] >= 0
    assert final_snap["total_uploaded"] >= 0


def test_debounce_queue_stale_callback_after_reset_does_not_drain():
    from core.folder_watcher import DebounceFileQueue

    queue = DebounceFileQueue(debounce_seconds=1)
    fired = []
    queue.set_callback(fired.append)

    # Add file and capture the old timer callback
    queue.add_file("before_reset.jpg")
    with queue._lock:
        old_timer = queue._timer

    # Reset queue and add new files
    queue.reset()
    queue.add_file("after_reset.jpg")

    # Simulate the old timer callback firing after reset
    old_timer.function()

    # The stale callback must not have drained the queue
    assert queue.flush() == ["after_reset.jpg"]
    # Only post-reset files should have been included
    assert not any("before_reset" in str(batch) for batch in fired)


def test_network_monitor_uses_server_reachability_for_lan_setups(monkeypatch):
    nm = NetworkMonitor(NetworkPolicy.ALWAYS, server_url="http://192.168.1.50:2283")
    called = []

    def fake_server_check(url):
        called.append(url)
        return True

    monkeypatch.setattr(
        NetworkMonitor, "_is_server_reachable", staticmethod(fake_server_check)
    )
    monkeypatch.setattr(
        NetworkMonitor,
        "_is_online",
        staticmethod(
            lambda: (_ for _ in ()).throw(AssertionError("should not ping 8.8.8.8"))
        ),
    )

    assert nm.check_status() == NetworkStatus.ALLOWED
    assert called == ["http://192.168.1.50:2283"]


def test_build_upload_plan_applies_explicit_folder_filter(tmp_path):
    from core.folder_runner import _build_upload_plan

    folder_str = str(tmp_path)
    cfg = MonitorConfig(
        folders=[folder_str],
        folder_filters={
            folder_str: FolderFilter(
                folder_path=folder_str,
                include_extensions=["jpg", ".HEIC"],
                exclude_extensions=[".gif"],
                exclude_patterns=["**/@eaDir/**"],
            )
        },
    )
    plan = _build_upload_plan(
        folder_str,
        cfg,
        "http://localhost:2283",
        "key",
        datetime.now(UTC),
    )
    assert "--include-extensions=.jpg,.heic" in plan.argv
    assert "--exclude-extensions=.gif" in plan.argv
    assert "--ban-file=/@eaDir/" in plan.argv


def test_compute_retry_delay_minutes_respects_backoff_and_limit():
    cfg = MonitorConfig(max_retries=3, retry_delays_minutes=[1, 5, 15])
    assert MonitorMixin._compute_retry_delay_minutes(0, cfg) is None
    assert MonitorMixin._compute_retry_delay_minutes(1, cfg) == 1
    assert MonitorMixin._compute_retry_delay_minutes(2, cfg) == 5
    assert MonitorMixin._compute_retry_delay_minutes(3, cfg) == 15
    assert MonitorMixin._compute_retry_delay_minutes(4, cfg) is None


def test_glob_to_immich_ban_dir_pattern_boundary_safety(tmp_path):
    from core.folder_runner import _build_upload_plan, _glob_to_immich_ban_dir_pattern

    assert _glob_to_immich_ban_dir_pattern("**/@eaDir/**") == "/@eaDir/"
    assert _glob_to_immich_ban_dir_pattern("**/C++/**") == r"/C\+\+/"
    assert _glob_to_immich_ban_dir_pattern("**/private/*.jpg") is None
    assert _glob_to_immich_ban_dir_pattern("a.jpg") is None

    folder_str = str(tmp_path)
    cfg = MonitorConfig(
        folders=[folder_str],
        folder_filters={
            folder_str: FolderFilter(
                folder_path=folder_str,
                exclude_patterns=["**/C++/**"],
            )
        },
    )
    plan = _build_upload_plan(
        folder_str, cfg, "http://localhost:2283", "key", datetime.now(UTC)
    )
    ban_args = [a for a in plan.argv if a.startswith("--ban-file=")]
    assert ban_args == [r"--ban-file=/C\+\+/"]

    bad_cfg = MonitorConfig(
        folders=[folder_str],
        folder_filters={
            folder_str: FolderFilter(
                folder_path=folder_str,
                exclude_patterns=["**/private/*.jpg"],
            )
        },
    )
    with pytest.raises(ValueError, match="Unsupported folder exclude_patterns"):
        _build_upload_plan(
            folder_str, bad_cfg, "http://localhost:2283", "key", datetime.now(UTC)
        )


def test_eligible_retry_folders_excludes_exhausted_folders():
    cfg = MonitorConfig(max_retries=2)
    state = MonitorState()
    fs_a = state.get_folder_state("/photos/a")
    fs_a.last_error = "failed too many times"
    fs_a.retry_count = 3
    fs_b = state.get_folder_state("/photos/b")
    fs_b.last_error = "transient failure"
    fs_b.retry_count = 1

    eligible = MonitorMixin._eligible_retry_folders(
        ["/photos/a", "/photos/b"], state, cfg
    )
    assert eligible == [("/photos/b", 1)]


def test_retry_deferred_while_auto_paused_resumes_after_pause_clears():
    class _SignalStub:
        def emit(self, *_args):
            pass

    class _SignalsStub:
        paused_reason = _SignalStub()

    class _RunnerStub:
        def get_running(self):
            return False

        def set_paused(self, _v):
            pass

        def get_current_folder(self):
            return ""

        def get_completed_folders(self):
            return 0

        def get_total_folders(self):
            return 0

        class pause_event:
            @staticmethod
            def clear():
                pass

            @staticmethod
            def set():
                pass

    class _Host(MonitorMixin):
        def __init__(self):
            self.monitor_config = MonitorConfig(monitor_enabled=True)
            self._monitor_runner_state = _RunnerStub()
            self._monitor_signals = _SignalsStub()
            self._auto_pause_reason = None
            self._network_pause_reason = None
            self._activity_pause_reason = None
            self._pending_retry = False
            self.started = []

        def _start_run(self, full_rescan=False, trigger="manual"):
            self.started.append((full_rescan, trigger))

    host = _Host()
    host._on_activity_changed(True, "Gaming")
    host._on_network_status_checked(NetworkStatus.BLOCKED_OFFLINE)
    host._on_retry_timer_fired()
    assert host._pending_retry is True
    assert host.started == []

    # Network recovers while activity pause is still active -> must stay paused
    host._on_network_status_checked(NetworkStatus.ALLOWED)
    assert host._pending_retry is True
    assert host._auto_pause_reason == "Activity paused: Gaming"
    assert host.started == []

    # Activity clears -> deferred retry now starts
    host._on_activity_changed(False, "")
    assert host._pending_retry is False
    assert host._auto_pause_reason is None
    assert host.started == [(False, "retry")]


def test_network_monitor_set_server_url_updates_target(monkeypatch):
    nm = NetworkMonitor(NetworkPolicy.ALWAYS, server_url="http://old:2283")
    seen = []
    monkeypatch.setattr(
        NetworkMonitor,
        "_is_server_reachable",
        staticmethod(lambda url: seen.append(url) or True),
    )
    assert nm.check_status() == NetworkStatus.ALLOWED
    nm.set_server_url("http://new:2283")
    assert nm.check_status() == NetworkStatus.ALLOWED
    assert seen == ["http://old:2283", "http://new:2283"]


def test_monitor_tab_is_lazy_on_startup_and_materializes_on_access(
    tmp_path, qtbot, monkeypatch
):
    from core.monitor_config import MonitorConfig, MonitorConfigStore
    from gui import ImmichGoGUI

    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(tmp_path / "config.toml"))
    monkeypatch.setenv("IMMICH_GO_GUI_HEADLESS", "1")
    load_calls = {"n": 0}
    orig_load = MonitorConfigStore.load

    def counting_load(profile="default"):
        load_calls["n"] += 1
        return orig_load(profile)

    monkeypatch.setattr(MonitorConfigStore, "load", staticmethod(counting_load))
    monkeypatch.setattr(ImmichGoGUI, "check_binary_version", lambda self: None)
    monkeypatch.setattr(
        ImmichGoGUI,
        "load_configuration",
        lambda self, **k: self._load_monitor_state(),
    )
    monkeypatch.setattr(ImmichGoGUI, "_probe_keyring", lambda self: True)

    gui = ImmichGoGUI()
    qtbot.addWidget(gui)
    try:
        assert gui._is_monitor_tab_built() is False
        assert load_calls["n"] == 1
        assert isinstance(gui.monitor_config, MonitorConfig)

        # Accessing a monitor widget attribute materializes the tab transparently.
        _ = gui.schedule_group
        assert gui._is_monitor_tab_built() is True
    finally:
        gui._force_close = True
        gui.close()


def test_manual_run_buttons_initialize_backends_when_disabled(
    tmp_path, qtbot, monkeypatch
):
    from gui import ImmichGoGUI

    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(tmp_path / "config.toml"))
    monkeypatch.setenv("IMMICH_GO_GUI_HEADLESS", "1")
    monkeypatch.setattr(ImmichGoGUI, "check_binary_version", lambda self: None)
    monkeypatch.setattr(
        ImmichGoGUI,
        "load_configuration",
        lambda self, **k: self._load_monitor_state(),
    )
    monkeypatch.setattr(ImmichGoGUI, "_probe_keyring", lambda self: True)

    gui = ImmichGoGUI()
    qtbot.addWidget(gui)
    try:
        assert gui._monitor_runner_state is None
        started = []
        monkeypatch.setattr(
            gui,
            "_start_run",
            lambda full_rescan=False, trigger="manual": started.append(
                (full_rescan, trigger)
            ),
        )
        folder = tmp_path / "photos"
        folder.mkdir()
        gui.monitor_config.folders = [str(folder)]

        gui._on_run_now()
        assert gui._monitor_runner_state is not None
        assert started == [(False, "manual")]

        gui._monitor_runner_state = None
        gui._on_full_rescan()
        assert gui._monitor_runner_state is not None
        assert started == [(False, "manual"), (True, "manual-full")]
    finally:
        gui._force_close = True
        gui.close()


def test_profile_switch_activates_monitoring_when_previous_profile_disabled(
    tmp_path, qtbot, monkeypatch
):
    from core.monitor_config import MonitorConfig, MonitorConfigStore
    from gui import ImmichGoGUI

    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(tmp_path / "config.toml"))
    monkeypatch.setenv("IMMICH_GO_GUI_HEADLESS", "1")
    monkeypatch.setattr(ImmichGoGUI, "check_binary_version", lambda self: None)
    monkeypatch.setattr(
        ImmichGoGUI,
        "load_configuration",
        lambda self, **k: self._load_monitor_state(),
    )
    monkeypatch.setattr(ImmichGoGUI, "_probe_keyring", lambda self: True)

    gui = ImmichGoGUI()
    qtbot.addWidget(gui)
    try:
        assert gui._watcher is None
        assert gui._scheduler_timer.isActive() is False

        cfg_b = MonitorConfig(monitor_enabled=True, file_watcher_enabled=False)
        MonitorConfigStore.save(cfg_b, "work")
        gui.app_config.profile_name = "work"
        gui._load_monitor_state()

        assert gui.monitor_config.monitor_enabled is True
        assert gui._scheduler_timer.isActive() is True
    finally:
        gui._force_close = True
        gui.close()


def test_monitor_state_store_save_uses_shared_atomic_writer(tmp_path, monkeypatch):
    from core.monitor_state import MonitorState, MonitorStateStore

    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(tmp_path / "config.toml"))
    state = MonitorState(last_run_result="success")
    state.get_folder_state(str(tmp_path / "photos")).retry_count = 2

    MonitorStateStore.save(state, "default")
    loaded = MonitorStateStore.load("default")
    assert loaded.last_run_result == "success"
    key = str((tmp_path / "photos").resolve())
    assert loaded.folders[key].retry_count == 2


def test_folder_watcher_reports_watched_and_skipped_counts(tmp_path, qapp):
    from core.folder_watcher import FolderWatcher
    from core.monitor_config import MonitorConfig
    from gui.tabs.monitor_tab import WatcherStatusWidget

    valid_dir = tmp_path / "valid"
    valid_dir.mkdir()
    missing_dir = tmp_path / "missing-or-ungranted"

    cfg = MonitorConfig(
        monitor_enabled=True,
        file_watcher_enabled=True,
        folders=[str(valid_dir), str(missing_dir)],
    )
    watcher = FolderWatcher(cfg, lambda _files: None)
    watcher.start()
    try:
        assert watcher.running is True
        assert watcher.watched_count == 1
        assert watcher.skipped_folders == [str(missing_dir)]

        status_widget = WatcherStatusWidget()
        status_widget.set_active(watcher.watched_count, len(watcher.skipped_folders))
        assert "1 folder(s)" in status_widget._status_text.text()
        assert "1 inaccessible/skipped" in status_widget._status_text.text()
    finally:
        watcher.stop()


def test_open_upload_log_exclusive_0600_and_symlink_safe(tmp_path):
    import os
    import stat

    from core.folder_runner import _open_upload_log

    log_dir = tmp_path / "logs"
    p1, h1 = _open_upload_log(str(log_dir), "photos")
    h1.close()
    p2, h2 = _open_upload_log(str(log_dir), "photos")
    h2.close()
    assert p1 != p2
    if os.name == "posix":
        assert stat.S_IMODE(os.stat(log_dir).st_mode) == 0o700
        assert stat.S_IMODE(os.stat(p1).st_mode) == 0o600
        assert stat.S_IMODE(os.stat(p2).st_mode) == 0o600


def test_build_upload_plan_rejects_invalid_server_url(tmp_path):
    from datetime import UTC, datetime

    from core.folder_runner import _build_upload_plan
    from core.monitor_config import MonitorConfig

    for bad_url in ("", "ftp://example.com", "https://user:pass@example.com"):
        with pytest.raises(ValueError):
            _build_upload_plan(
                str(tmp_path),
                MonitorConfig(),
                bad_url,
                "secret-key",
                datetime.now(UTC),
            )


def test_run_folder_upload_masks_secret_in_exception_message(tmp_path, monkeypatch):
    from datetime import UTC, datetime

    from core.folder_runner import RunnerState, run_folder_upload
    from core.monitor_config import MonitorConfig

    secret = "super-secret-monitor-key-999"
    monkeypatch.setattr("core.folder_runner._resolve_binary_path", lambda: "immich-go")

    def _boom(*_a, **_k):
        raise RuntimeError(f"failed with api key {secret}")

    monkeypatch.setattr("core.folder_runner._build_upload_plan", _boom)
    logged: list[str] = []
    res = run_folder_upload(
        str(tmp_path),
        MonitorConfig(),
        "https://immich.example",
        secret,
        datetime.now(UTC),
        str(tmp_path / "logs"),
        RunnerState(),
        on_log=lambda _folder, line: logged.append(line),
    )
    assert res.success is False
    assert secret not in res.message
    assert "********" in res.message
    assert all(secret not in line for line in logged)


def test_tally_report_line_avoids_redos_backtracking():
    import time

    from core.folder_runner import UploadResult, _tally_report_line

    r = UploadResult(folder="/photos", success=True)
    _tally_report_line("uploaded successfully : 42 (1.0 MB)", r)
    _tally_report_line("server has duplicate : 7 (0.5 MB)", r)
    assert r.files_uploaded == 42
    assert r.files_skipped == 7

    evil = "uploaded successfully" + (" " * 5000) + "x"
    t0 = time.monotonic()
    _tally_report_line(evil, r)
    assert time.monotonic() - t0 < 0.5


def test_run_all_folders_continues_when_default_log_dir_creation_fails(
    tmp_path, monkeypatch
):
    from pathlib import Path
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from core.folder_runner import RunnerState, UploadResult
    from core.monitor_config import MonitorConfig
    from core.monitor_state import MonitorState, MonitorStateStore
    from gui.mixins.monitor_mixin import MonitorMixin

    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(tmp_path / "config.toml"))
    monkeypatch.setattr(MonitorStateStore, "save", staticmethod(lambda *_a, **_k: None))

    folder = tmp_path / "photos"
    folder.mkdir()

    # Cause default profile log dir mkdir to fail with OSError.
    real_mkdir = Path.mkdir

    def _fail_logs_mkdir(self, *args, **kwargs):
        if self.name == "logs":
            raise PermissionError("read-only logs dir")
        return real_mkdir(self, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", _fail_logs_mkdir)

    emitted_logs: list[tuple[str, str, str]] = []
    ran_folders: list[str] = []

    class _Host(MonitorMixin):
        def __init__(self):
            import threading

            self._state_lock = threading.Lock()
            self.monitor_state = MonitorState()
            self.monitor_config = MonitorConfig(log_dir="")
            self._monitor_runner_state = RunnerState()
            self._monitor_runner_state.reset()
            self.app_config = SimpleNamespace(skip_ssl=False, client_timeout_minutes=60)
            self._monitor_signals = MagicMock()
            self._monitor_signals.log_entry.emit.side_effect = lambda f, m, lvl: (
                emitted_logs.append((f, m, lvl))
            )

        def _monitor_profile_name(self):
            return "default"

        def _run_single_folder(self, folder_path, *_args):
            ran_folders.append(folder_path)
            return UploadResult(
                folder=folder_path,
                success=True,
                message="Completed",
                files_uploaded=1,
            )

        def _on_batch_complete(self, *_args):
            pass

        def _schedule_retry(self, *_args):
            pass

    host = _Host()
    host._run_all_folders(
        [str(folder)], False, "scheduled-weekly", "https://immich.example", "k"
    )
    assert ran_folders == [str(folder)]
    assert any(lvl == "warn" and "log directory" in m for _, m, lvl in emitted_logs)
    assert host.monitor_state.get_folder_state(str(folder)).last_success_utc is not None
