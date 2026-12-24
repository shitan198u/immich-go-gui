from PySide6.QtWidgets import QLineEdit, QMessageBox

from core.profile_manager import (
    active_profile_name,
    clear_profiles_cache,
    create_profile,
    delete_profile,
    duplicate_profile,
    global_profiles_path,
    list_profiles,
    profile_dir,
    rename_profile,
    set_active_profile_name,
    validate_profile_name,
)


def test_profile_manager_lifecycle(tmp_path, monkeypatch):
    cfg_dir = tmp_path / "config_dir"
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(cfg_dir / "config.toml"))

    profiles = list_profiles()
    assert len(profiles) >= 1
    assert active_profile_name() == "default"

    # Create new profile
    pinfo = create_profile("work")
    assert pinfo.name == "work"

    all_p = [p.name for p in list_profiles()]
    assert "work" in all_p

    # Set active
    set_active_profile_name("work")
    assert active_profile_name() == "work"

    # Duplicate
    dup = duplicate_profile("work", "work_copy")
    assert dup.name == "work_copy"
    assert "work_copy" in [p.name for p in list_profiles()]

    # Rename
    rename_profile("work_copy", "work_renamed")
    assert "work_renamed" in [p.name for p in list_profiles()]
    assert "work_copy" not in [p.name for p in list_profiles()]

    # Delete
    delete_profile("work_renamed")
    assert "work_renamed" not in [p.name for p in list_profiles()]


def test_profile_name_validation():
    valid, err = validate_profile_name("work_profile-1")
    assert valid is True

    valid, err = validate_profile_name("../bad_path")
    assert valid is False

    valid, _err = validate_profile_name("")
    assert valid is False


def test_profile_manager_rejects_and_skips_invalid_profile_names(tmp_path, monkeypatch):
    import pytest

    cfg_dir = tmp_path / "config_dir"
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(cfg_dir / "config.toml"))
    clear_profiles_cache()

    with pytest.raises(ValueError):
        profile_dir("../escape")

    with pytest.raises(ValueError):
        create_profile("ok", copy_from="../escape")
    assert not (cfg_dir / "profiles" / "ok").exists()

    idx_path = global_profiles_path()
    idx_path.parent.mkdir(parents=True, exist_ok=True)
    idx_path.write_text(
        "schema_version = 1\n"
        'active_profile = "default"\n\n'
        '[[profiles]]\nname = "default"\n\n'
        '[[profiles]]\nname = "../escape"\n\n'
        '[[profiles]]\nname = "work"\n',
        encoding="utf-8",
    )
    clear_profiles_cache()

    names = [p.name for p in list_profiles()]
    assert names == ["default", "work"]


def test_profile_manager_repairs_invalid_active_profile(tmp_path, monkeypatch):
    import pytest

    from core.run_history import history_file_path

    cfg_dir = tmp_path / "config_dir"
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(cfg_dir / "config.toml"))
    idx_path = global_profiles_path()
    idx_path.parent.mkdir(parents=True, exist_ok=True)

    for raw_active in ('"../escape"', "123"):
        idx_path.write_text(
            "schema_version = 1\n"
            f"active_profile = {raw_active}\n\n"
            '[[profiles]]\nname = "default"\n',
            encoding="utf-8",
        )
        clear_profiles_cache()

        assert active_profile_name() == "default"
        assert "default" in history_file_path().parts
        assert 'active_profile = "default"' in idx_path.read_text(encoding="utf-8")

    with pytest.raises(ValueError):
        profile_dir("../escape")


def test_profile_repair_preserves_newer_selection_from_other_instance(
    tmp_path, monkeypatch
):
    from core.profile_manager import (
        _load_profiles_index,
        clear_profiles_cache,
        global_profiles_path,
    )

    cfg_dir = tmp_path / "config_dir"
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(cfg_dir / "config.toml"))
    clear_profiles_cache()
    idx_path = global_profiles_path()
    idx_path.parent.mkdir(parents=True, exist_ok=True)
    idx_path.write_text(
        "schema_version = 1\n"
        'active_profile = "../escape"\n\n'
        '[[profiles]]\nname = "default"\n',
        encoding="utf-8",
    )
    clear_profiles_cache()
    # Populate this instance's cache with the invalid snapshot before another
    # instance repairs the index and selects a valid profile.
    _load_profiles_index()
    idx_path.write_text(
        "schema_version = 1\n"
        'active_profile = "work"\n\n'
        '[[profiles]]\nname = "default"\n\n'
        '[[profiles]]\nname = "work"\n',
        encoding="utf-8",
    )

    assert active_profile_name() == "work"
    assert 'active_profile = "work"' in idx_path.read_text(encoding="utf-8")


def test_create_profile_rechecks_uniqueness_inside_lock(tmp_path, monkeypatch):
    import pytest

    from core import profile_manager
    from core.profile_manager import clear_profiles_cache

    cfg_dir = tmp_path / "config_dir"
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(cfg_dir / "config.toml"))
    clear_profiles_cache()
    create_profile("work")
    original_list_profiles = profile_manager.list_profiles
    monkeypatch.setattr(profile_manager, "list_profiles", lambda: [])

    with pytest.raises(ValueError, match="already exists"):
        create_profile("WORK")
    names = [p.name for p in original_list_profiles()]
    assert "WORK" not in names
    assert [name.lower() for name in names].count("work") == 1


def test_delete_profile_resets_concurrent_active_selection(tmp_path, monkeypatch):
    from core import profile_manager
    from core.profile_manager import clear_profiles_cache, global_profiles_path

    cfg_dir = tmp_path / "config_dir"
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(cfg_dir / "config.toml"))
    clear_profiles_cache()
    create_profile("work")
    set_active_profile_name("work")
    monkeypatch.setattr(profile_manager, "active_profile_name", lambda: "default")

    profile_manager.delete_profile("work")

    idx_text = global_profiles_path().read_text(encoding="utf-8")
    assert 'active_profile = "default"' in idx_text
    assert 'name = "work"' not in idx_text


def test_switch_profile_uses_loaded_session_profile(gui, monkeypatch):
    actions = []
    gui.app_config.profile_name = "alpha"
    monkeypatch.setattr("gui.mixins.profiles_ui.active_profile_name", lambda: "beta")
    monkeypatch.setattr(gui, "_block_if_active_run", lambda _desc: False)
    monkeypatch.setattr(gui, "has_unsaved_server_details", lambda: False)
    monkeypatch.setattr(gui, "has_unsaved_changes", lambda: False)
    monkeypatch.setattr(
        "gui.mixins.profiles_ui.set_active_profile_name",
        lambda name: actions.append(f"active:{name}"),
    )
    monkeypatch.setattr(gui, "load_configuration", lambda: actions.append("loaded"))
    monkeypatch.setattr(gui, "update_profiles_menu", lambda: None)
    monkeypatch.setattr(gui, "update_window_title", lambda: None)

    gui.switch_profile("beta")

    assert actions == ["active:beta", "loaded"]


def test_rename_profile_uses_loaded_session_profile(gui, monkeypatch):
    calls = []
    gui.app_config.profile_name = "alpha"
    monkeypatch.setattr("gui.mixins.profiles_ui.active_profile_name", lambda: "beta")
    monkeypatch.setattr(gui, "_block_if_active_run", lambda _desc: False)
    monkeypatch.setattr(
        "gui.mixins.profiles_ui.QInputDialog.getText",
        lambda *a, **k: ("alpha_renamed", True),
    )
    monkeypatch.setattr(
        "gui.mixins.profiles_ui.rename_profile",
        lambda old, new: calls.append((old, new)),
    )
    monkeypatch.setattr(gui, "update_profiles_menu", lambda: None)
    monkeypatch.setattr(gui, "update_window_title", lambda: None)
    monkeypatch.setattr(
        gui.runs_page,
        "on_profile_changed",
        lambda name: calls.append(("page", name)),
    )

    gui.on_rename_profile_clicked()

    assert calls == [("alpha", "alpha_renamed"), ("page", "alpha_renamed")]
    assert gui.app_config.profile_name == "alpha_renamed"


def test_profile_switch_save_discard_cancel(gui, monkeypatch):
    actions = []
    prompts = []

    def fake_prompt(context):
        prompts.append(context)
        return actions[-1]

    monkeypatch.setattr(gui, "_prompt_save_pending_configuration", fake_prompt)
    monkeypatch.setattr(
        gui,
        "_save_pending_configuration",
        lambda show_popup=False: (actions.append("saved_pending"), True)[1],
    )
    monkeypatch.setattr(
        "gui.mixins.profiles_ui.set_active_profile_name",
        lambda name: actions.append(f"active:{name}"),
    )
    monkeypatch.setattr(gui, "load_configuration", lambda: actions.append("loaded"))
    monkeypatch.setattr(gui, "update_profiles_menu", lambda: None)
    monkeypatch.setattr(gui, "update_window_title", lambda: None)
    monkeypatch.setattr("gui.mixins.profiles_ui.active_profile_name", lambda: "default")

    actions.append(QMessageBox.StandardButton.Cancel)
    gui._mark_configuration_clean()
    gui._mark_server_details_clean()
    gui.inputs["config"]["server"].setText("http://changed:2283")
    gui.switch_profile("work")
    assert "active:work" not in actions
    assert prompts == ["switching profile"]

    actions.clear()
    prompts.clear()
    gui._mark_configuration_clean()
    gui._mark_server_details_clean()
    gui.switch_profile("work")
    assert "saved_pending" not in actions
    assert "active:work" in actions
    assert "loaded" in actions

    actions.clear()
    prompts.clear()
    actions.append(QMessageBox.StandardButton.Discard)
    gui._mark_configuration_clean()
    gui._mark_server_details_clean()
    gui.inputs["config"]["server"].setText("http://changed:2283")
    gui.switch_profile("home")
    assert "saved_pending" not in actions
    assert "active:home" in actions
    assert "loaded" in actions

    actions.clear()
    prompts.clear()
    actions.append(QMessageBox.StandardButton.Save)
    gui._mark_configuration_clean()
    gui._mark_server_details_clean()
    gui.inputs["config"]["server"].setText("http://save-me:2283")
    gui.switch_profile("office")
    assert "saved_pending" in actions
    assert "active:office" in actions


def test_profile_switch_save_failure_keeps_current_profile(gui, monkeypatch):
    actions = []

    monkeypatch.setattr(gui, "has_unsaved_server_details", lambda: False)
    monkeypatch.setattr(gui, "has_unsaved_changes", lambda: True)
    monkeypatch.setattr(
        gui,
        "_prompt_save_pending_configuration",
        lambda _context: QMessageBox.StandardButton.Save,
    )
    monkeypatch.setattr(
        gui,
        "_save_pending_configuration",
        lambda show_popup=False: actions.append("saved") or False,
    )
    monkeypatch.setattr(
        "gui.mixins.profiles_ui.set_active_profile_name",
        lambda name: actions.append(f"active:{name}"),
    )
    monkeypatch.setattr(gui, "load_configuration", lambda: actions.append("loaded"))
    monkeypatch.setattr(gui, "update_profiles_menu", lambda: None)
    monkeypatch.setattr(gui, "update_window_title", lambda: None)
    monkeypatch.setattr("gui.mixins.profiles_ui.active_profile_name", lambda: "default")

    gui._mark_configuration_clean()
    gui._mark_server_details_clean()
    gui.inputs["config"]["server"].setText("http://save-me:2283")
    gui.switch_profile("work")
    assert actions == ["saved"]


def test_profile_switch_both_tracks_dirty_single_prompt(gui, monkeypatch):
    prompts = []

    def fake_prompt(context):
        prompts.append(context)
        return QMessageBox.StandardButton.Save

    saved = {"n": 0}
    monkeypatch.setattr(gui, "_prompt_save_pending_configuration", fake_prompt)
    monkeypatch.setattr(
        gui,
        "_save_pending_configuration",
        lambda show_popup=False: (saved.__setitem__("n", saved["n"] + 1), True)[1],
    )
    monkeypatch.setattr(
        "gui.mixins.profiles_ui.set_active_profile_name", lambda _: None
    )
    monkeypatch.setattr(gui, "load_configuration", lambda: None)
    monkeypatch.setattr(gui, "update_profiles_menu", lambda: None)
    monkeypatch.setattr(gui, "update_window_title", lambda: None)
    monkeypatch.setattr("gui.mixins.profiles_ui.active_profile_name", lambda: "default")

    gui._mark_configuration_clean()
    gui._mark_server_details_clean()
    gui.inputs["config"]["api_key"].setText("new-key")
    gui.inputs["config"]["skip-ssl"].setChecked(
        not gui.inputs["config"]["skip-ssl"].isChecked()
    )

    gui.switch_profile("work")
    assert len(prompts) == 1
    assert saved["n"] == 1


def test_profile_switch_resets_password_visibility_and_conn_state(
    gui, tmp_path, monkeypatch
):
    cfg_dir = tmp_path / "cfg"
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(cfg_dir / "config.toml"))
    monkeypatch.setenv("IMMICH_GO_GUI_HEADLESS", "1")
    monkeypatch.setattr(gui, "_probe_keyring", lambda: False)
    create_profile("work")

    gui.load_configuration()
    # Switch to Upload task tab where server-required status displays "Connected".
    gui.stacked_widget.setCurrentIndex(1)

    # Simulate revealed secrets and a passing connection test on profile A.
    for edit in (gui.api_key_edit, gui.admin_api_key_edit):
        toggle_action = next(
            act for act in edit.actions() if getattr(act, "icon_name", None) == "eye"
        )
        toggle_action.trigger()
        assert edit.echoMode() == QLineEdit.EchoMode.Normal
        assert toggle_action.icon_name == "eye-off"

    gui._last_conn_test_ok = True
    prev_gen = getattr(gui, "_conn_test_gen", 0)
    gui.update_status()
    assert gui.status_card.txt_s.text() == "Server: Connected"

    # Switch to profile B -> secrets re-mask and cached connection state clears.
    gui._mark_configuration_clean()
    gui._mark_server_details_clean()
    gui.switch_profile("work")

    for edit in (gui.api_key_edit, gui.admin_api_key_edit):
        assert edit.echoMode() == QLineEdit.EchoMode.Password
        toggle_actions = [act for act in edit.actions() if hasattr(act, "icon_name")]
        assert any(act.icon_name == "eye" for act in toggle_actions)
        assert not any(act.icon_name == "eye-off" for act in toggle_actions)

    assert gui._last_conn_test_ok is None
    assert getattr(gui, "_conn_test_gen", 0) > prev_gen
    assert gui.status_card.txt_s.text() != "Server: Connected"


def test_active_profile_name_rejects_poisoned_index(tmp_path, monkeypatch):
    from core.profile_manager import clear_profiles_cache, global_profiles_path

    cfg_dir = tmp_path / "config_dir"
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(cfg_dir / "config.toml"))
    clear_profiles_cache()
    list_profiles()
    idx = global_profiles_path()
    idx.write_text(
        'active_profile = "../escape"\n[[profiles]]\nname = "default"\n',
        encoding="utf-8",
    )
    clear_profiles_cache()

    assert active_profile_name() == "default"


def test_set_active_profile_name_rejects_invalid_names(tmp_path, monkeypatch):
    import pytest

    cfg_dir = tmp_path / "config_dir"
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(cfg_dir / "config.toml"))

    with pytest.raises(ValueError, match=r"Invalid|empty|path|characters|cannot"):
        set_active_profile_name("../x")
    with pytest.raises(ValueError, match=r"empty|cannot"):
        set_active_profile_name("")


def test_legacy_secrets_migration_restricts_permissions(tmp_path, monkeypatch):
    import os
    import stat

    from core.profile_manager import (
        clear_profiles_cache,
        migrate_single_config_to_default,
        profile_secrets_path,
    )

    base = tmp_path / "immich-go-gui"
    base.mkdir()
    legacy = base / "secrets.toml"
    legacy.write_text('api_key = "secret"\n', encoding="utf-8")
    os.chmod(legacy, 0o644)

    monkeypatch.setattr("core.config_manager.default_config_dir", lambda: base)
    clear_profiles_cache()

    migrate_single_config_to_default()

    dest = profile_secrets_path("default")
    assert dest.is_file()
    bak = base / "secrets.toml.pre-profile.bak"
    assert bak.is_file()
    if os.name == "posix":
        assert stat.S_IMODE(dest.stat().st_mode) == 0o600
        assert stat.S_IMODE(bak.stat().st_mode) == 0o600


def test_active_profile_name_handles_non_string_index(tmp_path, monkeypatch):
    from core.profile_manager import clear_profiles_cache, global_profiles_path

    cfg_dir = tmp_path / "config_dir"
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(cfg_dir / "config.toml"))
    clear_profiles_cache()
    list_profiles()
    idx = global_profiles_path()
    idx.write_text(
        'active_profile = 123\n[[profiles]]\nname = "default"\n', encoding="utf-8"
    )
    clear_profiles_cache()

    assert active_profile_name() == "default"


def test_create_profile_copy_restricts_secrets_permissions(tmp_path, monkeypatch):
    import os
    import stat

    from core.profile_manager import clear_profiles_cache, profile_secrets_path

    cfg_dir = tmp_path / "config_dir"
    monkeypatch.setenv("IMMICH_GO_GUI_CONFIG", str(cfg_dir / "config.toml"))
    clear_profiles_cache()
    list_profiles()
    src_sec = profile_secrets_path("default")
    src_sec.parent.mkdir(parents=True, exist_ok=True)
    src_sec.write_text('api_key = "secret"\n', encoding="utf-8")
    if os.name == "posix":
        os.chmod(src_sec, 0o644)

    create_profile("copied", copy_from="default")
    dst_sec = profile_secrets_path("copied")
    assert dst_sec.is_file()
    if os.name == "posix":
        assert stat.S_IMODE(dst_sec.stat().st_mode) == 0o600
