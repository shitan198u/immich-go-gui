"""Regression tests for PR B core audit bug fixes."""

from __future__ import annotations

import sys
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from core.activity_monitor import ActivityMonitor
from core.advanced_flags import advanced_flag_args, validate_advanced_state
from core.binary_manager import BinaryManager, parse_version_output
from core.command_builder import (
    build_environment,
    build_plan_from_state,
    collect_safety_warnings,
)
from core.config_manager import SecretStore, load_config
from core.flag_registry import FlagDef
from core.folder_runner import _build_upload_plan, run_folder_upload
from core.models import RunRecord, RunStatus
from core.monitor_config import ActivityConfig, MonitorConfig
from core.network import ConnectionTestResult, check_preflight_server_connection
from core.network_awareness import NetworkMonitor, _get_ssid_linux
from core.profile_manager import (
    clear_profiles_cache,
    create_profile,
    delete_profile,
    profile_config_path,
    profile_dir,
    profile_secrets_path,
    rename_profile,
    validate_profile_name,
)
from core.run_engine import RunController
from core.run_history import clear_run_history, history_file_path
from core.validation import validate_date_range

# ── 1. core/command_builder.py ──────────────────────────────────────


def test_build_environment_no_dest_fallback_on_upload_immich():
    env = build_environment(
        tab_key="upload-immich",
        server="https://dest.example",
        api_key="dest-key",
        from_server="",
        from_api_key="",
        base_env={},
    )
    assert env["IMMICH_GO_UPLOAD_SERVER"] == "https://dest.example"
    assert env["IMMICH_GO_UPLOAD_API_KEY"] == "dest-key"
    assert "IMMICH_GO_UPLOAD_FROM_IMMICH_FROM_SERVER" not in env
    assert "IMMICH_GO_UPLOAD_FROM_IMMICH_FROM_API_KEY" not in env


def test_build_environment_keeps_dest_fallback_on_archive_immich():
    env = build_environment(
        tab_key="archive-immich",
        server="https://src.example",
        api_key="src-key",
        from_server="",
        from_api_key="",
        base_env={},
    )
    assert env["IMMICH_GO_ARCHIVE_FROM_IMMICH_FROM_SERVER"] == "https://src.example"
    assert env["IMMICH_GO_ARCHIVE_FROM_IMMICH_FROM_API_KEY"] == "src-key"


def test_collect_safety_warnings_honors_pause_jobs_key():
    warnings = collect_safety_warnings(
        tab_key="upload-folder",
        config_state={"server": "http://localhost:2283", "api_key": "k"},
        advanced_state={"pause-jobs": {"enabled": True, "value": False}},
    )
    assert not any("Admin API Key" in w for w in warnings)


def test_collect_safety_warnings_archive_immich_accepts_config_admin_key():
    warnings = collect_safety_warnings(
        tab_key="archive-immich",
        config_state={
            "server": "http://localhost:2283",
            "api_key": "k",
            "admin_api_key": "  cfg-admin-secret  ",
        },
        advanced_state={"from-pause-jobs": {"enabled": True, "value": True}},
    )
    assert not any("Source job pausing enabled" in w for w in warnings)


def test_build_plan_whitespace_admin_key_and_emission_log_dedup():
    plan = build_plan_from_state(
        tab_key="upload-folder",
        config_state={
            "server": "http://localhost:2283",
            "api_key": "k",
            "admin_api_key": "   ",
        },
        tab_state={"path": "/photos"},
        advanced_state={"pause-jobs": {"enabled": True, "value": True}},
        binary_path="./immich-go",
    )
    assert "--pause-immich-jobs=false" in plan.argv
    assert "--pause-immich-jobs" not in plan.argv
    assert any("Admin API Key" in w for w in plan.warnings)

    pause_log_entries = [
        e
        for e in plan.emission_log
        if str(e.get("flag", "")).lstrip("-").split("=", 1)[0] == "pause-immich-jobs"
    ]
    assert len(pause_log_entries) == 1
    assert pause_log_entries[0]["source"] == "safety"
    assert pause_log_entries[0]["flag"] == "--pause-immich-jobs=false"


# ── 2. core/network.py ──────────────────────────────────────────────


def test_preflight_propagates_global_skip_ssl_and_respects_advanced(monkeypatch):
    calls: list[tuple[str, bool]] = []

    def _fake_test(url, api_key, *, skip_ssl=False, timeout=3.0, allow_local=True):
        calls.append((url, skip_ssl))
        return ConnectionTestResult(ok=True, message="ok")

    monkeypatch.setattr("core.network.test_immich_connection", _fake_test)

    cfg = {"server": "https://dest.example", "api_key": "dk", "skip-ssl": True}
    tab = {"from-server": "https://src.example", "from-api-key": "sk"}

    # Propagates global skip-ssl=True
    check_preflight_server_connection("upload-immich", cfg, tab)
    assert calls == [("https://dest.example", True), ("https://src.example", True)]

    # Explicit tab_state override False
    calls.clear()
    check_preflight_server_connection(
        "upload-immich", cfg, {**tab, "from-skip-ssl": False}
    )
    assert calls == [("https://dest.example", True), ("https://src.example", False)]

    # Enabled advanced_state override False
    calls.clear()
    check_preflight_server_connection(
        "upload-immich",
        cfg,
        tab,
        advanced_state={"from-skip-ssl": {"enabled": True, "value": False}},
    )
    assert calls == [("https://dest.example", True), ("https://src.example", False)]

    # Enabled advanced_state override True when global skip-ssl is False
    calls.clear()
    check_preflight_server_connection(
        "upload-immich",
        {**cfg, "skip-ssl": False},
        tab,
        advanced_state={"from-skip-ssl": {"enabled": True, "value": True}},
    )
    assert calls == [("https://dest.example", False), ("https://src.example", True)]


# ── 3. core/profile_manager.py ──────────────────────────────────────


@pytest.mark.parametrize(
    "name",
    ["CON", "con", "PRN", "AUX", "NUL", "COM1", "com9", "LPT1", "lpt9"],
)
def test_validate_profile_name_rejects_windows_reserved(name):
    valid, err = validate_profile_name(name)
    assert valid is False
    assert err and "Windows" in err


def test_profile_copy_and_rename_succeed_with_keyring_disabled(tmp_path, monkeypatch):
    cfg_dir = tmp_path / "cfg"
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(cfg_dir / "config.toml"))
    monkeypatch.setenv("IMMICH_GO_GUI_NO_KEYRING", "1")
    clear_profiles_cache()

    create_profile("alpha")
    profile_config_path("alpha").write_text(
        'server = "http://a"\n\n[secrets]\nprovider = "config"\n',
        encoding="utf-8",
    )
    profile_secrets_path("alpha").write_text(
        'api_key = "secret-a"\nadmin_api_key = "admin-a"\n', encoding="utf-8"
    )

    # Should not call SecretStore.copy_secrets for file-backed profile
    monkeypatch.setattr(
        SecretStore,
        "copy_secrets",
        staticmethod(lambda _s, _d: (_ for _ in ()).throw(AssertionError("called"))),
    )

    create_profile("beta", copy_from="alpha")
    assert (
        profile_secrets_path("beta").read_text(encoding="utf-8")
        == 'api_key = "secret-a"\nadmin_api_key = "admin-a"\n'
    )

    rename_profile("beta", "gamma")
    assert not profile_dir("beta").exists()
    assert (
        profile_secrets_path("gamma").read_text(encoding="utf-8")
        == 'api_key = "secret-a"\nadmin_api_key = "admin-a"\n'
    )


def test_profile_copy_and_rename_fail_closed_when_keyring_disabled(
    tmp_path, monkeypatch
):
    cfg_dir = tmp_path / "cfg"
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(cfg_dir / "config.toml"))
    monkeypatch.setenv("IMMICH_GO_GUI_NO_KEYRING", "1")
    monkeypatch.delenv("IMMICH_GO_GUI_API_KEY", raising=False)
    monkeypatch.delenv("IMMICH_GO_GUI_ADMIN_API_KEY", raising=False)
    clear_profiles_cache()

    create_profile("alpha")
    profile_config_path("alpha").write_text(
        '[server]\nurl = "http://a"\n\n[secrets]\nprovider = "keyring"\n',
        encoding="utf-8",
    )

    with pytest.raises(RuntimeError, match="keyring is disabled"):
        create_profile("beta", copy_from="alpha")
    assert not profile_dir("beta").exists()

    with pytest.raises(RuntimeError, match="keyring is disabled"):
        rename_profile("alpha", "gamma")
    assert profile_dir("alpha").exists()
    assert not profile_dir("gamma").exists()


def test_file_backed_profile_copy_and_rename_ignore_broken_keyring(
    tmp_path, monkeypatch
):
    cfg_dir = tmp_path / "cfg"
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(cfg_dir / "config.toml"))
    monkeypatch.delenv("IMMICH_GO_GUI_NO_KEYRING", raising=False)
    clear_profiles_cache()

    monkeypatch.setattr(
        SecretStore,
        "copy_secrets",
        staticmethod(lambda _s, _d: (_ for _ in ()).throw(RuntimeError("kr down"))),
    )

    # provider = "file" with both keys concretely present in secrets.toml
    create_profile("fileprof")
    profile_config_path("fileprof").write_text(
        '[secrets]\nprovider = "file"\n', encoding="utf-8"
    )
    profile_secrets_path("fileprof").write_text(
        'api_key = "file-key"\nadmin_api_key = "file-admin"\n', encoding="utf-8"
    )
    create_profile("fileprof_copy", copy_from="fileprof")
    assert (
        profile_secrets_path("fileprof_copy").read_text(encoding="utf-8")
        == 'api_key = "file-key"\nadmin_api_key = "file-admin"\n'
    )
    rename_profile("fileprof_copy", "fileprof_renamed")
    assert profile_dir("fileprof_renamed").exists()

    # provider = "keyring" with authoritative _file_override_keys for both keys
    create_profile("overrideprof")
    profile_config_path("overrideprof").write_text(
        '[secrets]\nprovider = "keyring"\n', encoding="utf-8"
    )
    profile_secrets_path("overrideprof").write_text(
        'api_key = "k1"\nadmin_api_key = "k2"\n_file_override_keys = ["api_key", "admin_api_key"]\n',
        encoding="utf-8",
    )
    create_profile("overrideprof_copy", copy_from="overrideprof")
    rename_profile("overrideprof_copy", "overrideprof_renamed")
    assert profile_dir("overrideprof_renamed").exists()


def test_rename_profile_case_only_uses_two_step_and_preserves_secrets(
    tmp_path, monkeypatch
):
    cfg_dir = tmp_path / "cfg"
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(cfg_dir / "config.toml"))
    monkeypatch.delenv("IMMICH_GO_GUI_NO_KEYRING", raising=False)
    clear_profiles_cache()

    create_profile("work")
    old_dir = profile_dir("work")
    old_dir.mkdir(parents=True, exist_ok=True)
    # Track rename operations to verify temp intermediate step
    renames: list[tuple[str, str]] = []
    orig_rename = Path.rename

    def _spy_rename(self: Path, target):
        renames.append((self.name, Path(target).name))
        return orig_rename(self, target)

    # Simulate case-insensitive filesystem where work and Work are samefile
    orig_exists = Path.exists

    def _fake_exists(self: Path) -> bool:
        if self.name == "Work" and self.parent == old_dir.parent:
            return True
        return orig_exists(self)

    cleared: list[tuple[str, str]] = []
    monkeypatch.setattr(Path, "exists", _fake_exists)
    monkeypatch.setattr(
        "core.profile_manager._same_path",
        lambda a, b: {a.name, b.name} == {"work", "Work"},
    )
    monkeypatch.setattr(Path, "rename", _spy_rename)
    monkeypatch.setattr(SecretStore, "copy_secrets", staticmethod(lambda _s, _d: True))
    monkeypatch.setattr(SecretStore, "slots_alias", staticmethod(lambda _a, _b: True))
    monkeypatch.setattr(
        SecretStore,
        "clear_secret",
        staticmethod(lambda p, k: cleared.append((p, k))),
    )

    rename_profile("work", "Work")
    assert len(renames) == 2
    assert renames[0][0] == "work"
    assert renames[0][1].startswith(".rename-")
    assert renames[1][0].startswith(".rename-")
    assert renames[1][1] == "Work"
    assert cleared == []


def test_rename_profile_case_only_clears_slots_on_case_sensitive_keyring(
    tmp_path, monkeypatch
):
    cfg_dir = tmp_path / "cfg"
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(cfg_dir / "config.toml"))
    monkeypatch.delenv("IMMICH_GO_GUI_NO_KEYRING", raising=False)
    clear_profiles_cache()

    create_profile("work")
    cleared: list[tuple[str, str]] = []
    monkeypatch.setattr(SecretStore, "copy_secrets", staticmethod(lambda _s, _d: True))
    monkeypatch.setattr(SecretStore, "slots_alias", staticmethod(lambda _a, _b: False))
    monkeypatch.setattr(
        SecretStore,
        "clear_secret",
        staticmethod(lambda p, k: cleared.append((p, k))),
    )

    # Case-sensitive keyring: old slot MUST be cleared on success
    rename_profile("work", "Work")
    assert cleared == [("work", "api_key"), ("work", "admin_api_key")]

    # Case-sensitive keyring: new slot MUST be cleared on rollback
    cleared.clear()
    monkeypatch.setattr(
        "core.run_history.rebase_run_history_profile",
        lambda _o, _n: (_ for _ in ()).throw(RuntimeError("rebase fail")),
    )
    with pytest.raises(RuntimeError, match="rebase fail"):
        rename_profile("Work", "work")
    assert cleared == [("work", "api_key"), ("work", "admin_api_key")]


def test_slots_alias_probes_backend_semantics(monkeypatch):
    monkeypatch.delenv("IMMICH_GO_GUI_NO_KEYRING", raising=False)

    # Case-sensitive backend
    cs_store: dict[str, str] = {"work:api_key": "keep-me"}

    class _CaseSensitiveKR:
        def set_password(self, _svc, user, val):
            cs_store[user] = val

        def get_password(self, _svc, user):
            return cs_store.get(user)

        def delete_password(self, _svc, user):
            cs_store.pop(user, None)

    monkeypatch.setattr("core.config_manager._get_keyring", lambda: _CaseSensitiveKR())
    assert SecretStore.slots_alias("work", "Work") is False
    assert cs_store == {"work:api_key": "keep-me"}

    # Case-insensitive backend
    ci_store: dict[str, str] = {"work:api_key": "keep-me"}

    class _CaseInsensitiveKR:
        def set_password(self, _svc, user, val):
            ci_store[user.lower()] = val

        def get_password(self, _svc, user):
            return ci_store.get(user.lower())

        def delete_password(self, _svc, user):
            ci_store.pop(user.lower(), None)

    monkeypatch.setattr(
        "core.config_manager._get_keyring", lambda: _CaseInsensitiveKR()
    )
    assert SecretStore.slots_alias("work", "Work") is True
    assert ci_store == {"work:api_key": "keep-me"}


def test_rename_profile_case_only_rollback_never_clears_secrets(tmp_path, monkeypatch):
    cfg_dir = tmp_path / "cfg"
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(cfg_dir / "config.toml"))
    monkeypatch.delenv("IMMICH_GO_GUI_NO_KEYRING", raising=False)
    clear_profiles_cache()

    create_profile("work")
    cleared: list[tuple[str, str]] = []
    monkeypatch.setattr(SecretStore, "copy_secrets", staticmethod(lambda _s, _d: True))
    monkeypatch.setattr(SecretStore, "slots_alias", staticmethod(lambda _a, _b: True))
    monkeypatch.setattr(
        SecretStore,
        "clear_secret",
        staticmethod(lambda p, k: cleared.append((p, k))),
    )
    monkeypatch.setattr(
        "core.run_history.rebase_run_history_profile",
        lambda _o, _n: (_ for _ in ()).throw(RuntimeError("rebase boom")),
    )

    with pytest.raises(RuntimeError, match="rebase boom"):
        rename_profile("work", "Work")
    assert cleared == []


def test_delete_profile_blocks_live_run_and_updates_index_first(tmp_path, monkeypatch):
    cfg_dir = tmp_path / "cfg"
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(cfg_dir / "config.toml"))
    clear_profiles_cache()

    create_profile("work")
    pdir = profile_dir("work")
    (pdir / "config.toml").write_text("x = 1\n", encoding="utf-8")

    monkeypatch.setattr("core.run_history.profile_has_live_run", lambda _p: True)
    with pytest.raises(RuntimeError, match="active"):
        delete_profile("work")
    assert pdir.exists()

    monkeypatch.setattr("core.run_history.profile_has_live_run", lambda _p: False)
    monkeypatch.setattr(
        "core.profile_manager._save_profiles_index",
        lambda _d: (_ for _ in ()).throw(OSError("disk full")),
    )
    cleared: list[str] = []
    monkeypatch.setattr(
        SecretStore, "clear_secret", staticmethod(lambda p, _k: cleared.append(p))
    )
    with pytest.raises(OSError, match="disk full"):
        delete_profile("work")
    # Neither directory nor secrets were destroyed when index update failed
    assert pdir.exists()
    assert cleared == []


# ── 4. core/run_history.py ──────────────────────────────────────────


def test_clear_run_history_strict_on_corrupt_file(tmp_path, monkeypatch):
    cfg_dir = tmp_path / "cfg"
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(cfg_dir / "config.toml"))
    clear_profiles_cache()

    hpath = history_file_path("default")
    hpath.parent.mkdir(parents=True, exist_ok=True)
    corrupt = "not valid toml [[["
    hpath.write_text(corrupt, encoding="utf-8")

    with pytest.raises(OSError, match="Failed to read run history"):
        clear_run_history("default")
    assert hpath.read_text(encoding="utf-8") == corrupt


# ── 5. core/folder_runner.py ────────────────────────────────────────


def test_run_folder_upload_passes_errors_replace(tmp_path, monkeypatch):
    captured: dict = {}

    class _FakeStream:
        def readline(self):
            return ""

    class _FakeProc:
        pid = 99999
        stdout = _FakeStream()
        stderr = _FakeStream()
        returncode = 0

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def poll(self):
            return 0

        def wait(self, timeout=None):
            return 0

    def _fake_popen(*args, **kwargs):
        captured.update(kwargs)
        return _FakeProc()

    monkeypatch.setattr("core.folder_runner.subprocess.Popen", _fake_popen)
    monkeypatch.setattr("core.folder_runner._resolve_binary_path", lambda: "immich-go")

    from core.folder_runner import RunnerState

    state = RunnerState()
    state.reset()
    run_folder_upload(
        folder=str(tmp_path),
        config=MonitorConfig(folders=[str(tmp_path)]),
        server_url="http://localhost:2283",
        api_key="test-key-12345",
        since_utc=datetime(2025, 1, 1, tzinfo=UTC),
        log_dir=str(tmp_path / "logs"),
        state=state,
    )
    assert captured.get("errors") == "replace"


def test_build_upload_plan_applies_default_folder_filter(tmp_path):
    cfg = MonitorConfig(folders=[str(tmp_path)])
    plan = _build_upload_plan(
        str(tmp_path),
        cfg,
        "http://localhost:2283",
        "key",
        datetime.now(UTC),
    )
    assert "--ban-file=/@eaDir/" in plan.argv
    assert "--ban-file=/@__thumb/" in plan.argv


# ── 6. core/network_awareness.py ────────────────────────────────────


def test_get_ssid_linux_skips_unquoted_off_any(monkeypatch):
    def _fake_run(cmd, **kwargs):
        res = MagicMock()
        if cmd[0] == "nmcli":
            res.stdout = ""
        else:
            res.stdout = (
                "wlan0     IEEE 802.11  ESSID:off/any\n"
                'wlan1     IEEE 802.11  ESSID:"MyHomeWifi"\n'
            )
        return res

    monkeypatch.setattr("core.network_awareness.subprocess.run", _fake_run)
    assert _get_ssid_linux() == "MyHomeWifi"


def test_is_server_reachable_handles_uppercase_scheme(monkeypatch):
    seen: list[tuple[str, int]] = []

    class _DummySock:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def _fake_create(addr, timeout=3):
        seen.append(addr)
        return _DummySock()

    monkeypatch.setattr("socket.create_connection", _fake_create)
    assert NetworkMonitor._is_server_reachable("HTTPS://immich.local:8443") is True
    assert seen == [("immich.local", 8443)]


# ── 7. core/validation.py ───────────────────────────────────────────


@pytest.mark.parametrize(
    ("raw", "expected_ok"),
    [
        ("2024-05,2024", True),
        ("2024-05-15,2024-05", True),
        ("2024-02-29,2024-02", True),
        ("2024-05,2023", False),
        ("2024-05-15,2024-04", False),
    ],
)
def test_validate_date_range_mixed_precision(raw, expected_ok):
    ok, _err = validate_date_range(raw)
    assert ok is expected_ok


# ── 8. Low core correctness fixes ───────────────────────────────────


def test_parse_version_output_does_not_chop_trailing_hyphen():
    result = parse_version_output("immich-go version 0.32.0-")
    assert result != "0.32.0"
    assert parse_version_output("immich-go version 0.32.0abc") == ""
    assert parse_version_output("immich-go version 0.33.0-rc-1") == "0.33.0-rc-1"


def test_download_and_install_matches_uppercase_archive_name_with_query(
    tmp_path, monkeypatch
):
    bm = BinaryManager(base_dir=str(tmp_path))
    monkeypatch.setattr(
        bm,
        "get_release_asset_url",
        lambda _v: (
            "https://github.com/simulot/immich-go/releases/download/v0.32.0/IMMICH-GO.ZIP?sig=1"
        ),
    )

    class _FakeResp:
        headers = {}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def raise_for_status(self):
            return None

        def iter_content(self, chunk_size=0):
            yield b"fake-zip"

    monkeypatch.setattr(
        "core.binary_manager.github_safe_get", lambda *a, **k: _FakeResp()
    )
    monkeypatch.setattr(bm, "fetch_checksums", lambda _v: {"IMMICH-GO.ZIP": "deadbeef"})
    monkeypatch.setattr(bm, "verify_archive_checksum", lambda _p, _h: True)

    ok, msg = bm.download_and_install("0.32.0")
    assert ok is False
    # Reached the zip extraction branch rather than "Unsupported archive format"
    assert "Unsupported archive format" not in msg


def test_load_config_handles_malformed_types(tmp_path):
    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text(
        'schema_version = "bad"\n'
        'general = "not-a-table"\n'
        'secrets = ["not-a-table"]\n\n'
        "[server]\n"
        'url = "https://immich.example"\n'
        'client_timeout_minutes = "not-an-int"\n',
        encoding="utf-8",
    )
    cfg = load_config(path=cfg_path, profile_name="default")
    assert cfg.server_url == "https://immich.example"
    assert cfg.client_timeout_minutes == 60
    assert cfg.schema_version == 3


def test_copy_secrets_returns_false_on_source_read_error(monkeypatch):
    def _boom(_p, _k):
        raise RuntimeError("keyring unavailable")

    monkeypatch.setattr(SecretStore, "_get_secret_strict", staticmethod(_boom))
    monkeypatch.setattr("core.config_manager._keyring_disabled", lambda: False)
    assert SecretStore.copy_secrets("src", "dst") is False


def test_activity_monitor_callbacks_run_outside_lock():
    started = []
    ended = []
    monitor_ref: list[ActivityMonitor] = []

    def _on_start(reason: str):
        # Must not deadlock when acquiring the monitor's own lock inside callback
        assert monitor_ref[0]._lock.acquire(blocking=False)
        monitor_ref[0]._lock.release()
        started.append(reason)

    def _on_end():
        assert monitor_ref[0]._lock.acquire(blocking=False)
        monitor_ref[0]._lock.release()
        ended.append(True)

    cfg = ActivityConfig(
        enabled=True,
        activity_grace_seconds=0,
        resume_grace_seconds=0,
    )
    mon = ActivityMonitor(cfg, on_activity_start=_on_start, on_activity_end=_on_end)
    monitor_ref.append(mon)
    mon._running = True
    mon._check_processes = lambda: "obs64.exe"
    mon._schedule_next_check = lambda: None

    mon._check_activity()
    assert started == ["obs64.exe"]

    mon._check_processes = lambda: None
    mon._check_activity()
    assert ended == [True]


def test_run_controller_cancel_populates_start_time(monkeypatch):
    captured: dict = {}

    session = MagicMock()
    session.process_id.return_value = 4242

    def _fake_snapshot(pid, start_time):
        captured["pid"] = pid
        captured["start_time"] = start_time
        return []

    monkeypatch.setattr("core.run_engine.process_start_time", lambda p: 12345.5)
    monkeypatch.setattr("core.run_engine._snapshot_process_tree", _fake_snapshot)

    record = RunRecord(
        run_id="r1",
        profile_name="default",
        tab_key="upload-folder",
        dry_run=True,
        status=RunStatus.RUNNING,
        display_command="immich-go",
        started_at="2025-01-01T00:00:00+00:00",
    )
    ctrl = RunController(
        session=session,
        record=record,
        secret_values=[],
        monotonic_start=0.0,
    )
    ctrl._child_pid = None
    ctrl._child_start_time = None
    ctrl.poll = lambda: record  # type: ignore[method-assign]

    ctrl.cancel()
    assert captured == {"pid": 4242, "start_time": 12345.5}


def test_advanced_flags_int_and_duration_validation_and_safe_args():
    int_def = FlagDef(
        key="concurrent-tasks",
        flag="concurrent-tasks",
        label="Concurrent tasks",
        kind="int",
        min_val=1,
        max_val=20,
    )
    dur_def = FlagDef(
        key="client-timeout",
        flag="client-timeout",
        label="Client timeout",
        kind="duration_minutes",
        min_val=1,
        max_val=120,
    )
    assert advanced_flag_args(int_def, "") == []
    assert advanced_flag_args(int_def, "abc") == []
    assert advanced_flag_args(int_def, True) == []
    assert advanced_flag_args(int_def, "8") == ["--concurrent-tasks=8"]
    assert advanced_flag_args(dur_def, "bad") == []
    assert advanced_flag_args(dur_def, False) == []
    assert advanced_flag_args(dur_def, "30") == ["--client-timeout=30m"]

    res_low = validate_advanced_state(
        "upload-folder",
        {"concurrent-tasks": {"enabled": True, "value": 0}},
    )
    assert res_low.errors and "at least" in res_low.errors[0]

    res_high = validate_advanced_state(
        "upload-folder",
        {"concurrent-tasks": {"enabled": True, "value": 999}},
    )
    assert res_high.errors and "at most" in res_high.errors[0]

    res_bad = validate_advanced_state(
        "upload-folder",
        {"concurrent-tasks": {"enabled": True, "value": "nope"}},
    )
    assert res_bad.errors and "integer" in res_bad.errors[0]


# ── PR #215 CodeRabbit review regression tests ──────────────────────


def test_delete_profile_holds_lock_through_cleanup(tmp_path, monkeypatch):
    from core import profile_manager

    cfg_dir = tmp_path / "cfg"
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(cfg_dir / "config.toml"))
    clear_profiles_cache()

    create_profile("work")
    pdir = profile_dir("work")
    (pdir / "config.toml").write_text("x = 1\n", encoding="utf-8")

    observed_depths: list[int] = []
    orig_rmtree = profile_manager.shutil.rmtree

    def _spy_rmtree(path, *args, **kwargs):
        observed_depths.append(
            getattr(profile_manager._profiles_file_lock_depth, "depth", 0)
        )
        return orig_rmtree(path, *args, **kwargs)

    def _spy_clear(_profile, _key):
        observed_depths.append(
            getattr(profile_manager._profiles_file_lock_depth, "depth", 0)
        )

    monkeypatch.setattr(profile_manager.shutil, "rmtree", _spy_rmtree)
    monkeypatch.setattr(SecretStore, "clear_secret", staticmethod(_spy_clear))

    delete_profile("work")
    assert not pdir.exists()
    assert len(observed_depths) == 3  # rmtree + api_key + admin_api_key
    assert all(d >= 1 for d in observed_depths)


def test_confirm_dialog_preflight_passes_advanced_state(gui, monkeypatch):
    calls: list[dict] = []

    def _fake_preflight(
        tab_key, config_state, tab_state=None, timeout=3.0, advanced_state=None
    ):
        calls.append(
            {
                "tab_key": tab_key,
                "config_state": config_state,
                "tab_state": tab_state,
                "advanced_state": advanced_state,
            }
        )
        return ConnectionTestResult(ok=False, message="stop here")

    monkeypatch.setattr(
        gui,
        "check_binary_ready",
        lambda: (True, ""),
    )
    monkeypatch.setattr(
        "gui.mixins.confirm_dialog.check_preflight_server_connection",
        _fake_preflight,
    )
    warnings: list[tuple] = []

    def _fake_warning(*a, **k):
        warnings.append(a)
        return __import__(
            "PySide6.QtWidgets", fromlist=["QMessageBox"]
        ).QMessageBox.StandardButton.No

    monkeypatch.setattr(
        "gui.mixins.confirm_dialog.QMessageBox.warning",
        _fake_warning,
    )
    monkeypatch.setattr(
        "gui.mixins.confirm_dialog.QMessageBox.critical",
        _fake_warning,
    )

    gui.toggle_advanced(True)
    gui.stacked_widget.setCurrentIndex(1)  # upload page
    gui.upload_tabs.setCurrentIndex(4)  # upload-immich
    gui.inputs["config"]["server"].setText("https://dest.example")
    gui.inputs["config"]["api_key"].setText("dest-key")
    gui.inputs["config"]["skip-ssl"].setChecked(True)
    gui.inputs["upload-immich"]["from-server"].setText("https://src.example")
    gui.inputs["upload-immich"]["from-api-key"].setText("src-key")
    for key, row in gui.adv_rows.get("upload-immich", {}).items():
        if key == "from-skip-ssl":
            row.set_state({"enabled": True, "value": False})
        else:
            row.set_state({"enabled": False, "value": None})

    gui.show_confirm_dialog(is_dry_run=True)
    assert len(calls) == 1, f"Expected preflight call; warnings={warnings!r}"
    assert calls[0]["tab_key"] == "upload-immich"
    assert calls[0]["advanced_state"]["from-skip-ssl"] == {
        "enabled": True,
        "value": False,
    }


def test_recover_interrupted_rename_rolls_back_and_completes_forward(
    tmp_path, monkeypatch
):
    import json

    from core.profile_manager import (
        _rename_marker_path,
        ensure_default_profile,
        profiles_root,
    )

    cfg_dir = tmp_path / "cfg"
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(cfg_dir / "config.toml"))
    clear_profiles_cache()

    # Rollback case: index still has "work", directory stranded at .rename-123-abc
    create_profile("work")
    stranded = profiles_root() / ".rename-123-abc"
    profile_dir("work").rename(stranded)
    (stranded / "marker.txt").write_text("alive", encoding="utf-8")
    _rename_marker_path().write_text(
        json.dumps(
            {"old_name": "work", "new_name": "Work", "tmp_name": ".rename-123-abc"}
        ),
        encoding="utf-8",
    )

    ensure_default_profile()
    assert not stranded.exists()
    assert not _rename_marker_path().exists()
    assert (profile_dir("work") / "marker.txt").read_text(encoding="utf-8") == "alive"

    # Forward case: index already has "Work", directory stranded at .rename-456-def
    from core.profile_manager import global_profiles_path

    idx_text = global_profiles_path().read_text(encoding="utf-8")
    global_profiles_path().write_text(
        idx_text.replace('name = "work"', 'name = "Work"'),
        encoding="utf-8",
    )
    clear_profiles_cache()
    stranded2 = profiles_root() / ".rename-456-def"
    profile_dir("work").rename(stranded2)
    _rename_marker_path().write_text(
        json.dumps(
            {"old_name": "work", "new_name": "Work", "tmp_name": ".rename-456-def"}
        ),
        encoding="utf-8",
    )

    ensure_default_profile()
    assert not stranded2.exists()
    assert not _rename_marker_path().exists()
    assert (profile_dir("Work") / "marker.txt").read_text(encoding="utf-8") == "alive"


def test_load_config_does_not_overwrite_string_schema_version(tmp_path):
    from core.config_manager import get_config_load_warning

    cfg_path = tmp_path / "config.toml"
    original = (
        'schema_version = "3"\n\n'
        "[server]\n"
        'url = "https://immich.example"\n\n'
        "[custom]\n"
        'preserve_me = "yes"\n'
    )
    cfg_path.write_text(original, encoding="utf-8")

    cfg = load_config(path=cfg_path, profile_name="default")
    assert cfg.server_url == "https://immich.example"
    assert get_config_load_warning() is not None
    # File on disk must remain untouched (no in-place migration/overwrite)
    assert cfg_path.read_text(encoding="utf-8") == original


def test_build_plan_reports_errors_for_invalid_advanced_int_and_duration():
    for bad_val in ("", "abc", 0, 999, True):
        plan = build_plan_from_state(
            tab_key="upload-folder",
            config_state={"server": "http://localhost:2283", "api_key": "k"},
            tab_state={"path": "/photos"},
            advanced_state={"concurrent-tasks": {"enabled": True, "value": bad_val}},
            binary_path="./immich-go",
        )
        assert plan.errors, f"Expected plan.errors for concurrent-tasks={bad_val!r}"
        assert not any(a.startswith("--concurrent-tasks") for a in plan.argv)


@pytest.mark.skipif(
    sys.platform.startswith("win"),
    reason="POSIX-only reserved-name profile test (core.profile_manager uses fcntl when sys.platform != win)",
)
def test_existing_reserved_profile_accessible_on_non_windows(tmp_path, monkeypatch):
    from core.profile_manager import (
        active_profile_name,
        global_profiles_path,
        list_profiles,
        profiles_root,
    )

    monkeypatch.setattr("core.profile_manager.sys.platform", "linux")
    cfg_dir = tmp_path / "cfg"
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(cfg_dir / "config.toml"))
    clear_profiles_cache()

    idx_path = global_profiles_path()
    idx_path.parent.mkdir(parents=True, exist_ok=True)
    idx_path.write_text(
        "schema_version = 1\n"
        'active_profile = "CON"\n\n'
        '[[profiles]]\nname = "default"\n\n'
        '[[profiles]]\nname = "CON"\n',
        encoding="utf-8",
    )
    con_dir = profiles_root() / "CON"
    con_dir.mkdir(parents=True, exist_ok=True)
    (con_dir / "config.toml").write_text('[secrets]\nprovider = "config"\n')
    clear_profiles_cache()

    # Pre-existing reserved profile stays accessible and active on Linux/macOS
    assert active_profile_name() == "CON"
    assert "CON" in [p.name for p in list_profiles()]

    # Creating or renaming TO a reserved name is still rejected
    with pytest.raises(ValueError, match="Windows"):
        create_profile("PRN")
    with pytest.raises(ValueError, match="Windows"):
        rename_profile("CON", "AUX")

    # Renaming FROM a pre-existing reserved name succeeds
    rename_profile("CON", "portable")
    assert "portable" in [p.name for p in list_profiles()]
    assert "CON" not in [p.name for p in list_profiles()]
    assert active_profile_name() == "portable"


def test_date_range_expands_mixed_precision_for_cli():
    # Advanced date-range
    adv_plan = build_plan_from_state(
        tab_key="upload-folder",
        config_state={"server": "http://localhost:2283", "api_key": "k"},
        tab_state={"path": "/photos"},
        advanced_state={"date-range": {"enabled": True, "value": "2024-05,2024"}},
        binary_path="./immich-go",
    )
    assert "--date-range=2024-05-01,2024-12-31" in adv_plan.argv

    # Single-segment stays compact
    single_plan = build_plan_from_state(
        tab_key="upload-folder",
        config_state={"server": "http://localhost:2283", "api_key": "k"},
        tab_state={"path": "/photos"},
        advanced_state={"date-range": {"enabled": True, "value": "2024"}},
        binary_path="./immich-go",
    )
    assert "--date-range=2024" in single_plan.argv

    # Simple from-date-range on upload-immich
    simple_plan = build_plan_from_state(
        tab_key="upload-immich",
        config_state={"server": "http://dest:2283", "api_key": "k"},
        tab_state={
            "from-server": "http://src:2283",
            "from-api-key": "sk",
            "from-date-range": "2024-05-15,2024-05",
        },
        binary_path="./immich-go",
    )
    assert "--from-date-range=2024-05-15,2024-05-31" in simple_plan.argv


# ── Follow-up CodeRabbit regression tests ───────────────────────────


def test_mixed_config_provider_missing_key_requires_keyring(tmp_path, monkeypatch):
    cfg_dir = tmp_path / "cfg"
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(cfg_dir / "config.toml"))
    monkeypatch.delenv("IMMICH_GO_GUI_API_KEY", raising=False)
    monkeypatch.delenv("IMMICH_GO_GUI_ADMIN_API_KEY", raising=False)
    clear_profiles_cache()

    create_profile("mixed")
    profile_config_path("mixed").write_text(
        '[secrets]\nprovider = "config"\n', encoding="utf-8"
    )
    # Missing api_key and admin_api_key in secrets.toml -> keyring fallback still possible
    monkeypatch.setenv("IMMICH_GO_GUI_NO_KEYRING", "1")
    with pytest.raises(RuntimeError, match="keyring is disabled"):
        create_profile("mixed_copy", copy_from="mixed")
    assert not profile_dir("mixed_copy").exists()

    with pytest.raises(RuntimeError, match="keyring is disabled"):
        rename_profile("mixed", "mixed_renamed")
    assert profile_dir("mixed").exists()

    # When keyring is enabled, copy_secrets IS called for the mixed profile
    monkeypatch.delenv("IMMICH_GO_GUI_NO_KEYRING", raising=False)
    copied: list[tuple[str, str]] = []

    def _spy_copy(src: str, dst: str) -> bool:
        copied.append((src, dst))
        return True

    monkeypatch.setattr(SecretStore, "copy_secrets", staticmethod(_spy_copy))
    create_profile("mixed_copy", copy_from="mixed")
    assert copied == [("mixed", "mixed_copy")]


def test_create_profile_copy_from_uses_copied_snapshot_not_live_source(
    tmp_path, monkeypatch
):
    from core import profile_manager

    cfg_dir = tmp_path / "cfg"
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(cfg_dir / "config.toml"))
    monkeypatch.setenv("IMMICH_GO_GUI_NO_KEYRING", "1")
    monkeypatch.delenv("IMMICH_GO_GUI_API_KEY", raising=False)
    monkeypatch.delenv("IMMICH_GO_GUI_ADMIN_API_KEY", raising=False)
    clear_profiles_cache()

    create_profile("src")
    src_cfg = profile_config_path("src")
    src_sec = profile_secrets_path("src")
    src_cfg.write_text('[secrets]\nprovider = "keyring"\n', encoding="utf-8")

    # Mutate live source to fully file-backed right after files are copied,
    # before the non-keyring check runs.
    orig_copy2 = profile_manager.shutil.copy2

    def _mutating_copy2(src, dst, *args, **kwargs):
        res = orig_copy2(src, dst, *args, **kwargs)
        src_cfg.write_text('[secrets]\nprovider = "config"\n', encoding="utf-8")
        src_sec.write_text(
            'api_key = "late-a"\nadmin_api_key = "late-b"\n', encoding="utf-8"
        )
        return res

    monkeypatch.setattr(profile_manager.shutil, "copy2", _mutating_copy2)

    # Decision must inspect the copied destination snapshot (still keyring-only)
    # and fail closed instead of trusting the mutated live source.
    with pytest.raises(RuntimeError, match="keyring is disabled"):
        create_profile("dst", copy_from="src")
    assert not profile_dir("dst").exists()


def test_rename_profile_marker_unlink_failure_still_succeeds(tmp_path, monkeypatch):
    from core.profile_manager import _rename_marker_path, list_profiles

    cfg_dir = tmp_path / "cfg"
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(cfg_dir / "config.toml"))
    monkeypatch.delenv("IMMICH_GO_GUI_NO_KEYRING", raising=False)
    clear_profiles_cache()

    create_profile("work")
    old_dir = profile_dir("work")
    old_dir.mkdir(parents=True, exist_ok=True)
    marker = _rename_marker_path()

    orig_exists = Path.exists

    def _fake_exists(self: Path) -> bool:
        if self.name == "Work" and self.parent == old_dir.parent:
            return True
        return orig_exists(self)

    orig_unlink = Path.unlink

    def _fail_marker_unlink(self: Path, missing_ok: bool = False) -> None:
        if self == marker:
            raise OSError("permission denied")
        return orig_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "exists", _fake_exists)
    monkeypatch.setattr(
        "core.profile_manager._same_path",
        lambda a, b: {a.name, b.name} == {"work", "Work"},
    )
    monkeypatch.setattr(Path, "unlink", _fail_marker_unlink)
    monkeypatch.setattr(SecretStore, "copy_secrets", staticmethod(lambda _s, _d: True))
    monkeypatch.setattr(SecretStore, "slots_alias", staticmethod(lambda _a, _b: True))

    rename_profile("work", "Work")
    names = [p.name for p in list_profiles()]
    assert "Work" in names
    assert "work" not in names


def test_normalize_date_range_for_cli_pads_years_below_1000():
    from core.validation import normalize_date_range_for_cli

    assert (
        normalize_date_range_for_cli("0999-01-01,0999-12-31") == "0999-01-01,0999-12-31"
    )
    assert normalize_date_range_for_cli("0050,0999") == "0050-01-01,0999-12-31"


def test_create_profile_refuses_unindexed_leftover_dir(tmp_path, monkeypatch):
    from core.profile_manager import list_profiles, profiles_root

    cfg_dir = tmp_path / "cfg"
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(cfg_dir / "config.toml"))
    clear_profiles_cache()

    leftover = profiles_root() / "orphan"
    leftover.mkdir(parents=True, exist_ok=True)
    secret_file = leftover / "secrets.toml"
    secret_file.write_text('api_key = "stale"\n', encoding="utf-8")

    with pytest.raises(FileExistsError, match="already exists"):
        create_profile("orphan")
    assert "orphan" not in [p.name for p in list_profiles()]
    assert secret_file.read_text(encoding="utf-8") == 'api_key = "stale"\n'


def test_setup_logging_refuses_symlink_fail_closed(tmp_path, monkeypatch):
    import logging
    import os

    from core import logging_config

    if os.name != "posix":
        pytest.skip("POSIX symlink guard test")

    cfg_dir = tmp_path / "cfg"
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(cfg_dir / "config.toml"))
    log_dir = cfg_dir / "logs"
    log_dir.mkdir(parents=True, mode=0o700)
    target = tmp_path / "outside.log"
    (log_dir / "immich-go-gui.log").symlink_to(target)

    logger = logging.getLogger("immich_go_gui")
    orig_handlers = list(logger.handlers)
    for h in orig_handlers:
        logger.removeHandler(h)
    try:
        logging_config.setup_logging()
        logger.info("must-not-follow-symlink")
        assert not target.exists()
        assert logger.handlers == []
    finally:
        for h in list(logger.handlers):
            logger.removeHandler(h)
            h.close()
        for h in orig_handlers:
            logger.addHandler(h)


def test_iwconfig_essid_strips_trailing_whitespace_and_quote(monkeypatch):
    import subprocess
    from types import SimpleNamespace

    from core.network_awareness import _get_ssid_linux

    def _fake_run(cmd, **_kwargs):
        if cmd[0] == "nmcli":
            raise FileNotFoundError
        return SimpleNamespace(
            stdout='wlan0     IEEE 802.11  ESSID:"My Home WiFi"  \n',
            returncode=0,
        )

    monkeypatch.setattr(subprocess, "run", _fake_run)
    assert _get_ssid_linux() == "My Home WiFi"


def test_collect_safety_warnings_handles_none_admin_api_key():
    from core.command_builder import collect_safety_warnings

    warnings = collect_safety_warnings(
        "upload-folder",
        {"admin_api_key": None},
        advanced_state={},
    )
    assert isinstance(warnings, list)


def test_elf_section_headers_caps_table_allocation():
    import io
    import struct

    from core.appimage_detect import _elf_section_headers

    # ELF64 header with SHN_UNDEF (e_shnum=0) and section header 0 sh_size=300000
    ehdr = (
        b"\x7fELF"
        + bytes([2, 1, 1, 0])
        + b"\x00" * 8
        + struct.pack("<HHIQQQIHHHHHH", 2, 62, 1, 0, 0, 64, 0, 64, 0, 0, 64, 0, 0)
    )
    shdr0 = struct.pack("<IIQQQQIIQQ", 0, 0, 0, 0, 0, 300000, 0, 0, 0, 0)

    class _LargeSeekBytesIO(io.BytesIO):
        def __init__(self, data: bytes, fake_size: int) -> None:
            super().__init__(data)
            self._fake_size = fake_size
            self.read_sizes: list[int] = []

        def seek(self, offset: int, whence: int = 0) -> int:
            if whence == 2:
                return super().seek(self._fake_size + offset, 0)
            return super().seek(offset, whence)

        def read(self, size: int | None = -1) -> bytes:
            if size is not None and size >= 0:
                self.read_sizes.append(size)
            return super().read(size)

    buf = _LargeSeekBytesIO(ehdr + shdr0, 64 + 300000 * 64 + 1024)
    headers, idx = _elf_section_headers(buf)
    assert headers == [] and idx == -1
    assert buf.read_sizes
    assert max(buf.read_sizes) <= 16 * 1024 * 1024
    # Confirm we actually read section header 0 (64 bytes) and stopped at the cap
    assert 64 in buf.read_sizes


def test_rename_profile_checks_live_run_inside_lock(tmp_path, monkeypatch):
    from core import profile_manager as pm

    cfg_dir = tmp_path / "cfg"
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(cfg_dir / "config.toml"))
    clear_profiles_cache()
    create_profile("alpha")

    lock_depths: list[int] = []

    def _fake_live_run(_name: str) -> bool:
        lock_depths.append(getattr(pm._profiles_file_lock_depth, "depth", 0))
        return True

    monkeypatch.setattr("core.run_history.profile_has_live_run", _fake_live_run)
    with pytest.raises(RuntimeError, match="still active"):
        rename_profile("alpha", "beta")
    assert lock_depths == [1]


def test_create_profile_rollback_preserves_preexisting_dst_secrets(
    tmp_path, monkeypatch
):
    from core import profile_manager as pm
    from core.config_manager import SecretStore

    cfg_dir = tmp_path / "cfg"
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(cfg_dir / "config.toml"))
    monkeypatch.delenv("IMMICH_GO_GUI_NO_KEYRING", raising=False)
    clear_profiles_cache()
    create_profile("src")

    store: dict[tuple[str, str], str] = {
        ("src", "api_key"): "src-api",
        ("src", "admin_api_key"): "src-admin",
        ("dst", "api_key"): "existing-dst-api",
        ("dst", "admin_api_key"): "existing-dst-admin",
    }
    monkeypatch.setattr(
        SecretStore,
        "_get_secret_strict",
        staticmethod(lambda p, k: store.get((p, k), "")),
    )
    monkeypatch.setattr(
        SecretStore,
        "set_secret",
        staticmethod(lambda p, k, v: (store.__setitem__((p, k), v), True)[1]),
    )
    monkeypatch.setattr(
        SecretStore,
        "clear_secret",
        staticmethod(lambda p, k: (store.pop((p, k), None), True)[1]),
    )
    monkeypatch.setattr(
        SecretStore,
        "get_secret",
        staticmethod(lambda p, k: store.get((p, k), "")),
    )
    monkeypatch.setattr(
        pm,
        "_save_profiles_index",
        lambda _idx: (_ for _ in ()).throw(OSError("disk full")),
    )

    with pytest.raises(OSError, match="disk full"):
        create_profile("dst", copy_from="src")

    assert store[("dst", "api_key")] == "existing-dst-api"
    assert store[("dst", "admin_api_key")] == "existing-dst-admin"


def test_rename_profile_interrupt_during_cleanup_keeps_committed_secret(
    tmp_path, monkeypatch
):
    from core.config_manager import SecretStore
    from core.profile_manager import list_profiles

    cfg_dir = tmp_path / "cfg"
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(cfg_dir / "config.toml"))
    monkeypatch.delenv("IMMICH_GO_GUI_NO_KEYRING", raising=False)
    clear_profiles_cache()
    create_profile("alpha")

    store: dict[tuple[str, str], str] = {("alpha", "api_key"): "secret-alpha"}

    def _clear(p: str, k: str) -> bool:
        if p == "alpha" and k == "admin_api_key":
            raise KeyboardInterrupt("simulated interrupt during cleanup")
        store.pop((p, k), None)
        return True

    monkeypatch.setattr(
        SecretStore,
        "_get_secret_strict",
        staticmethod(lambda p, k: store.get((p, k), "")),
    )
    monkeypatch.setattr(
        SecretStore,
        "get_secret",
        staticmethod(lambda p, k: store.get((p, k), "")),
    )
    monkeypatch.setattr(
        SecretStore,
        "set_secret",
        staticmethod(lambda p, k, v: (store.__setitem__((p, k), v), True)[1]),
    )
    monkeypatch.setattr(SecretStore, "clear_secret", staticmethod(_clear))

    with pytest.raises(KeyboardInterrupt):
        rename_profile("alpha", "beta")

    names = [p.name for p in list_profiles()]
    assert "beta" in names
    assert store.get(("beta", "api_key")) == "secret-alpha"


def test_rename_profile_reconciles_committed_index_on_interrupt(tmp_path, monkeypatch):
    from core import profile_manager as pm
    from core.config_manager import SecretStore
    from core.profile_manager import list_profiles

    cfg_dir = tmp_path / "cfg"
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(cfg_dir / "config.toml"))
    monkeypatch.delenv("IMMICH_GO_GUI_NO_KEYRING", raising=False)
    clear_profiles_cache()
    create_profile("alpha")

    store: dict[tuple[str, str], str] = {("alpha", "api_key"): "secret-alpha"}
    monkeypatch.setattr(
        SecretStore,
        "_get_secret_strict",
        staticmethod(lambda p, k: store.get((p, k), "")),
    )
    monkeypatch.setattr(
        SecretStore,
        "get_secret",
        staticmethod(lambda p, k: store.get((p, k), "")),
    )
    monkeypatch.setattr(
        SecretStore,
        "set_secret",
        staticmethod(lambda p, k, v: (store.__setitem__((p, k), v), True)[1]),
    )
    monkeypatch.setattr(
        SecretStore,
        "clear_secret",
        staticmethod(lambda p, k: (store.pop((p, k), None), True)[1]),
    )

    real_save = pm._save_profiles_index
    calls = {"n": 0}

    def _interrupt_after_commit(idx: dict) -> None:
        real_save(idx)
        calls["n"] += 1
        if calls["n"] == 1:
            raise KeyboardInterrupt("interrupted right after atomic replace")

    monkeypatch.setattr(pm, "_save_profiles_index", _interrupt_after_commit)

    with pytest.raises(KeyboardInterrupt):
        rename_profile("alpha", "beta")

    names = [p.name for p in list_profiles()]
    assert "alpha" in names
    assert "beta" not in names
    assert profile_dir("alpha").exists()
    assert not profile_dir("beta").exists()
    assert store.get(("alpha", "api_key")) == "secret-alpha"


def test_rename_profile_restores_rebased_history_on_interrupt(tmp_path, monkeypatch):
    from core import run_history as rh
    from core.models import RunRecord, RunStatus

    cfg_dir = tmp_path / "cfg"
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(cfg_dir / "config.toml"))
    monkeypatch.setenv("IMMICH_GO_GUI_NO_KEYRING", "1")
    clear_profiles_cache()
    create_profile("alpha")
    profile_config_path("alpha").write_text(
        '[secrets]\nprovider = "config"\n', encoding="utf-8"
    )
    profile_secrets_path("alpha").write_text(
        'api_key = "k"\nadmin_api_key = "ak"\n', encoding="utf-8"
    )

    runs_dir = rh.profile_runs_dir("alpha")
    runs_dir.mkdir(parents=True, exist_ok=True)
    log_file = runs_dir / "r1.log"
    log_file.write_text("hello transcript", encoding="utf-8")
    rec = RunRecord(
        run_id="r1",
        profile_name="alpha",
        tab_key="upload-folder",
        dry_run=True,
        display_command="immich-go upload from-folder --dry-run /p",
        status=RunStatus.SUCCEEDED,
        exit_code=0,
        started_at="2026-01-01T00:00:00+00:00",
        finished_at="2026-01-01T00:00:01+00:00",
        log_path=str(log_file),
    )
    rh.upsert_run_record(rec)

    real_rebase = rh.rebase_run_history_profile
    calls = {"n": 0}

    def _interrupt_after_rebase(old_n: str, new_n: str) -> None:
        real_rebase(old_n, new_n)
        calls["n"] += 1
        if calls["n"] == 1:
            raise KeyboardInterrupt("interrupted after history rebase")

    monkeypatch.setattr(rh, "rebase_run_history_profile", _interrupt_after_rebase)

    with pytest.raises(KeyboardInterrupt):
        rename_profile("alpha", "beta")

    restored = rh.load_run_history("alpha")
    assert len(restored) == 1
    assert restored[0].profile_name == "alpha"
    assert restored[0].log_path == str(log_file)
    assert rh.read_run_log(restored[0]) == "hello transcript"


def test_file_backed_profile_copy_and_rename_without_admin_key_no_keyring(
    tmp_path, monkeypatch
):
    cfg_dir = tmp_path / "cfg"
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(cfg_dir / "config.toml"))
    monkeypatch.setenv("IMMICH_GO_GUI_NO_KEYRING", "1")
    monkeypatch.delenv("IMMICH_GO_GUI_API_KEY", raising=False)
    monkeypatch.delenv("IMMICH_GO_GUI_ADMIN_API_KEY", raising=False)
    clear_profiles_cache()

    create_profile("p1")
    profile_config_path("p1").write_text(
        '[secrets]\nprovider = "config"\n', encoding="utf-8"
    )
    profile_secrets_path("p1").write_text('api_key = "only-api"\n', encoding="utf-8")

    monkeypatch.setattr(
        SecretStore,
        "copy_secrets",
        staticmethod(lambda _s, _d: (_ for _ in ()).throw(AssertionError("called"))),
    )

    create_profile("p1_dup", copy_from="p1")
    assert profile_secrets_path("p1_dup").read_text(encoding="utf-8") == (
        'api_key = "only-api"\n'
    )
    rename_profile("p1_dup", "p1_renamed")
    assert profile_dir("p1_renamed").exists()
    assert not profile_dir("p1_dup").exists()


def test_archive_immich_preflight_respects_from_skip_ssl_override(monkeypatch):
    from core.network import ConnectionTestResult, check_preflight_server_connection

    calls: list[tuple[str, bool]] = []

    def _fake_test(url, api_key, *, skip_ssl=False, timeout=3.0, allow_local=True):
        calls.append((url, skip_ssl))
        return ConnectionTestResult(ok=True, message="ok")

    monkeypatch.setattr("core.network.test_immich_connection", _fake_test)

    cfg = {"server": "https://src.example", "api_key": "sk", "skip-ssl": True}
    check_preflight_server_connection(
        "archive-immich",
        cfg,
        {"write-to": "/out"},
        advanced_state={"from-skip-ssl": {"enabled": True, "value": False}},
    )
    assert calls == [("https://src.example", False)]

    calls.clear()
    check_preflight_server_connection(
        "archive-immich",
        {**cfg, "skip-ssl": False},
        {"write-to": "/out"},
        advanced_state={"from-skip-ssl": {"enabled": True, "value": True}},
    )
    assert calls == [("https://src.example", True)]


def test_immich_to_immich_advanced_from_skip_ssl_false_no_conflict_or_warning():
    from core.command_builder import build_plan_from_state

    cfg = {"server": "https://dest.example", "api_key": "dk", "skip-ssl": True}
    for tab_key, tab_state in [
        ("archive-immich", {"write-to": "/out"}),
        (
            "upload-immich",
            {"from-server": "https://src.example", "from-api-key": "sk"},
        ),
    ]:
        plan = build_plan_from_state(
            tab_key=tab_key,
            config_state=cfg,
            tab_state=tab_state,
            advanced_state={"from-skip-ssl": {"enabled": True, "value": False}},
        )
        assert "--from-skip-verify-ssl" not in plan.argv
        assert "--from-skip-verify-ssl=false" in plan.argv
        assert not any("Source SSL verification" in w for w in plan.warnings)

        plan_true = build_plan_from_state(
            tab_key=tab_key,
            config_state=cfg,
            tab_state=tab_state,
            advanced_state={"from-skip-ssl": {"enabled": True, "value": True}},
        )
        assert plan_true.argv.count("--from-skip-verify-ssl") == 1
        assert sum("Source SSL verification" in w for w in plan_true.warnings) == 1


def test_create_profile_reconciles_committed_index_on_interrupt(tmp_path, monkeypatch):
    from core import profile_manager as pm
    from core.profile_manager import list_profiles

    cfg_dir = tmp_path / "cfg"
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(cfg_dir / "config.toml"))
    monkeypatch.setenv("IMMICH_GO_GUI_NO_KEYRING", "1")
    clear_profiles_cache()

    create_profile("src")
    profile_config_path("src").write_text(
        '[secrets]\nprovider = "config"\n', encoding="utf-8"
    )
    profile_secrets_path("src").write_text('api_key = "src-key"\n', encoding="utf-8")

    real_save = pm._save_profiles_index
    calls = {"n": 0}

    def _interrupt_after_commit(idx: dict) -> None:
        real_save(idx)
        calls["n"] += 1
        if calls["n"] == 1:
            raise KeyboardInterrupt("interrupted after index commit")

    monkeypatch.setattr(pm, "_save_profiles_index", _interrupt_after_commit)

    with pytest.raises(KeyboardInterrupt):
        create_profile("dst", copy_from="src")

    names = [p.name for p in list_profiles()]
    assert "dst" not in names
    assert not profile_secrets_path("dst").exists()
    # Retrying must succeed instead of failing with duplicate profile name
    create_profile("dst", copy_from="src")
    assert "dst" in [p.name for p in list_profiles()]
    assert profile_secrets_path("dst").read_text(encoding="utf-8") == (
        'api_key = "src-key"\n'
    )


def test_create_profile_aborts_if_dst_secret_snapshot_fails(tmp_path, monkeypatch):
    from core.config_manager import SecretStore

    cfg_dir = tmp_path / "cfg"
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(cfg_dir / "config.toml"))
    monkeypatch.delenv("IMMICH_GO_GUI_NO_KEYRING", raising=False)
    clear_profiles_cache()
    create_profile("src")

    monkeypatch.setattr(
        SecretStore,
        "_get_secret_strict",
        staticmethod(
            lambda _p, _k: (_ for _ in ()).throw(RuntimeError("keyring read"))
        ),
    )
    copied = {"called": False}
    monkeypatch.setattr(
        SecretStore,
        "copy_secrets",
        staticmethod(lambda _s, _d: (copied.__setitem__("called", True), True)[1]),
    )

    with pytest.raises(RuntimeError, match="Failed to snapshot destination secrets"):
        create_profile("dst", copy_from="src")
    assert copied["called"] is False
    assert not profile_dir("dst").exists()


def test_rename_profile_reload_interrupt_does_not_report_new_name(
    tmp_path, monkeypatch
):
    from core import profile_manager as pm
    from core.profile_manager import ProfileRenamePartialError

    cfg_dir = tmp_path / "cfg"
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(cfg_dir / "config.toml"))
    monkeypatch.setenv("IMMICH_GO_GUI_NO_KEYRING", "1")
    clear_profiles_cache()
    create_profile("alpha")
    profile_config_path("alpha").write_text(
        '[secrets]\nprovider = "config"\n', encoding="utf-8"
    )
    profile_secrets_path("alpha").write_text('api_key = "k"\n', encoding="utf-8")

    save_failed = {"yes": False}

    def _fail_save(_idx: dict) -> None:
        save_failed["yes"] = True
        raise OSError("save failed before replace")

    monkeypatch.setattr(pm, "_save_profiles_index", _fail_save)
    real_load = pm._load_profiles_index

    def _interrupt_recovery_reload(*, force_reload: bool = False):
        if force_reload and save_failed["yes"]:
            raise KeyboardInterrupt("interrupted during recovery reload")
        return real_load(force_reload=force_reload)

    monkeypatch.setattr(pm, "_load_profiles_index", _interrupt_recovery_reload)

    with pytest.raises(OSError, match="save failed before replace") as exc_info:
        rename_profile("alpha", "beta")
    assert not isinstance(exc_info.value, ProfileRenamePartialError)
    assert profile_dir("alpha").exists()
    assert not profile_dir("beta").exists()


def test_linux_ssid_iwconfig_embedded_quote(monkeypatch):
    import subprocess

    from core.network_awareness import _get_ssid_linux

    def _fake_run(cmd, **_k):
        if cmd[0] == "nmcli":
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(
            cmd,
            0,
            stdout='wlan0     IEEE 802.11  ESSID:"Home\\"Guest"  Nickname:"x"\n',
            stderr="",
        )

    monkeypatch.setattr("core.network_awareness.subprocess.run", _fake_run)
    assert _get_ssid_linux() == 'Home\\"Guest'

    def _fake_run_unescaped(cmd, **_k):
        if cmd[0] == "nmcli":
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(
            cmd,
            0,
            stdout='wlan0     IEEE 802.11  ESSID:"Home"Guest"  Nickname:"x"\n',
            stderr="",
        )

    monkeypatch.setattr("core.network_awareness.subprocess.run", _fake_run_unescaped)
    assert _get_ssid_linux() == 'Home"Guest'
