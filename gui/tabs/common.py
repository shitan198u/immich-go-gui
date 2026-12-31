"""Shared builder helpers for upload, archive, and stack tabs."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from core.flag_registry import REGISTRY
from gui.widgets import (
    BasePage,
    Card,
    DroppableLineEdit,
    DroppablePlainTextEdit,
    FormSection,
)

_OPTION_TOOLTIPS: dict[str, dict[str, str]] = {
    "folder-album": {
        "NONE": "Do not create albums from folder names.",
        "FOLDER": "Use the immediate parent folder name as the album name.",
        "PATH": "Use the full relative folder path as the album name.",
    },
    "manage-burst": {
        "NoStack": "Upload all burst photos as separate assets.",
        "Stack": "Group burst photos into an Immich stack.",
        "StackKeepRaw": "Stack burst photos and discard non-RAW frames when RAW exists.",
        "StackKeepJPEG": "Stack burst photos and discard non-JPEG frames when JPEG exists.",
    },
    "manage-raw-jpeg": {
        "NoStack": "Keep RAW and JPEG files separate.",
        "KeepRaw": "Upload only the RAW file when a pair exists.",
        "KeepJPG": "Upload only the JPEG file when a pair exists.",
        "StackCoverRaw": "Stack RAW+JPEG pairs with RAW as the cover.",
        "StackCoverJPG": "Stack RAW+JPEG pairs with JPEG as the cover.",
    },
    "manage-heic-jpeg": {
        "NoStack": "Keep HEIC and JPEG files separate.",
        "KeepHeic": "Upload only the HEIC file when a pair exists.",
        "KeepJPG": "Upload only the JPEG file when a pair exists.",
        "StackCoverHeic": "Stack HEIC+JPEG pairs with HEIC as the cover.",
        "StackCoverJPG": "Stack HEIC+JPEG pairs with JPEG as the cover.",
    },
}


def create_tab_page(host, tab_key: str) -> tuple[BasePage, QVBoxLayout]:
    """Create a scrollable tab root widget, layout, and inputs dict entry."""
    page = BasePage()
    page.layout.setContentsMargins(0, 16, 0, 24)
    page.layout.setSpacing(20)
    host.inputs[tab_key] = {}
    return page, page.layout


def add_source_path_card(
    host,
    lay: QVBoxLayout,
    tab_key: str,
    *,
    label: str,
    placeholder: str,
    buttons: tuple[tuple[str, object], ...],
    hint: str | None = None,
    multiline: bool = False,
    host_attr: str | None = None,
) -> Card:
    """Build the Source Configuration card with droppable input, buttons, and error label."""
    card = Card("Source Configuration", required=True)
    form = FormSection()

    if multiline:
        edit = DroppablePlainTextEdit()
        edit.setMaximumHeight(100)
    else:
        edit = DroppableLineEdit()
    edit.setPlaceholderText(placeholder)
    host.inputs[tab_key]["path"] = edit
    if host_attr:
        setattr(host, host_attr, edit)

    btn_box = QHBoxLayout()
    btn_box.setContentsMargins(0, 4, 0, 0)
    btn_box.setSpacing(10)
    for btn_text, slot in buttons:
        btn = QPushButton(btn_text)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.clicked.connect(slot)
        btn_box.addWidget(btn)
    btn_box.addStretch()

    container = QWidget()
    c_layout = QVBoxLayout(container)
    c_layout.setContentsMargins(0, 0, 0, 0)
    c_layout.setSpacing(6)
    c_layout.addWidget(edit)
    c_layout.addLayout(btn_box)
    err_lbl = host._make_field_error_label()
    c_layout.addWidget(err_lbl)
    host._register_field_error_label(tab_key, "path", err_lbl)
    host._bind_field_error_clear(tab_key, "path", edit)

    if hint is not None:
        form.add_row(label, container, hint)
    else:
        form.add_row(label, container)

    card.layout.addLayout(form)
    lay.addWidget(card)
    return card


def add_google_photos_toggles(host, form: FormSection, tab_key: str) -> None:
    """Add Partner, Albums, and Archived checkboxes shared by Takeout tabs."""
    for key, text in (
        ("include-partner", "Include Partner Photos"),
        ("sync-albums", "Sync Google Albums"),
        ("include-archived", "Include Archived Photos"),
    ):
        chk = QCheckBox(text)
        chk.setChecked(True)
        host.inputs[tab_key][key] = chk
        form.addRow("", chk)


def add_album_options(
    host, form: FormSection, tab_key: str, *, into_album_placeholder: str
) -> None:
    """Add folder-as-album and into-album rows using options from flags.toml."""
    options = _flag_options(tab_key, "folder-album")
    c_album = QComboBox()
    c_album.addItems(options)
    _apply_combo_option_tooltips(c_album, _OPTION_TOOLTIPS.get("folder-album", {}))
    host.inputs[tab_key]["folder-album"] = c_album
    form.add_row(
        "Album Organization",
        c_album,
        "NONE: no albums  •  FOLDER: parent folder name  •  PATH: full relative path",
    )

    t_album = QLineEdit()
    t_album.setPlaceholderText(into_album_placeholder)
    host.inputs[tab_key]["into-album"] = t_album
    form.add_row("Put all into Album", t_album)


def add_stack_combos(
    host,
    form: FormSection,
    tab_key: str,
    *,
    include_raw: bool = True,
    labels: tuple[str, str, str] = (
        "Burst Photos",
        "RAW + JPEG Pairs",
        "HEIC + JPEG Pairs",
    ),
) -> None:
    """Add burst, RAW+JPEG, and HEIC+JPEG combo boxes from the flag registry."""
    specs: list[tuple[str, str]] = [("manage-burst", labels[0])]
    if include_raw:
        specs.append(("manage-raw-jpeg", labels[1]))
    specs.append(("manage-heic-jpeg", labels[2]))
    for key, label in specs:
        combo = QComboBox()
        combo.addItems(_flag_options(tab_key, key))
        _apply_combo_option_tooltips(combo, _OPTION_TOOLTIPS.get(key, {}))
        host.inputs[tab_key][key] = combo
        form.add_row(label, combo)


def add_archive_destination_row(
    host, form: FormSection, tab_key: str, *, placeholder: str
) -> None:
    """Add the Destination Folder row shared by all archive tabs."""
    t_write = DroppableLineEdit()
    t_write.setPlaceholderText(placeholder)
    host.inputs[tab_key]["write-to"] = t_write
    host._add_browse_action(t_write, "Select Archive Destination")
    form.add_row(
        "Destination Folder",
        host._wrap_with_field_error(tab_key, "write-to", t_write),
    )


def add_readonly_server_card(
    host,
    lay: QVBoxLayout,
    tab_key: str,
    *,
    card_title: str,
    field_label: str,
    hint: str,
) -> Card:
    """Build a read-only server URL card backed by Configuration tab settings."""
    card = Card(card_title)
    form = FormSection()
    t_server = QLineEdit()
    t_server.setEnabled(False)
    t_server.setText("Not Configured")
    host.inputs[tab_key]["target-server"] = t_server
    form.add_row(field_label, t_server, hint)
    card.layout.addLayout(form)
    lay.addWidget(card)
    return card


def add_immich_filter_rows(
    host, form: FormSection, tab_key: str, *, albums_label: str
) -> None:
    """Add date range and album filter rows shared by Immich source tabs."""
    d_range = QLineEdit()
    d_range.setPlaceholderText("2023-01-01,2023-12-31")
    host.inputs[tab_key]["from-date-range"] = d_range
    form.add_row(
        "Date Range Filter",
        host._wrap_with_field_error(tab_key, "from-date-range", d_range),
    )

    t_albums = QLineEdit()
    t_albums.setPlaceholderText("Family, Travel")
    host.inputs[tab_key]["from-albums"] = t_albums
    form.add_row(albums_label, t_albums)


def finalize_tab_page(host, lay: QVBoxLayout, tab_key: str, page: QWidget) -> QWidget:
    """Append the tab's Advanced Flags card and trailing stretch."""
    lay.addWidget(host._build_advanced_flags_card(tab_key))
    lay.addStretch()
    return page


def build_simple_upload_tab(
    host,
    tab_key: str,
    *,
    source_label: str,
    source_placeholder: str,
    buttons: tuple[tuple[str, object], ...],
    hint: str | None = None,
    host_attr: str | None = None,
    into_album_placeholder: str | None = None,
) -> QWidget:
    """Build a standard upload tab (Source Configuration + optional album + stack options)."""
    page, lay = create_tab_page(host, tab_key)
    add_source_path_card(
        host,
        lay,
        tab_key,
        label=source_label,
        placeholder=source_placeholder,
        hint=hint,
        host_attr=host_attr,
        buttons=buttons,
    )
    card = Card("Options")
    form = FormSection()
    if into_album_placeholder is not None:
        add_album_options(
            host, form, tab_key, into_album_placeholder=into_album_placeholder
        )
    add_stack_combos(host, form, tab_key)
    card.layout.addLayout(form)
    lay.addWidget(card)
    return finalize_tab_page(host, lay, tab_key, page)


def build_simple_archive_tab(
    host,
    tab_key: str,
    *,
    source_label: str,
    source_placeholder: str,
    dest_placeholder: str,
    buttons: tuple[tuple[str, object], ...],
) -> QWidget:
    """Build a standard archive tab (Source Configuration + Destination Options)."""
    page, lay = create_tab_page(host, tab_key)
    add_source_path_card(
        host,
        lay,
        tab_key,
        label=source_label,
        placeholder=source_placeholder,
        buttons=buttons,
    )
    card = Card("Options")
    form = FormSection()
    add_archive_destination_row(host, form, tab_key, placeholder=dest_placeholder)
    card.layout.addLayout(form)
    lay.addWidget(card)
    return finalize_tab_page(host, lay, tab_key, page)


def _apply_combo_option_tooltips(combo: QComboBox, tips: dict[str, str]) -> None:
    for idx in range(combo.count()):
        tip = tips.get(combo.itemText(idx))
        if tip:
            combo.setItemData(idx, tip, Qt.ItemDataRole.ToolTipRole)


def _flag_options(tab_key: str, flag_key: str) -> list[str]:
    for flag_def in REGISTRY.flags.get(tab_key, ()):
        if flag_def.key == flag_key and flag_def.options:
            return list(flag_def.options)
    raise KeyError(f"No options defined in core/flags.toml for {tab_key}.{flag_key}")
