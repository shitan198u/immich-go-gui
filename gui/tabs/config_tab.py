from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from core import (
    DEFAULT_FLATPAK_APP_ID,
    default_binary_base_dir,
    default_config_dir,
    default_secrets_path,
    flatpak_app_id,
    is_flatpak,
    load_binary_metadata,
)
from gui.mixins.app_update import _gui_version
from gui.widgets import BasePage, Card, ElidingLabel, FormSection, spin_with_unit_label
from theme import THEME_DARK, THEME_LIGHT, THEME_SYSTEM


def build_config_tab(host) -> QWidget:
    root = QWidget()
    root.setObjectName("SubTabPage")
    root_lay = QVBoxLayout(root)
    root_lay.setContentsMargins(24, 16, 24, 0)
    root_lay.setSpacing(0)

    config_tabs = QTabWidget()
    config_tabs.setDocumentMode(True)
    config_tabs.tabBar().setDrawBase(False)
    host.config_tabs = config_tabs
    root_lay.addWidget(config_tabs)

    # ── Sub-tab 1: Server & Security ─────────────────────────
    page = BasePage()
    page.layout.setContentsMargins(0, 16, 0, 24)
    page.layout.setSpacing(20)
    host.inputs["config"] = {}

    card = Card("Immich Server Connection", required=True)
    form = FormSection()

    host.server_url_edit = QLineEdit()
    host.server_url_edit.setPlaceholderText("http://localhost:2283")
    host.inputs["config"]["server"] = host.server_url_edit
    form.add_row(
        "Server URL",
        host._wrap_with_field_error("config", "server", host.server_url_edit),
    )

    host.api_key_edit = QLineEdit()
    host.api_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
    host.api_key_edit.setPlaceholderText("Paste your Immich API key")
    if hasattr(host, "_add_password_toggle"):
        host._add_password_toggle(host.api_key_edit)
    host.inputs["config"]["api_key"] = host.api_key_edit
    form.add_row(
        "API Key",
        host._wrap_with_field_error("config", "api_key", host.api_key_edit),
        "You can generate an API key in Immich under Account Settings -> API Keys.",
    )

    host._conn_test_debounce = QTimer(host)
    host._conn_test_debounce.setSingleShot(True)
    host._conn_test_debounce.setInterval(1200)
    host._conn_test_debounce.timeout.connect(host._auto_test_connection)
    host.server_url_edit.textChanged.connect(host._reset_conn_test_state)
    host.api_key_edit.textChanged.connect(host._reset_conn_test_state)
    host.server_url_edit.textChanged.connect(lambda: host._conn_test_debounce.start())
    host.api_key_edit.textChanged.connect(lambda: host._conn_test_debounce.start())

    host._add_ssl_skip_row(form, host.inputs["config"])

    host.client_timeout_spin = QSpinBox()
    host.client_timeout_spin.setRange(5, 240)
    host.client_timeout_spin.setValue(60)
    host.inputs["config"]["client_timeout_minutes"] = host.client_timeout_spin
    form.add_row(
        "Client Timeout",
        spin_with_unit_label(host.client_timeout_spin, "min"),
        "Low values may cause long uploads or archives to fail. Increase if jobs time out.",
    )

    host.btn_test_connection = QPushButton("Test Connection")
    host.btn_test_connection.clicked.connect(host.on_test_connection_clicked)
    host.btn_save_server_details = QPushButton("Save Server Details")
    host.btn_save_server_details.clicked.connect(
        lambda: host.save_server_details(show_popup=True)
    )
    conn_btn_container = QWidget()
    conn_btn_row = QHBoxLayout(conn_btn_container)
    conn_btn_row.setContentsMargins(0, 0, 0, 0)
    conn_btn_row.setSpacing(8)
    host.btn_test_connection.setSizePolicy(
        QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
    )
    host.btn_save_server_details.setSizePolicy(
        QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
    )
    conn_btn_row.addWidget(host.btn_test_connection)
    conn_btn_row.addWidget(host.btn_save_server_details)
    form.add_row("", conn_btn_container)

    card.layout.addLayout(form)
    page.addWidget(card)

    card_sec = Card("Security & Secret Management")
    sec_form = FormSection()

    host.cmb_secret_provider = QComboBox()
    host.cmb_secret_provider.addItem("OS Keyring (recommended)", "keyring")
    host.cmb_secret_provider.addItem("Local secrets file", "config")
    host.inputs["config"]["secret_provider"] = host.cmb_secret_provider
    sec_form.add_row(
        "Secret Storage",
        host.cmb_secret_provider,
        "OS Keyring uses system credential store (Keychain/KWallet/Credential Manager).",
    )

    host.lbl_secret_status = QLabel("")
    host.lbl_secret_status.setObjectName("Hint")
    sec_form.add_row("", host.lbl_secret_status)

    host.admin_api_key_edit = QLineEdit()
    host.admin_api_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
    host.admin_api_key_edit.setPlaceholderText("Optional Immich Admin API key")
    if hasattr(host, "_add_password_toggle"):
        host._add_password_toggle(host.admin_api_key_edit)
    host.inputs["config"]["admin_api_key"] = host.admin_api_key_edit
    sec_form.add_row(
        "Admin API Key",
        host.admin_api_key_edit,
        "Required for administrative operations like partner shared albums or user management.",
    )

    initial_profile = (
        host._session_profile_name() if hasattr(host, "_session_profile_name") else None
    )
    initial_secrets_path = str(default_secrets_path(initial_profile))
    host.lbl_secrets_path_hint = ElidingLabel(
        f"Local secrets path: {initial_secrets_path}",
        Qt.TextElideMode.ElideMiddle,
    )
    host.lbl_secrets_path_hint.setObjectName("Hint")
    host.lbl_secrets_path_hint.setToolTip(initial_secrets_path)
    sec_form.add_row("", host.lbl_secrets_path_hint)

    card_sec.layout.addLayout(sec_form)
    page.addWidget(card_sec)
    page.addStretch()
    config_tabs.addTab(page, "Server && Security")

    # ── Sub-tab 2: Binary & Updates ──────────────────────────
    page_bin = BasePage()
    page_bin.layout.setContentsMargins(0, 16, 0, 24)
    page_bin.layout.setSpacing(20)

    card2 = Card("Binary Management")
    binary_form = FormSection()
    host.lbl_binary_version = QLabel("Checking version…")
    host.lbl_binary_version.setObjectName("FieldLabel")
    host.lbl_binary_version.setWordWrap(True)
    binary_form.add_row("Current Version", host.lbl_binary_version)

    host.lbl_binary_path = ElidingLabel("", Qt.TextElideMode.ElideMiddle)
    host.lbl_binary_path.setObjectName("Hint")
    binary_form.add_row("Binary Path", host.lbl_binary_path)

    host.btn_check_updates = QPushButton("Check for Updates")
    host.btn_check_updates.clicked.connect(host.check_for_updates)
    binary_form.add_row("", host.btn_check_updates)
    card2.layout.addLayout(binary_form)

    manual_form = FormSection()
    host.manual_binary_edit = QLineEdit()
    host.manual_binary_edit.setPlaceholderText(
        "/usr/local/bin/immich-go  (leave empty to use managed binary)"
    )
    if hasattr(host, "_add_browse_file_action"):
        host._add_browse_file_action(
            host.manual_binary_edit, "Select immich-go Executable"
        )
    meta = load_binary_metadata()
    if meta.get("manual_path"):
        host.manual_binary_edit.setText(meta["manual_path"])
    host.binary_debounce = QTimer(host)
    host.binary_debounce.setSingleShot(True)
    host.binary_debounce.setInterval(400)
    host.binary_debounce.timeout.connect(host._on_manual_binary_changed)
    host.manual_binary_edit.textChanged.connect(
        lambda _text="": host.binary_debounce.start()
    )
    flatpak_active = is_flatpak()
    app_id = flatpak_app_id() or DEFAULT_FLATPAK_APP_ID
    manual_hint = "If set, this path is used instead of the managed binary."
    if flatpak_active:
        manual_hint += (
            " Inside Flatpak, select a binary inside Home or via Browse "
            "(system host paths like /usr/local/bin are hidden in the sandbox)."
        )
    manual_form.add_row(
        "Manual Binary Path",
        host.manual_binary_edit,
        manual_hint,
    )
    card2.layout.addLayout(manual_form)
    page_bin.addWidget(card2)

    card_app = Card("Application")
    app_form = FormSection()
    host.lbl_app_version = QLabel(_gui_version())
    host.lbl_app_version.setObjectName("FieldLabel")
    host.lbl_app_version.setWordWrap(True)
    app_form.add_row("Current Version", host.lbl_app_version)

    host.lbl_app_update_status = QLabel("Check for updates to see status.")
    host.lbl_app_update_status.setObjectName("AppUpdateStatus")
    app_form.add_row("Status", host.lbl_app_update_status)

    host.btn_check_app_updates = QPushButton("Check for Updates")
    host.btn_check_app_updates.clicked.connect(host.check_for_application_updates)
    app_form.add_row("", host.btn_check_app_updates)

    releases_hint_container = QWidget()
    releases_hint_layout = QVBoxLayout(releases_hint_container)
    releases_hint_layout.setContentsMargins(0, 0, 0, 0)
    releases_hint_layout.setSpacing(4)
    releases_hint = QLabel("Downloads from GitHub Releases.")
    releases_hint.setObjectName("Hint")
    releases_link = QLabel(
        "<a href='https://github.com/shitan198u/immich-go-gui/releases'>"
        "github.com/shitan198u/immich-go-gui/releases</a>"
    )
    releases_link.setObjectName("Hint")
    releases_link.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
    releases_link.setOpenExternalLinks(True)
    releases_hint_layout.addWidget(releases_hint)
    releases_hint_layout.addWidget(releases_link)
    if flatpak_active:
        flatpak_hint = QLabel(
            f"Flatpak sandbox active ({app_id}): Home is accessible; "
            "external/NAS drives (/mnt, /media, /run/media) use Browse (portal) "
            "or Flatseal / flatpak override, settings live under "
            f"{default_config_dir()}, and managed binaries live under "
            f"{default_binary_base_dir()}."
        )
        flatpak_hint.setObjectName("Hint")
        flatpak_hint.setWordWrap(True)
        releases_hint_layout.addWidget(flatpak_hint)
    app_form.add_row("", releases_hint_container)
    card_app.layout.addLayout(app_form)
    page_bin.addWidget(card_app)
    page_bin.addStretch()
    config_tabs.addTab(page_bin, "Binary && Updates")

    # ── Sub-tab 3: Appearance & Behavior ─────────────────────
    page_app = BasePage()
    page_app.layout.setContentsMargins(0, 16, 0, 24)
    page_app.layout.setSpacing(20)

    card3 = Card("Appearance")
    theme_form = FormSection()
    host.theme_mode_combo = QComboBox()
    host.theme_mode_combo.addItems([THEME_SYSTEM, THEME_LIGHT, THEME_DARK])
    host.theme_mode_combo.setCurrentText(host.theme_mode)
    host.theme_mode_combo.currentTextChanged.connect(host.apply_theme)
    theme_form.add_row(
        "Theme",
        host.theme_mode_combo,
        "System follows your operating system theme when supported by Qt.",
    )
    card3.layout.addLayout(theme_form)
    page_app.addWidget(card3)

    adv_card = Card("Advanced Configuration")
    adv_form = FormSection()

    host.allow_untested_check = QCheckBox("Allow untested immich-go versions")
    host.allow_untested_check.setChecked(False)
    host.inputs["config"]["allow_untested_updates"] = host.allow_untested_check
    adv_form.addRow("", host.allow_untested_check)

    adv_card.layout.addLayout(adv_form)
    adv_card.setVisible(False)
    page_app.addWidget(adv_card)
    host.adv_frames.append(adv_card)
    page_app.addStretch()
    config_tabs.addTab(page_app, "Appearance && Behavior")

    if hasattr(host, "_init_app_update_ui"):
        host._init_app_update_ui()

    return root
