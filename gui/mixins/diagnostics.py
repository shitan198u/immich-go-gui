import os
import re
import stat
from pathlib import Path

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QFileDialog, QMessageBox

from core import (
    DEFAULT_FLATPAK_APP_ID,
    TESTED_IMMICH_GO_VERSION,
    SecretStore,
    default_config_dir,
    default_config_path,
    default_metadata_path,
    default_secrets_path,
    flatpak_app_id,
    get_config_load_warning,
    is_flatpak,
    read_secrets_readonly,
)
from core.profile_manager import profile_dir
from core.run_engine import extract_secret_env_values, redact_secrets
from core.version import get_app_version as _gui_version

_URL_CREDENTIALS_RE = re.compile(
    r"((?<![A-Za-z0-9+.-])[a-zA-Z][a-zA-Z0-9+.-]{0,31}://|(?:^|(?<=[\s\"'=(<\[,;]))//)"
    r"(?:[^/\s:?#@]+(?::[^/\s?#@]*)?|:[^/\s?#@]+)@"
)
_SECRET_KEY_TOKENS = ("api", "secret", "password", "token", "key")


def _strip_url_credentials(text: str) -> str:
    """Replace embedded URL userinfo credentials with ``***REDACTED***@``."""
    if "@" not in text or "//" not in text:
        return text
    return _URL_CREDENTIALS_RE.sub(r"\1***REDACTED***@", text)


def _redact_diagnostics_toml(text: str) -> str:
    """Return TOML text with secret-like values and URL credentials redacted."""
    import tomllib

    try:
        data = tomllib.loads(text)
    except Exception:
        return "# [unparseable config omitted]\n"

    def _redact_value(value):
        if isinstance(value, dict):
            for key, item in list(value.items()):
                key_l = str(key).lower()
                if any(s in key_l for s in _SECRET_KEY_TOKENS):
                    value[key] = "***REDACTED***"
                else:
                    value[key] = _redact_value(item)
            return value
        if isinstance(value, list):
            return [_redact_value(item) for item in value]
        if isinstance(value, str):
            return _strip_url_credentials(value)
        return value

    _redact_value(data)

    try:
        import tomli_w

        return tomli_w.dumps(data)
    except Exception:
        return "# [config redaction failed]\n"


class DiagnosticsMixin:
    def open_config_folder(self):
        cfg_dir = profile_dir(self._session_profile_name())
        cfg_dir.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(cfg_dir)))

    def open_log_folder(self):
        log_dir = default_config_dir() / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(log_dir)))

    def open_monitor_log_folder(self):
        cfg = getattr(self, "monitor_config", None)
        custom = (getattr(cfg, "log_dir", "") or "") if cfg is not None else ""
        log_dir = (
            Path(custom)
            if custom
            else profile_dir(self._session_profile_name()) / "logs"
        )
        try:
            log_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        except OSError as exc:
            QMessageBox.warning(
                self,
                "Cannot Open Folder",
                f"Could not create monitor log directory:\n{log_dir}\n\n{exc}",
            )
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(log_dir)))

    def export_diagnostics(self):
        from core.profile_manager import global_profiles_path

        default_name = f"immich-go-diagnostics-{_gui_version()}.zip"
        dest, _ = QFileDialog.getSaveFileName(
            self,
            "Export Diagnostics",
            default_name,
            "Zip Archives (*.zip)",
        )
        if not dest:
            return
        if not dest.endswith(".zip"):
            dest += ".zip"

        profile_name = self._session_profile_name()
        cfg_dir = default_config_dir()
        log_dir = cfg_dir / "logs"
        meta_path = default_metadata_path()

        try:
            import zipfile

            with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                summary = [
                    f"gui_version={_gui_version()}",
                    f"cli_target_version={TESTED_IMMICH_GO_VERSION}",
                ]
                if is_flatpak():
                    summary.append("flatpak=true")
                    summary.append(
                        f"flatpak_id={flatpak_app_id() or DEFAULT_FLATPAK_APP_ID}"
                    )
                warning = get_config_load_warning()
                if warning:
                    summary.append(f"config_load_warning={warning}")
                zf.writestr("summary.txt", "\n".join(summary) + "\n")

                cfg_path = default_config_path(profile_name)
                if cfg_path.is_file():
                    zf.writestr(
                        "config.toml",
                        _redact_diagnostics_toml(cfg_path.read_text(encoding="utf-8")),
                    )

                def _read_regular_no_follow(path: Path) -> bytes | None:
                    try:
                        lst = os.lstat(path)
                    except OSError:
                        return None
                    if not stat.S_ISREG(lst.st_mode):
                        return None
                    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                    try:
                        fd = os.open(path, flags)
                    except OSError:
                        return None
                    try:
                        st = os.fstat(fd)
                        if not stat.S_ISREG(st.st_mode) or (
                            st.st_ino != lst.st_ino or st.st_dev != lst.st_dev
                        ):
                            return None
                        with os.fdopen(fd, "rb", closefd=False) as fh:
                            return fh.read()
                    except OSError:
                        return None
                    finally:
                        os.close(fd)

                profiles_path = global_profiles_path()
                profiles_bytes = _read_regular_no_follow(profiles_path)
                if profiles_bytes is not None:
                    zf.writestr("profiles.toml", profiles_bytes)

                meta_bytes = _read_regular_no_follow(meta_path)
                if meta_bytes is not None:
                    zf.writestr("binary_metadata.json", meta_bytes)

                log_file = log_dir / "immich-go-gui.log"
                log_bytes = _read_regular_no_follow(log_file)
                if log_bytes is not None:
                    tail = log_bytes.decode("utf-8", errors="replace")
                    secret_values = extract_secret_env_values(dict(os.environ))
                    for sec_key in ("api_key", "admin_api_key"):
                        try:
                            val = SecretStore.get_secret(profile_name, sec_key)
                            if val:
                                secret_values.append(val)
                        except Exception:
                            pass
                    try:
                        file_secrets = read_secrets_readonly(
                            default_secrets_path(profile_name)
                        )
                        for val in file_secrets.values():
                            if isinstance(val, str) and val:
                                secret_values.append(val)
                    except Exception:
                        pass
                    # Redact full log BEFORE truncating so secrets spanning the
                    # tail boundary cannot leave an unredacted suffix behind.
                    tail = _strip_url_credentials(redact_secrets(tail, secret_values))
                    if len(tail) > 200_000:
                        tail = tail[-200_000:]
                    zf.writestr("log_tail.txt", tail)

            QMessageBox.information(
                self,
                "Diagnostics Exported",
                f"Diagnostics package saved to:\n{dest}",
            )
        except OSError as exc:
            QMessageBox.critical(
                self,
                "Export Failed",
                f"Could not write diagnostics package:\n{exc}",
            )
