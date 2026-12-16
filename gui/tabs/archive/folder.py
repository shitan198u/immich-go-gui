from PySide6.QtWidgets import QWidget

from gui.tabs.common import build_simple_archive_tab


def build_archive_folder_tab(host) -> QWidget:
    return build_simple_archive_tab(
        host,
        "archive-folder",
        source_label="Source Folder Path",
        source_placeholder="/path/to/files or /path/to/archive.zip",
        dest_placeholder="/organized-photos",
        buttons=(
            ("Select Folder…", host.browse_folder_archive),
            ("Select ZIP Archive…", host.browse_zip_archive),
        ),
    )
