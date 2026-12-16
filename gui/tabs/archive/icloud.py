from PySide6.QtWidgets import QWidget

from gui.tabs.common import build_simple_archive_tab


def build_archive_icloud_tab(host) -> QWidget:
    return build_simple_archive_tab(
        host,
        "archive-icloud",
        source_label="iCloud Export Path",
        source_placeholder="/path/to/icloud-export or /path/to/icloud.zip",
        dest_placeholder="/organized-icloud",
        buttons=(
            ("Select Folder…", host.browse_folder_archive_icloud),
            ("Select ZIP Archive…", host.browse_zip_archive_icloud),
        ),
    )
