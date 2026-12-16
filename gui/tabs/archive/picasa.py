from PySide6.QtWidgets import QWidget

from gui.tabs.common import build_simple_archive_tab


def build_archive_picasa_tab(host) -> QWidget:
    return build_simple_archive_tab(
        host,
        "archive-picasa",
        source_label="Picasa Collection Path",
        source_placeholder="/path/to/picasa-photos or /path/to/picasa.zip",
        dest_placeholder="/organized-picasa",
        buttons=(
            ("Select Folder…", host.browse_folder_archive_picasa),
            ("Select ZIP Archive…", host.browse_zip_archive_picasa),
        ),
    )
