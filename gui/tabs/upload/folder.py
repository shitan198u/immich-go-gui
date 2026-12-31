from PySide6.QtWidgets import QWidget

from gui.tabs.common import build_simple_upload_tab


def build_upload_folder_tab(host) -> QWidget:
    return build_simple_upload_tab(
        host,
        "upload-folder",
        source_label="Folder / ZIP to upload",
        source_placeholder="/path/to/files or /path/to/archive.zip",
        hint="Every file inside this folder will be considered. ZIP archives are also supported.",
        host_attr="source_path_edit",
        buttons=(
            ("Select Folder…", host.browse_folder_upload),
            ("Select ZIP Archive…", host.browse_zip_upload),
        ),
        into_album_placeholder="e.g. Family Archive",
    )
