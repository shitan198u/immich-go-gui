from PySide6.QtWidgets import QWidget

from gui.tabs.common import (
    add_google_photos_toggles,
    add_source_path_card,
    add_stack_combos,
    create_tab_page,
    finalize_tab_page,
)
from gui.widgets import Card, FormSection


def build_upload_gp_tab(host) -> QWidget:
    page, lay = create_tab_page(host, "upload-gp")

    add_source_path_card(
        host,
        lay,
        "upload-gp",
        label="Takeout Source",
        placeholder=(
            "/path/to/takeout-*.zip\n"
            "/path/to/takeout-001.zip\n"
            "/path/to/takeout-002.zip\n"
            "…or an extracted folder path"
        ),
        hint="Paste multiple ZIP paths (one per line) or a glob pattern like takeout-*.zip",
        multiline=True,
        host_attr="gp_path_edit",
        buttons=(
            ("Select ZIP Files…", host.browse_takeout_zips),
            ("Select Extracted Folder…", host.browse_takeout_folder),
        ),
    )

    card = Card("Options")
    form = FormSection()
    add_google_photos_toggles(host, form, "upload-gp")
    add_stack_combos(host, form, "upload-gp", include_raw=False)
    card.layout.addLayout(form)
    lay.addWidget(card)

    return finalize_tab_page(host, lay, "upload-gp", page)
