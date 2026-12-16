from PySide6.QtWidgets import QWidget

from gui.tabs.common import (
    add_archive_destination_row,
    add_google_photos_toggles,
    add_source_path_card,
    create_tab_page,
    finalize_tab_page,
)
from gui.widgets import Card, FormSection


def build_archive_gp_tab(host) -> QWidget:
    page, lay = create_tab_page(host, "archive-gp")

    add_source_path_card(
        host,
        lay,
        "archive-gp",
        label="Takeout Source",
        placeholder=(
            "/path/to/takeout-*.zip\n"
            "/path/to/takeout-001.zip\n"
            "…or an extracted folder path"
        ),
        multiline=True,
        host_attr="archive_gp_path_edit",
        buttons=(
            ("Select ZIP Files…", host.browse_archive_gp_zips),
            ("Select Extracted Folder…", host.browse_archive_gp_folder),
        ),
    )

    card = Card("Options")
    form = FormSection()
    add_archive_destination_row(
        host, form, "archive-gp", placeholder="/organized-takeout"
    )
    add_google_photos_toggles(host, form, "archive-gp")
    card.layout.addLayout(form)
    lay.addWidget(card)

    return finalize_tab_page(host, lay, "archive-gp", page)
