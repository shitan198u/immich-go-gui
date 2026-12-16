from PySide6.QtWidgets import QLineEdit, QWidget

from gui.tabs.common import add_stack_combos
from gui.widgets import BasePage, Card, FormSection


def build_stack_tab(host) -> QWidget:
    page = BasePage()
    host.inputs["stack"] = {}

    card = Card("Target Server")
    form = FormSection()

    t_server = QLineEdit()
    t_server.setEnabled(False)
    t_server.setText("Not Configured")
    host.inputs["stack"]["target-server"] = t_server
    form.add_row("Immich Server URL", t_server, "Update in Configuration tab.")

    card.layout.addLayout(form)
    page.addWidget(card)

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
