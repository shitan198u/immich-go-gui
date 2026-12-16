from PySide6.QtWidgets import QWidget

from gui.tabs.common import (
    add_album_options,
    add_source_path_card,
    add_stack_combos,
    create_tab_page,
    finalize_tab_page,
)
from gui.widgets import Card, FormSection


def build_upload_folder_tab(host) -> QWidget:
    page, lay = create_tab_page(host, "upload-folder")

    add_source_path_card(
        host,
        lay,
        "upload-folder",
        label="Folder / ZIP to upload",
        placeholder="/path/to/files or /path/to/archive.zip",
        hint="Every file inside this folder will be considered. ZIP archives are also supported.",
        host_attr="source_path_edit",
        buttons=(
            ("Select Folder…", host.browse_folder_upload),
            ("Select ZIP Archive…", host.browse_zip_upload),
        ),
    )

    card = Card("Options")
    form = FormSection()
    add_album_options(
        host, form, "upload-folder", into_album_placeholder="e.g. Family Archive"
    )
    add_stack_combos(host, form, "upload-folder")
    card.layout.addLayout(form)
    lay.addWidget(card)

    return finalize_tab_page(host, lay, "upload-folder", page)
