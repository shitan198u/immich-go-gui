from PySide6.QtWidgets import QWidget

from gui.tabs.common import (
    add_archive_destination_row,
    add_immich_filter_rows,
    add_readonly_server_card,
    create_tab_page,
    finalize_tab_page,
)
from gui.widgets import Card, FormSection


def build_archive_immich_tab(host) -> QWidget:
    page, lay = create_tab_page(host, "archive-immich")

    add_readonly_server_card(
        host,
        lay,
        "archive-immich",
        card_title="Source Server",
        field_label="Source Immich Server URL",
        hint="Archive source server is configured in the Configuration tab.",
    )

    card = Card("Options")
    form = FormSection()
    add_archive_destination_row(
        host, form, "archive-immich", placeholder="/backup/photos"
    )
    add_immich_filter_rows(host, form, "archive-immich", albums_label="Specific Albums")

    card.layout.addLayout(form)
    lay.addWidget(card)

    return finalize_tab_page(host, lay, "archive-immich", page)
