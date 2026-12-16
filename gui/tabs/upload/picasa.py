from PySide6.QtWidgets import QWidget

from gui.tabs.common import (
    add_album_options,
    add_source_path_card,
    add_stack_combos,
    create_tab_page,
    finalize_tab_page,
)
from gui.widgets import Card, FormSection


def build_upload_picasa_tab(host) -> QWidget:
    page, lay = create_tab_page(host, "upload-picasa")

    add_source_path_card(
        host,
        lay,
        "upload-picasa",
        label="Picasa Collection Path",
        placeholder="/path/to/picasa-photos or /path/to/picasa.zip",
        buttons=(
            ("Select Folder…", host.browse_folder_upload_picasa),
            ("Select ZIP Archive…", host.browse_zip_upload_picasa),
        ),
    )

    card = Card("Options")
    form = FormSection()
    add_album_options(
        host, form, "upload-picasa", into_album_placeholder="e.g. Picasa Archive"
    )
    add_stack_combos(host, form, "upload-picasa")
    card.layout.addLayout(form)
    lay.addWidget(card)

    return finalize_tab_page(host, lay, "upload-picasa", page)
