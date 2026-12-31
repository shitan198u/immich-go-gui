from PySide6.QtWidgets import QWidget

from gui.tabs.common import build_simple_upload_tab


def build_upload_icloud_tab(host) -> QWidget:
    return build_simple_upload_tab(
        host,
        "upload-icloud",
        source_label="iCloud Export Path",
        source_placeholder="/path/to/icloud-export or /path/to/icloud.zip",
        buttons=(
            ("Select Folder…", host.browse_folder_upload_icloud),
            ("Select ZIP Archive…", host.browse_zip_upload_icloud),
        ),
    )
