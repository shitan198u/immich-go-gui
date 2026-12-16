from PySide6.QtWidgets import QLineEdit, QWidget

from gui.tabs.common import (
    add_archive_destination_row,
    create_tab_page,
    finalize_tab_page,
)
from gui.widgets import Card, FormSection


def build_archive_immich_tab(host) -> QWidget:
    page, lay = create_tab_page(host, "archive-immich")

    card = Card("Source Server")
    form = FormSection()

    t_server = QLineEdit()
    t_server.setEnabled(False)
    t_server.setText("Not Configured")
    host.inputs["archive-immich"]["target-server"] = t_server
    form.add_row(
        "Source Immich Server URL",
        t_server,
        "Archive source server is configured in the Configuration tab.",
    )

    card.layout.addLayout(form)
    lay.addWidget(card)

    card = Card("Options")
    form = FormSection()
    add_archive_destination_row(
        host, form, "archive-immich", placeholder="/backup/photos"
    )

    d_range = QLineEdit()
    d_range.setPlaceholderText("2023-01-01,2023-12-31")
    host.inputs["archive-immich"]["from-date-range"] = d_range
    form.add_row(
        "Date Range Filter",
        host._wrap_with_field_error("archive-immich", "from-date-range", d_range),
    )

    t_albums = QLineEdit()
    t_albums.setPlaceholderText("Family, Travel")
    host.inputs["archive-immich"]["from-albums"] = t_albums
    form.add_row("Specific Albums", t_albums)

    card.layout.addLayout(form)
    lay.addWidget(card)

    return finalize_tab_page(host, lay, "archive-immich", page)
