import sys
from unittest.mock import MagicMock, patch

import pytest
from PySide6.QtWidgets import QMessageBox

from core.config_manager import (
    SecretStore,
    get_secret_with_fallback,
    load_config,
    save_config,
    save_secret_with_fallback,
    save_server_url,
)
from core.models import AppConfig
from gui.mixins.persistence import PersistenceMixin


def test_secret_store_save_load():
    with patch("core.config_manager.keyring") as mock_kr:
        mock_kr.get_password.return_value = "STORED"
        SecretStore.set_api_key("STORED")
        mock_kr.set_password.assert_called_once_with(
            "immich-go-gui", "default:api_key", "STORED"
        )
        assert SecretStore.get_api_key() == "STORED"


def test_secret_store_migration():
    with patch("core.config_manager.keyring") as mock_kr:
        mock_kr.get_password.return_value = "OLD_KEY"
        mock_settings = MagicMock()
        mock_settings.value.return_value = "OLD_KEY"
        SecretStore.migrate_from_qsettings(mock_settings)
        mock_kr.set_password.assert_called_once_with(
            "immich-go-gui", "default:api_key", "OLD_KEY"
        )
        mock_settings.remove.assert_called_once_with("api_key")


def test_has_unsaved_changes_detects_widget_edits(gui):
    gui._mark_configuration_clean()
    assert gui.has_unsaved_changes() is False
    gui.inputs["config"]["skip-ssl"].setChecked(True)
    assert gui.has_unsaved_changes() is True


def test_has_unsaved_changes_ignores_server_url(gui):
    gui._mark_configuration_clean()
    gui._mark_server_details_clean()
    gui.inputs["config"]["server"].setText("http://edited:2283")
    assert gui.has_unsaved_changes() is False
    assert gui.has_unsaved_server_details() is True


def test_has_unsaved_server_details_detects_api_key(gui):
    gui._mark_server_details_clean()
    gui.inputs["config"]["api_key"].setText("new-secret-key")
    assert gui.has_unsaved_server_details() is True


def test_save_server_details_marks_clean(gui, monkeypatch):
    gui._mark_server_details_clean()
    gui.inputs["config"]["server"].setText("http://edited:2283")
    assert gui.has_unsaved_server_details() is True
    gui.save_server_details(show_popup=False)
    assert gui.has_unsaved_server_details() is False


def test_unified_save_prompt_both_tracks_dirty(gui, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    captured = {}

    def fake_question(widget, title, body, buttons, default):
        captured["title"] = title
        captured["body"] = body
        return QMessageBox.StandardButton.Save

    monkeypatch.setattr("gui.mixins.persistence.QMessageBox.question", fake_question)
    gui._mark_configuration_clean()
    gui._mark_server_details_clean()
    gui.inputs["config"]["api_key"].setText("changed-key")
    gui.inputs["config"]["client_timeout_minutes"].setValue(120)

    reply = gui._prompt_save_pending_configuration("closing")
    assert reply == QMessageBox.StandardButton.Save
    assert captured["title"] == "Save configuration?"
    assert "Server connection and other settings" in captured["body"]


def test_save_server_details_preserves_other_server_fields(tmp_path, monkeypatch, gui):
    cfg_file = tmp_path / "config.toml"
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(cfg_file))
    cfg_file.write_text(
        """
schema_version = 3

[general]
theme = "system"

[server]
url = "http://original:2283"
skip_ssl = true
client_timeout_minutes = 90

[secrets]
provider = "keyring"
""".strip(),
        encoding="utf-8",
    )

    gui.load_configuration()
    gui._mark_server_details_clean()
    gui.inputs["config"]["client_timeout_minutes"].setValue(30)
    gui.inputs["config"]["skip-ssl"].setChecked(False)
    gui.inputs["config"]["api_key"].setText("new-api-key")

    gui.save_server_details(show_popup=False)

    loaded = load_config()
    assert loaded.server_url == gui.inputs["config"]["server"].text()
    assert loaded.skip_ssl is True
    assert loaded.client_timeout_minutes == 90


def test_save_server_url_merge_write(tmp_path, monkeypatch):
    cfg_file = tmp_path / "config.toml"
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(cfg_file))
    cfg_file.write_text(
        """
schema_version = 3

[server]
url = "http://old:2283"
skip_ssl = true
client_timeout_minutes = 75
""".strip(),
        encoding="utf-8",
    )

    save_server_url("http://new:2283", path=cfg_file)

    loaded = load_config()
    assert loaded.server_url == "http://new:2283"
    assert loaded.skip_ssl is True
    assert loaded.client_timeout_minutes == 75


def test_save_marks_configuration_clean(gui, monkeypatch):
    gui._mark_configuration_clean()
    gui._mark_server_details_clean()
    gui.inputs["config"]["skip-ssl"].setChecked(True)
    assert gui.has_unsaved_changes() is True
    gui.save_configuration(show_popup=False)
    assert gui.has_unsaved_changes() is False


def test_save_configuration_preserves_server_credentials_when_widgets_empty(
    tmp_path, monkeypatch, gui
):
    """Regression: app-settings save must not wipe URL/API key from empty widgets."""
    cfg_file = tmp_path / "config.toml"
    secrets_file = tmp_path / "secrets.toml"
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(cfg_file))
    monkeypatch.setattr(
        "core.config_manager.default_secrets_path", lambda *_a, **_k: secrets_file
    )

    cfg = AppConfig()
    cfg.server_url = "http://persisted:2283"
    save_config(cfg, path=cfg_file)
    save_secret_with_fallback(
        profile_name="default",
        key="api_key",
        value="persisted-key",
        provider="keyring",
        secrets_path=secrets_file,
    )

    gui.app_config = load_config()
    gui.inputs["config"]["server"].clear()
    gui.inputs["config"]["api_key"].clear()
    gui._mark_configuration_clean()
    gui._mark_server_details_clean()
    gui.inputs["config"]["skip-ssl"].setChecked(True)

    gui.save_configuration(show_popup=False)

    loaded = load_config()
    assert loaded.server_url == "http://persisted:2283"
    assert loaded.skip_ssl is True
    assert (
        get_secret_with_fallback(
            profile_name="default",
            key="api_key",
            provider="keyring",
            secrets_path=secrets_file,
        )
        == "persisted-key"
    )


def test_close_event_server_dirty_calls_save_server_details(gui, monkeypatch):
    from PySide6.QtGui import QCloseEvent

    calls = {"server": 0, "config": 0}

    monkeypatch.setattr(
        gui,
        "_prompt_save_pending_configuration",
        lambda context: QMessageBox.StandardButton.Save,
    )

    def _fake_save_server_details(show_popup=True):
        calls["server"] += 1
        gui._mark_server_details_clean()

    monkeypatch.setattr(gui, "save_server_details", _fake_save_server_details)
    monkeypatch.setattr(
        gui,
        "save_configuration",
        lambda show_popup=True: calls.__setitem__("config", calls["config"] + 1),
    )
    gui._mark_configuration_clean()
    gui._mark_server_details_clean()
    gui.inputs["config"]["server"].setText("http://changed:2283")

    event = QCloseEvent()
    gui.closeEvent(event)

    assert calls["server"] == 1
    assert calls["config"] == 0
    assert event.isAccepted()


def test_config_roundtrip(tmp_path, monkeypatch):
    cfg_file = tmp_path / "config.toml"
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(cfg_file))

    cfg = AppConfig()
    cfg.server_url = "http://localhost:2283"
    cfg.skip_ssl = True
    cfg.allow_untested_updates = True

    save_config(cfg)
    loaded = load_config()

    assert loaded.server_url == "http://localhost:2283"
    assert loaded.skip_ssl is True
    assert loaded.allow_untested_updates is True


def test_load_config_resolves_profile_once(tmp_path, monkeypatch):
    from core.profile_manager import profile_config_path

    monkeypatch.delenv("IMMICH_GO_GUI_CONFIG", raising=False)
    monkeypatch.setattr(
        "core.config_manager.default_config_dir", lambda: tmp_path / "config"
    )
    alpha_cfg = profile_config_path("alpha")
    alpha_cfg.parent.mkdir(parents=True, exist_ok=True)
    alpha_cfg.write_text(
        '[server]\nurl = "http://alpha.example:2283"\n', encoding="utf-8"
    )
    implicit_lookups = []

    def fake_resolve(profile_name=None, config=None):
        if profile_name:
            return profile_name
        implicit_lookups.append(1)
        return "alpha" if len(implicit_lookups) == 1 else "beta"

    monkeypatch.setattr("core.config_manager.resolve_profile_name", fake_resolve)

    cfg = load_config()

    assert cfg.profile_name == "alpha"
    assert cfg.server_url == "http://alpha.example:2283"
    assert len(implicit_lookups) <= 1


def test_keyring_disabled_warns_shadows_stale_keyring_and_blocks_copy(
    tmp_path, monkeypatch, gui
):
    from core.config_manager import (
        SecretStore,
        _keyring_disabled,
        clear_api_key,
        load_secrets,
    )
    from gui.mixins.persistence import PersistenceMixin

    cfg_file = tmp_path / "config.toml"
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(cfg_file))

    monkeypatch.setenv("IMMICH_GO_GUI_NO_KEYRING", "on")
    assert _keyring_disabled() is False

    monkeypatch.setenv("IMMICH_GO_GUI_NO_KEYRING", " True ")
    assert _keyring_disabled() is True
    assert PersistenceMixin._probe_keyring(gui) is False
    assert SecretStore.copy_secrets("default", "copy") is False

    warnings: list[str] = []
    res = save_secret_with_fallback(
        profile_name="default",
        key="api_key",
        value="new-secret",
        provider="keyring",
        warn_fn=warnings.append,
    )
    assert res.provider_used == "config"
    assert len(warnings) == 1
    assert "plaintext" in warnings[0].lower()
    assert "_file_override_keys" in load_secrets()

    # Re-enabling keyring must still prefer the replacement shadowed by override marker
    monkeypatch.delenv("IMMICH_GO_GUI_NO_KEYRING", raising=False)
    monkeypatch.setattr(
        SecretStore, "get_secret", staticmethod(lambda _p, _k: "stale-kr-value")
    )
    assert (
        get_secret_with_fallback(
            profile_name="default",
            key="api_key",
            provider="keyring",
        )
        == "new-secret"
    )

    clear_api_key()
    assert "api_key" not in load_secrets().get("_file_override_keys", [])


def test_create_qsettings_honors_ini_override(tmp_path, monkeypatch):
    from pathlib import Path

    from PySide6.QtCore import QSettings

    from gui.main_window import create_qsettings

    ini_path = tmp_path / "isolated" / "settings.ini"
    monkeypatch.setenv("IMMICH_GO_GUI_SETTINGS_PATH", str(ini_path))
    settings = create_qsettings()
    assert settings.format() == QSettings.Format.IniFormat
    assert Path(settings.fileName()) == ini_path


def test_secret_store_profile_scoped(monkeypatch):
    store = {}

    def mock_set(service, username, password):
        store[username] = password

    def mock_get(service, username):
        return store.get(username, None)

    def mock_delete(service, username):
        store.pop(username, None)

    monkeypatch.setattr("core.config_manager.keyring.set_password", mock_set)
    monkeypatch.setattr("core.config_manager.keyring.get_password", mock_get)
    monkeypatch.setattr("core.config_manager.keyring.delete_password", mock_delete)

    assert SecretStore.set_secret("default", "api_key", "key_default") is True
    assert SecretStore.set_secret("work", "api_key", "key_work") is True
    assert SecretStore.set_secret("work", "admin_api_key", "admin_work") is True

    assert SecretStore.get_secret("default", "api_key") == "key_default"
    assert SecretStore.get_secret("work", "api_key") == "key_work"
    assert SecretStore.get_secret("work", "admin_api_key") == "admin_work"

    SecretStore.clear_secret("work", "api_key")
    assert SecretStore.get_secret("work", "api_key") == ""
    assert SecretStore.get_secret("default", "api_key") == "key_default"


def test_secret_keyring_failure_fallback(tmp_path, monkeypatch):
    secrets_file = tmp_path / "secrets.toml"

    def mock_failing_set(service, username, password):
        raise RuntimeError("Keyring unavailable")

    def mock_failing_get(service, username):
        return ""

    monkeypatch.setattr("core.config_manager.keyring.set_password", mock_failing_set)
    monkeypatch.setattr("core.config_manager.keyring.get_password", mock_failing_get)

    res = save_secret_with_fallback(
        profile_name="default",
        key="api_key",
        value="fallback_secret",
        provider="keyring",
        secrets_path=secrets_file,
    )

    assert res.ok is True
    assert res.provider_used == "config"
    assert "keyring is unavailable" in res.message.lower()

    val = get_secret_with_fallback(
        profile_name="default",
        key="api_key",
        provider="keyring",
        secrets_path=secrets_file,
    )
    assert val == "fallback_secret"


def test_collect_form_state_excludes_secrets(gui):
    state = gui.collect_form_state()
    for tab_dict in state.values():
        for secret_key in ("api_key", "from-api-key", "admin_api_key"):
            assert secret_key not in tab_dict


def test_secret_copy_success_verification(monkeypatch):
    from core.config_manager import SecretStore

    secrets_db = {}

    def mock_set(profile, key, val):
        secrets_db[(profile, key)] = val
        return True

    def mock_get(profile, key):
        return secrets_db.get((profile, key), "")

    monkeypatch.setattr(SecretStore, "set_secret", mock_set)
    monkeypatch.setattr(SecretStore, "get_secret", mock_get)
    monkeypatch.setattr(SecretStore, "_get_secret_strict", mock_get)

    secrets_db[("src", "api_key")] = "my-secret-key"
    res = SecretStore.copy_secrets("src", "dst")
    assert res is True
    assert secrets_db.get(("dst", "api_key")) == "my-secret-key"


def test_advanced_secret_value_not_persisted(gui):
    gui.toggle_advanced(True)
    gui.adv_rows["upload-immich"]["from-admin-api-key"].set_state(
        {
            "enabled": True,
            "value": "super-secret-admin-key",
        }
    )

    state = gui.collect_form_state()
    saved = state["advanced"]["upload-immich"]["from-admin-api-key"]
    assert saved["enabled"] is False
    assert saved["value"] == ""


def test_secret_status_label_keyring(gui, monkeypatch):
    gui.app_config.secrets_provider = "keyring"
    monkeypatch.setattr(
        SecretStore, "get_secret", staticmethod(lambda *_: "secret-key")
    )
    monkeypatch.setattr(gui, "_secrets_file_has_key", lambda: False)
    gui._update_secret_status()
    assert "keyring" in gui.lbl_secret_status.text().lower()


def test_secret_status_label_file_fallback(gui, monkeypatch):
    gui.app_config.secrets_provider = "config"
    monkeypatch.setattr(SecretStore, "get_secret", staticmethod(lambda *_: ""))
    monkeypatch.setattr(gui, "_secrets_file_has_key", lambda: True)
    gui._update_secret_status()
    assert "secrets.toml" in gui.lbl_secret_status.text()


def test_profile_index_cached(tmp_path, monkeypatch):
    from core import profile_manager as pm

    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(tmp_path / "config.toml"))
    pm.clear_profiles_cache()
    (tmp_path / "profiles.toml").write_text(
        'schema_version = 1\nactive_profile = "default"\n[[profiles]]\nname = "default"\n',
        encoding="utf-8",
    )
    # Point profiles path
    monkeypatch.setattr(pm, "global_profiles_path", lambda: tmp_path / "profiles.toml")
    pm.clear_profiles_cache()
    first = pm._load_profiles_index()
    (tmp_path / "profiles.toml").write_text(
        'schema_version = 1\nactive_profile = "other"\n[[profiles]]\nname = "other"\n',
        encoding="utf-8",
    )
    second = pm._load_profiles_index()
    assert first is second
    assert second.get("active_profile") == "default"
    pm.clear_profiles_cache()
    third = pm._load_profiles_index()
    assert third.get("active_profile") == "other"


def test_legacy_root_config_migrated_when_profiles_dir_exists(tmp_path, monkeypatch):
    """Regression: profiles/ may exist before default/config.toml is populated."""
    from core.profile_manager import (
        clear_profiles_cache,
        migrate_single_config_to_default,
        profile_config_path,
    )

    base = tmp_path / "immich-go-gui"
    base.mkdir()
    legacy = base / "config.toml"
    legacy.write_text(
        '[server]\nurl = "http://legacy:2283"\n',
        encoding="utf-8",
    )
    (base / "profiles" / "default").mkdir(parents=True)

    monkeypatch.setattr("core.config_manager.default_config_dir", lambda: base)
    clear_profiles_cache()

    migrate_single_config_to_default()

    migrated = profile_config_path("default")
    assert migrated.exists()
    loaded = load_config(migrated)
    assert loaded.server_url == "http://legacy:2283"
    assert not legacy.exists()


def test_save_config_uses_profile_path_without_env_override(tmp_path, monkeypatch):
    """Save must land in profiles/{name}/config.toml, not the config root."""
    from core.profile_manager import clear_profiles_cache, profile_config_path

    base = tmp_path / "immich-go-gui"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    monkeypatch.delenv("IMMICH_GO_GUI_CONFIG", raising=False)
    monkeypatch.setattr("core.config_manager.default_config_dir", lambda: base)
    clear_profiles_cache()

    cfg = AppConfig()
    cfg.server_url = "http://saved:2283"
    cfg.profile_name = "default"
    save_config(cfg)

    path = profile_config_path("default")
    assert path == base / "profiles" / "default" / "config.toml"
    assert path.exists()
    loaded = load_config(path)
    assert loaded.server_url == "http://saved:2283"


@pytest.mark.skipif(
    not sys.platform.startswith("linux"),
    reason="XDG_CONFIG_HOME is honored only on Linux",
)
def test_linux_xdg_save_server_details_roundtrip(qapp, tmp_path, monkeypatch):
    """Regression: GUI save must persist server URL and API key under Linux XDG profile paths."""
    from unittest.mock import patch

    from core.profile_manager import profile_config_path
    from gui import ImmichGoGUI

    xdg = tmp_path / "xdg-config"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    monkeypatch.delenv("IMMICH_GO_GUI_CONFIG", raising=False)
    # Force the file-backed secrets path (no OS keyring) so the round-trip
    # exercises real secrets.toml I/O under the isolated XDG path and the
    # final assertion verifies the persisted key rather than a mocked value.
    monkeypatch.setattr(SecretStore, "set_secret", staticmethod(lambda *_: False))
    monkeypatch.setattr(SecretStore, "get_secret", staticmethod(lambda *_: ""))

    with (
        patch.object(ImmichGoGUI, "check_binary_version"),
        patch.object(ImmichGoGUI, "_probe_keyring", return_value=True),
        patch("PySide6.QtWidgets.QMessageBox.warning"),
    ):
        gui = ImmichGoGUI()
        gui._conn_test_debounce.stop()
        gui._auto_test_connection = lambda: None
        gui.inputs["config"]["server"].setText("http://linux-host:2283")
        gui.inputs["config"]["api_key"].setText("roundtrip-key")
        gui.save_server_details(show_popup=False)

        cfg_path = profile_config_path("default")
        assert (
            cfg_path == xdg / "immich-go-gui" / "profiles" / "default" / "config.toml"
        )
        assert load_config(cfg_path).server_url == "http://linux-host:2283"

        gui.inputs["config"]["server"].clear()
        gui.inputs["config"]["api_key"].clear()
        gui.load_configuration()

        assert gui.inputs["config"]["server"].text() == "http://linux-host:2283"
        assert gui.inputs["config"]["api_key"].text() == "roundtrip-key"

        gui._force_close = True
        gui.close()


@pytest.mark.skipif(
    not sys.platform.startswith("linux"),
    reason="XDG_CONFIG_HOME is honored only on Linux",
)
def test_linux_xdg_save_configuration_roundtrip(qapp, tmp_path, monkeypatch):
    """
    Verify that saving configuration under an XDG configuration directory persists the server URL.
    """
    from unittest.mock import patch

    from core.profile_manager import clear_profiles_cache, profile_config_path
    from gui import ImmichGoGUI

    xdg = tmp_path / "xdg-config"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    monkeypatch.delenv("IMMICH_GO_GUI_CONFIG", raising=False)
    clear_profiles_cache()

    with (
        patch.object(ImmichGoGUI, "check_binary_version"),
        patch.object(ImmichGoGUI, "_probe_keyring", return_value=True),
        patch("PySide6.QtWidgets.QMessageBox.warning"),
        patch("PySide6.QtWidgets.QMessageBox.information"),
    ):
        gui = ImmichGoGUI()
        gui._conn_test_debounce.stop()
        gui._auto_test_connection = lambda: None
        gui._mark_configuration_clean()
        gui._mark_server_details_clean()
        gui.inputs["config"]["server"].setText("http://linux-save-config:2283")
        gui._save_from_menu()
        gui._force_close = True
        gui.close()

    cfg_path = profile_config_path("default")
    assert load_config(cfg_path).server_url == "http://linux-save-config:2283"


def test_concurrent_atomic_write_text_and_ensure_default_profile(tmp_path, monkeypatch):
    import concurrent.futures

    from core.config_manager import _atomic_write_text
    from core.profile_manager import clear_profiles_cache, ensure_default_profile

    cfg_dir = tmp_path / "cfg"
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(cfg_dir / "config.toml"))
    clear_profiles_cache()

    target = cfg_dir / "profiles.toml"

    def _worker(worker_id: int) -> None:
        for idx in range(25):
            ensure_default_profile()
            if idx % 2 == 0:
                _atomic_write_text(
                    tmp_path / "shared.txt",
                    f"worker={worker_id} iter={idx}\n",
                )

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(_worker, i) for i in range(4)]
        for fut in futures:
            fut.result()

    assert target.is_file()
    assert not list((tmp_path).rglob("*.tmp"))


def test_async_secrets_completion_preserves_intervening_edits_and_pending_creds(
    gui, tmp_path, monkeypatch
):
    from unittest.mock import MagicMock

    from core.models import AppConfig

    cfg = AppConfig(secrets_provider="keyring")
    saved: list[tuple[str, str]] = []

    monkeypatch.setattr("gui.mixins.persistence.load_config", lambda **_: cfg)
    monkeypatch.setattr(
        "gui.mixins.persistence.default_config_path",
        lambda *_: tmp_path / "config.toml",
    )
    monkeypatch.setattr("gui.mixins.persistence.save_config", lambda *_, **__: None)
    monkeypatch.setattr("gui.mixins.persistence.save_server_url", lambda *_, **__: None)
    monkeypatch.setattr(
        "gui.mixins.persistence.QThreadPool.globalInstance",
        lambda: MagicMock(),
    )
    monkeypatch.setattr(
        "gui.mixins.persistence._get_secret_with_source",
        lambda **kw: (
            ("stored-api", "keyring")
            if kw.get("key") == "api_key"
            else ("stored-admin", "keyring")
        ),
    )
    monkeypatch.setattr(
        "gui.mixins.persistence.save_secret_with_fallback",
        lambda **kw: (
            saved.append((kw["key"], kw["value"])),
            MagicMock(message=""),
        )[1],
    )

    gui.inputs["config"]["api_key"].setText("")
    gui.inputs["config"]["api_key"].setModified(False)
    gui.inputs["config"]["admin_api_key"].setText("")
    gui.inputs["config"]["admin_api_key"].setModified(False)

    gui.load_configuration(async_secrets=True)
    # User edits server URL while startup secrets are still pending.
    gui.inputs["config"]["server"].setText("https://edited.example.com")
    # Late async arrival populates credentials without marking server edit clean.
    gui._on_startup_secrets_loaded(
        gui._secrets_load_gen,
        "default",
        "stored-api",
        "stored-admin",
        "stored-api",
        True,
    )
    assert gui.has_unsaved_server_details() is True

    # Also verify saving while pending does not clobber stored secrets with empty strings.
    gui.inputs["config"]["api_key"].setText("")
    gui.inputs["config"]["api_key"].setModified(False)
    gui.inputs["config"]["admin_api_key"].setText("")
    gui.inputs["config"]["admin_api_key"].setModified(False)
    gui.load_configuration(async_secrets=True)
    gui.save_server_details(show_popup=False)
    gui.save_configuration(show_popup=False)
    assert ("api_key", "stored-api") in saved
    assert ("admin_api_key", "stored-admin") in saved


def test_clear_api_key_uses_default_profile_path(tmp_path, monkeypatch):
    from core.config_manager import clear_api_key, get_api_key, set_api_key
    from core.models import AppConfig
    from core.profile_manager import (
        clear_profiles_cache,
        create_profile,
        set_active_profile_name,
    )

    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(tmp_path / "config.toml"))
    clear_profiles_cache()
    create_profile("work")
    set_active_profile_name("work")

    monkeypatch.setattr(SecretStore, "set_secret", staticmethod(lambda *_: False))
    monkeypatch.setattr(SecretStore, "get_secret", staticmethod(lambda *_: ""))
    monkeypatch.setattr(SecretStore, "clear_secret", staticmethod(lambda *_: None))

    cfg = AppConfig(secrets_provider="config")
    set_api_key("my-default-key", cfg)
    assert get_api_key(cfg) == "my-default-key"
    clear_api_key(cfg)
    assert get_api_key(cfg) == ""


def test_ensure_default_profile_cache_not_poisoned_on_save_failure(
    tmp_path, monkeypatch
):
    import tomllib

    from core import profile_manager as pm

    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(tmp_path / "config.toml"))
    pm.clear_profiles_cache()
    idx_path = pm.global_profiles_path()
    idx_path.parent.mkdir(parents=True, exist_ok=True)
    # Existing incomplete index lacking default profile and schema_version.
    idx_path.write_text('active_profile = "work"\n', encoding="utf-8")

    orig_save = pm._save_profiles_index

    def fail_once(data):
        raise OSError("disk full")

    monkeypatch.setattr(pm, "_save_profiles_index", fail_once)
    with pytest.raises(OSError, match="disk full"):
        pm.ensure_default_profile()

    monkeypatch.setattr(pm, "_save_profiles_index", orig_save)
    pm.ensure_default_profile()
    assert "default" in [p.name for p in pm.list_profiles()]
    disk_data = tomllib.loads(idx_path.read_text(encoding="utf-8"))
    assert disk_data.get("schema_version") == 1
    assert any(p.get("name") == "default" for p in disk_data.get("profiles", []))


def test_reset_unmaterialized_monitor_advanced_flags_persists_empty(
    gui, tmp_path, monkeypatch
):
    from core.monitor_config import MonitorConfig, MonitorConfigStore
    from gui.mixins.layout import _LazyTabDict

    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(tmp_path / "config.toml"))
    cfg = MonitorConfig(advanced_state={"pause-jobs": {"enabled": True, "value": 1}})
    MonitorConfigStore.save(cfg, "default")

    lazy_adv = _LazyTabDict()
    lazy_adv.register_factory("monitor", lambda: {})
    monkeypatch.setattr(gui, "adv_rows", lazy_adv)
    monkeypatch.setattr(
        gui, "_pending_monitor_advanced_state", dict(cfg.advanced_state)
    )

    gui.reset_advanced_flags("monitor")
    assert gui._pending_monitor_advanced_state == {}

    gui._save_monitor_state()
    reloaded = MonitorConfigStore.load("default")
    assert reloaded.advanced_state == {}


def test_secret_store_legacy_migration_thread_safe(monkeypatch):
    import concurrent.futures

    store: dict[str, str] = {"immich_api_key": "LEGACY_KEY"}
    lock = __import__("threading").Lock()

    class _MockKeyring:
        def get_password(self, _svc, user):
            with lock:
                return store.get(user, "")

        def set_password(self, _svc, user, val):
            with lock:
                store[user] = val

        def delete_password(self, _svc, user):
            with lock:
                store.pop(user, None)

    monkeypatch.setattr("core.config_manager._get_keyring", lambda: _MockKeyring())

    def _writer():
        return SecretStore.set_secret("default", "api_key", "NEW_KEY")

    def _reader():
        return SecretStore.get_secret("default", "api_key")

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        f_r = pool.submit(_reader)
        f_w = pool.submit(_writer)
        r_val = f_r.result()
        w_ok = f_w.result()

    assert w_ok is True
    assert r_val in ("LEGACY_KEY", "NEW_KEY")
    assert store["default:api_key"] == "NEW_KEY"
    assert "immich_api_key" not in store


def test_explicit_empty_api_key_save_prevents_legacy_resurrection(monkeypatch):
    store: dict[str, str] = {"immich_api_key": "OLD_LEGACY"}

    class _MockKeyring:
        def get_password(self, _svc, user):
            return store.get(user, "")

        def set_password(self, _svc, user, val):
            store[user] = val

        def delete_password(self, _svc, user):
            store.pop(user, None)

    monkeypatch.setattr("core.config_manager._get_keyring", lambda: _MockKeyring())
    assert SecretStore.set_secret("default", "api_key", "") is True
    assert SecretStore.get_secret("default", "api_key") == ""
    assert "immich_api_key" not in store


def test_copy_secrets_rolls_back_partial_writes_and_restores_previous(monkeypatch):
    store: dict[str, str] = {
        "src:api_key": "SRC_API",
        "src:admin_api_key": "SRC_ADMIN",
        "dst:api_key": "PREV_DST_API",
    }

    class _MockKeyring:
        def get_password(self, _svc, user):
            return store.get(user, "")

        def set_password(self, _svc, user, val):
            if user == "dst:admin_api_key":
                raise RuntimeError("keyring write failed")
            store[user] = val

        def delete_password(self, _svc, user):
            store.pop(user, None)

    monkeypatch.setattr("core.config_manager._get_keyring", lambda: _MockKeyring())
    monkeypatch.delenv("IMMICH_GO_GUI_NO_KEYRING", raising=False)

    assert SecretStore.copy_secrets("src", "dst") is False
    # Pre-existing dst:api_key restored; dst:admin_api_key absent
    assert store["dst:api_key"] == "PREV_DST_API"
    assert "dst:admin_api_key" not in store

    # When destination had no prior entries, newly written api_key is removed
    store.pop("dst:api_key")
    assert SecretStore.copy_secrets("src", "dst") is False
    assert "dst:api_key" not in store
    assert "dst:admin_api_key" not in store


def test_migrate_legacy_secrets_does_not_overwrite_concurrent_destination(
    tmp_path, monkeypatch
):
    """Windows retry during legacy secrets migration must not clobber a concurrent file."""
    import contextlib
    import os
    import sys

    from core import config_manager as cm
    from core import profile_manager as pm

    base_dir = tmp_path / "cfg"
    base_dir.mkdir(parents=True)
    legacy_sec = base_dir / "secrets.toml"
    legacy_sec.write_text('api_key = "LEGACY_KEY"\n', encoding="utf-8")

    default_dir = base_dir / "profiles" / "default"
    default_sec = default_dir / "secrets.toml"

    monkeypatch.delenv("IMMICH_GO_GUI_CONFIG", raising=False)
    monkeypatch.setattr(cm, "default_config_dir", lambda: base_dir)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(pm, "_profiles_index_lock", contextlib.nullcontext)
    pm.clear_profiles_cache()

    real_link = os.link
    attempts = {"n": 0}

    def _fail_once_then_race(src, dst):
        attempts["n"] += 1
        if attempts["n"] == 1:
            # Another session creates default/secrets.toml before retry runs.
            default_sec.write_text('api_key = "CONCURRENT_NEW_KEY"\n', encoding="utf-8")
            raise PermissionError("simulated sharing violation")
        return real_link(src, dst)

    monkeypatch.setattr(os, "link", _fail_once_then_race)
    monkeypatch.setattr(cm.time, "sleep", lambda _s: None)

    pm.migrate_single_config_to_default()

    assert attempts["n"] == 1
    assert default_sec.read_text(encoding="utf-8") == 'api_key = "CONCURRENT_NEW_KEY"\n'
    assert legacy_sec.exists()
    assert not (base_dir / "secrets.toml.pre-profile.bak").exists()
    assert list(default_dir.glob(".*.tmp")) == []


def test_create_profile_rollback_preserves_preexisting_destination_files(
    tmp_path, monkeypatch
):
    from core.config_manager import SecretStore
    from core.profile_manager import (
        clear_profiles_cache,
        create_profile,
        profile_config_path,
        profile_dir,
        profile_secrets_path,
    )

    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(tmp_path / "config.toml"))
    clear_profiles_cache()
    create_profile("src")
    profile_config_path("src").write_text('server = "http://src"\n', encoding="utf-8")
    # Intentionally omit src secrets.toml to verify dst's pre-existing secrets.toml survives

    dst_dir = profile_dir("dst")
    dst_dir.mkdir(parents=True, exist_ok=True)
    dst_sec = profile_secrets_path("dst")
    dst_sec.write_text('api_key = "keep-preexisting-secret"\n', encoding="utf-8")
    extra_note = dst_dir / "notes.txt"
    extra_note.write_text("keep-note", encoding="utf-8")

    monkeypatch.setattr(SecretStore, "copy_secrets", staticmethod(lambda _s, _d: False))
    with pytest.raises(RuntimeError, match="Failed to copy secrets"):
        create_profile("dst", copy_from="src")

    # Newly created dst config.toml is rolled back; pre-existing files remain intact
    assert not profile_config_path("dst").exists()
    assert (
        dst_sec.read_text(encoding="utf-8") == 'api_key = "keep-preexisting-secret"\n'
    )
    assert extra_note.read_text(encoding="utf-8") == "keep-note"

    # When dst config.toml ALSO pre-existed, rollback restores its original contents
    dst_cfg = profile_config_path("dst")
    dst_cfg.write_text('server = "http://original-dst"\n', encoding="utf-8")
    with pytest.raises(RuntimeError, match="Failed to copy secrets"):
        create_profile("dst", copy_from="src")
    assert dst_cfg.read_text(encoding="utf-8") == 'server = "http://original-dst"\n'


def test_copy_secrets_aborts_before_writing_when_backup_read_fails(monkeypatch):
    from core.config_manager import SecretStore

    store: dict[str, str] = {
        "src:api_key": "dummy-src-1",
        "src:admin_api_key": "dummy-src-2",
        "dst:api_key": "dummy-dst-1",
    }
    writes: list[tuple[str, str]] = []

    class _FlakyReadKeyring:
        def get_password(self, _service: str, user: str) -> str | None:
            if user == "dst:api_key":
                raise RuntimeError("keyring read failed")
            return store.get(user)

        def set_password(self, _service: str, user: str, val: str) -> None:
            writes.append((user, val))
            store[user] = val

        def delete_password(self, _service: str, user: str) -> None:
            store.pop(user, None)

    monkeypatch.setattr("core.config_manager._get_keyring", lambda: _FlakyReadKeyring())
    assert SecretStore.copy_secrets("src", "dst") is False
    assert writes == []
    assert store["dst:api_key"] == "dummy-dst-1"


@pytest.mark.parametrize(
    ("server_saves", "settings_save", "expected_calls", "expected_success"),
    [
        (False, True, ["server"], False),
        (True, False, ["server", "settings"], False),
        (True, True, ["server", "settings"], True),
    ],
    ids=["server-save-fails", "settings-save-fails", "both-save"],
)
def test_save_pending_configuration_reports_remaining_dirty_tracks(
    server_saves, settings_save, expected_calls, expected_success
):
    host = MagicMock()
    dirty = {"server": True, "settings": True}
    calls = []

    def save(track, succeeds):
        calls.append(track)
        if succeeds:
            dirty[track] = False

    host.has_unsaved_server_details.side_effect = lambda: dirty["server"]
    host.has_unsaved_changes.side_effect = lambda: dirty["settings"]
    host.save_server_details.side_effect = lambda **_: save("server", server_saves)
    host.save_configuration.side_effect = lambda **_: save("settings", settings_save)

    assert PersistenceMixin._save_pending_configuration(host) is expected_success
    assert calls == expected_calls
