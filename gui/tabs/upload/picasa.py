from PySide6.QtWidgets import QWidget

from gui.tabs.common import build_simple_upload_tab


def build_upload_picasa_tab(host) -> QWidget:
    return build_simple_upload_tab(
        host,
        "upload-picasa",
        source_label="Picasa Collection Path",
        source_placeholder="/path/to/picasa-photos or /path/to/picasa.zip",
        buttons=(
            ("Select Folder…", host.browse_folder_upload_picasa),
            ("Select ZIP Archive…", host.browse_zip_upload_picasa),
        ),
        into_album_placeholder="e.g. Picasa Archive",
    )
