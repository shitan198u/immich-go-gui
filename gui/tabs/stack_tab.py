from PySide6.QtWidgets import QWidget

from gui.tabs.common import add_readonly_server_card, add_stack_combos
from gui.widgets import BasePage, Card, FormSection


def build_stack_tab(host) -> QWidget:
    page = BasePage()
    host.inputs["stack"] = {}

    add_readonly_server_card(
        host,
        page.layout,
        "stack",
        card_title="Target Server",
        field_label="Immich Server URL",
        hint="Update in Configuration tab.",
    )

    card = Card("Options")
    form = FormSection()
    add_stack_combos(
        host,
        form,
        "stack",
        labels=("Manage Bursts", "Manage RAW+JPEG", "Manage HEIC+JPEG"),
    )
    card.layout.addLayout(form)
    page.addWidget(card)

    page.addWidget(host._build_advanced_flags_card("stack"))
    page.addStretch()
    return page
