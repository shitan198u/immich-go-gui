from typing import Literal

from PySide6.QtWidgets import QFileDialog


class BrowseDialogsMixin:
    def _set_input_path(self, tab_key: str, field_key: str, value: str) -> None:
        widget = self.inputs[tab_key][field_key]
        if hasattr(widget, "setPlainText"):
            widget.setPlainText(value)
        else:
            widget.setText(value)

    def _pick_existing_directory(self, title: str) -> str | None:
        folder = QFileDialog.getExistingDirectory(
            self, title, "", QFileDialog.Option.ShowDirsOnly
        )
        return folder or None

    def _pick_open_file(
        self, title: str, filter_str: str = "ZIP archives (*.zip *.ZIP);;All Files (*)"
    ) -> str | None:
        file_path, _ = QFileDialog.getOpenFileName(
            self, title, "", filter_str, options=QFileDialog.Option(0)
        )
        return file_path or None

    def _pick_open_files(
        self, title: str, filter_str: str = "ZIP archives (*.zip *.ZIP);;All Files (*)"
    ) -> list[str] | None:
        files, _ = QFileDialog.getOpenFileNames(
            self, title, "", filter_str, options=QFileDialog.Option(0)
        )
        return files or None

    def _browse_path(
        self,
        tab_key: str,
        mode: Literal["dir", "file", "files"],
        title: str,
    ) -> None:
        if mode == "dir":
            value = self._pick_existing_directory(title)
        elif mode == "file":
            value = self._pick_open_file(title)
        else:
            files = self._pick_open_files(title)
            value = "\n".join(files) if files else None
        if value:
            self._set_input_path(tab_key, "path", value)

    def browse_folder_upload(self) -> None:
        self._browse_path("upload-folder", "dir", "Select Folder")

    def browse_zip_upload(self) -> None:
        self._browse_path("upload-folder", "file", "Select ZIP Archive")

    def browse_takeout_zips(self) -> None:
        self._browse_path("upload-gp", "files", "Select Takeout ZIP parts")

    def browse_takeout_folder(self) -> None:
        self._browse_path("upload-gp", "dir", "Select Extracted Folder")

    def browse_folder_archive(self) -> None:
        self._browse_path("archive-folder", "dir", "Select Folder")

    def browse_zip_archive(self) -> None:
        self._browse_path("archive-folder", "file", "Select ZIP Archive")

    def browse_folder_upload_icloud(self) -> None:
        self._browse_path("upload-icloud", "dir", "Select iCloud Export Folder")

    def browse_zip_upload_icloud(self) -> None:
        self._browse_path("upload-icloud", "file", "Select iCloud ZIP Archive")

    def browse_folder_upload_picasa(self) -> None:
        self._browse_path("upload-picasa", "dir", "Select Picasa Folder")

    def browse_zip_upload_picasa(self) -> None:
        self._browse_path("upload-picasa", "file", "Select Picasa ZIP Archive")

    def browse_archive_gp_zips(self) -> None:
        self._browse_path("archive-gp", "files", "Select Takeout ZIP parts")

    def browse_archive_gp_folder(self) -> None:
        self._browse_path("archive-gp", "dir", "Select Extracted Folder")

    def browse_folder_archive_icloud(self) -> None:
        self._browse_path("archive-icloud", "dir", "Select iCloud Export Folder")

    def browse_zip_archive_icloud(self) -> None:
        self._browse_path("archive-icloud", "file", "Select iCloud ZIP Archive")

    def browse_folder_archive_picasa(self) -> None:
        self._browse_path("archive-picasa", "dir", "Select Picasa Folder")

    def browse_zip_archive_picasa(self) -> None:
        self._browse_path("archive-picasa", "file", "Select Picasa ZIP Archive")
