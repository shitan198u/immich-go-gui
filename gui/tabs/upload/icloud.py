from PySide6.QtWidgets import QWidget

from gui.tabs.common import (
    add_source_path_card,
    add_stack_combos,
    create_tab_page,
    finalize_tab_page,
)
from gui.widgets import Card, FormSection


def build_upload_icloud_tab(host) -> QWidget:
    page, lay = create_tab_page(host, "upload-icloud")

    add_source_path_card(
        host,
        lay,
        "upload-icloud",
        label="iCloud Export Path",
        placeholder="/path/to/icloud-export or /path/to/icloud.zip",
        buttons=(
            ("Select Folder…", host.browse_folder_upload_icloud),
            ("Select ZIP Archive…", host.browse_zip_upload_icloud),
        ),
    )

    card = Card("Options")
    form = FormSection()
    add_stack_combos(host, form, "upload-icloud")
    card.layout.addLayout(form)
    lay.addWidget(card)

    return finalize_tab_page(host, lay, "upload-icloud", page)
