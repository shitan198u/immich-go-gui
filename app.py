# nuitka-project: --assume-yes-for-downloads
# nuitka-project: --enable-plugin=pyside6
# nuitka-project: --include-package=core
# nuitka-project: --include-package=gui
# nuitka-project: --include-data-files=immich-go-gui.png=immich-go-gui.png
# nuitka-project: --include-data-files=core/flags.toml=core/flags.toml
# nuitka-project: --include-data-dir=assets=assets
# nuitka-project: --include-data-dir=core/fixtures=core/fixtures

# nuitka-project-if: {OS} == "Windows":
#   nuitka-project: --standalone
#   nuitka-project: --windows-console-mode=disable
#   nuitka-project: --windows-icon-from-ico=immich-go-gui.ico
#   nuitka-project: --include-data-files=immich-go-gui.ico=immich-go-gui.ico
#   nuitka-project: --company-name="shitan198u"
#   nuitka-project: --product-name="Immich-Go GUI"
#   nuitka-project: --file-description="Immich-Go Graphical User Interface"
#   nuitka-project: --copyright="Copyright (C) 2026 shitan198u"

# nuitka-project-if: {OS} == "Darwin":
#   nuitka-project: --macos-create-app-bundle
#   nuitka-project: --macos-app-icon=immich-go-gui.icns
#   nuitka-project: --company-name="shitan198u"
#   nuitka-project: --product-name="Immich-Go GUI"
#   nuitka-project: --copyright="Copyright (C) 2026 shitan198u"

# nuitka-project-if: {OS} == "Linux":
#   nuitka-project: --standalone

from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from core import default_config_dir
from core.command_builder import build_plan_from_state

if TYPE_CHECKING:
    from PySide6.QtWidgets import QApplication

    from gui import ImmichGoGUI


def __getattr__(name: str):
    if name == "QTimer":
        from PySide6.QtCore import QTimer

        globals()["QTimer"] = QTimer
        return QTimer
    if name == "ImmichGoGUI":
        from gui import ImmichGoGUI

        globals()["ImmichGoGUI"] = ImmichGoGUI
        return ImmichGoGUI
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _install_exception_hook(log: logging.Logger | None = None) -> None:
    """
    Install a global handler for uncaught exceptions.

    The handler logs unexpected exceptions, schedules an error dialog when a Qt application is running, and preserves the previous exception hook behavior. Keyboard interrupts are forwarded without displaying the dialog.

    Parameters:
        log: Logger used to record uncaught exceptions. The application logger is used when omitted.
    """
    logger = log or logging.getLogger("immich_go_gui")
    default_hook = sys.excepthook

    def _hook(exc_type, exc_value, exc_tb):
        if exc_type is KeyboardInterrupt:
            default_hook(exc_type, exc_value, exc_tb)
            return
        logger.critical(
            "Unhandled exception",
            exc_info=(exc_type, exc_value, exc_tb),
        )
        try:
            qtimer_cls = globals().get("QTimer")
            if qtimer_cls is None:
                from PySide6.QtCore import QTimer as qtimer_cls
            from PySide6.QtWidgets import QApplication, QMessageBox

            if QApplication.instance() is not None:

                def _show_dialog():
                    QMessageBox.critical(
                        None,
                        "Unexpected Error",
                        "An unexpected error occurred.\n\nSee the log file for details.",
                    )

                qtimer_cls.singleShot(0, _show_dialog)
        except Exception:
            pass
        default_hook(exc_type, exc_value, exc_tb)

    sys.excepthook = _hook


def run_self_test() -> int:
    """
    Run diagnostics for the flag registry, command plan builder, and configuration directory.

    Returns:
        int: `0` if all diagnostics pass, `1` if any diagnostic fails.
    """
    try:
        from core.flag_registry import REGISTRY

        if not REGISTRY.tabs:
            print("self-test: flag registry empty", file=sys.stderr)
            return 1

        plan = build_plan_from_state(
            tab_key="upload-folder",
            config_state={
                "server": "http://localhost:2283",
                "api_key": "test-key",
                "skip-ssl": False,
            },
            tab_state={"path": "/tmp"},
            binary_path="./immich-go",
            dry_run=True,
        )
        if plan.errors:
            print(f"self-test: plan errors: {plan.errors}", file=sys.stderr)
            return 1

        cfg_dir = default_config_dir()
        cfg_dir.mkdir(parents=True, exist_ok=True)
        probe = cfg_dir / ".self-test-write"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        print("self-test: ok")
        return 0
    except Exception as exc:
        print(f"self-test failed: {exc}", file=sys.stderr)
        return 1


def _get_macos_terminal_window_ids() -> set[int]:
    """Return open Terminal.app window IDs on macOS without launching Terminal."""
    if sys.platform != "darwin":
        return set()
    import subprocess

    try:
        running = subprocess.run(
            [
                "osascript",
                "-e",
                'tell application "System Events" to (name of processes) contains "Terminal"',
            ],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if running.returncode != 0 or running.stdout.strip().lower() != "true":
            return set()

        ids_proc = subprocess.run(
            [
                "osascript",
                "-e",
                'tell application "Terminal" to get id of every window',
            ],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if ids_proc.returncode != 0:
            return set()
        return {
            int(part.strip())
            for part in ids_proc.stdout.split(",")
            if part.strip().isdigit()
        }
    except Exception:
        return set()


def _close_macos_terminal_windows(window_ids: set[int]) -> None:
    """Close only specific Terminal.app windows opened during smoke testing."""
    if sys.platform != "darwin" or not window_ids:
        return
    import subprocess

    for win_id in sorted(window_ids):
        try:
            subprocess.run(
                [
                    "osascript",
                    "-e",
                    "on run argv",
                    "-e",
                    'tell application "Terminal" to close (every window whose id is ((item 1 of argv) as integer))',
                    "-e",
                    "end run",
                    str(win_id),
                ],
                capture_output=True,
                timeout=5,
                check=False,
            )
        except Exception:
            pass


def run_terminal_smoke_test(timeout_seconds: float = 30.0) -> int:
    """
    Run smoke diagnostics: verify Qt application initialization and that
    launch_external_terminal successfully spawns the OS-native terminal
    and executes a non-destructive test command.

    Parameters:
        timeout_seconds: Maximum time to wait for the sentinel command to execute.

    Returns:
        int: `0` on success, `1` on failure.
    """
    import os
    import shutil
    import tempfile
    import time

    temp_dir: Path | None = None
    lock_path: Path | None = None
    result_pid: int | None = None
    before_terminal_windows: set[int] = set()

    try:
        from PySide6.QtWidgets import QApplication

        # 1. Initialize Qt (verifies PySide6 shared libraries & plugins load in standalone bundle)
        app = QApplication.instance()
        if app is None:
            if (
                sys.platform.startswith("linux")
                and not os.environ.get("DISPLAY")
                and not os.environ.get("WAYLAND_DISPLAY")
            ):
                os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
            app = QApplication(sys.argv)

        from core.process_tracker import create_lock, release_lock
        from core.terminal_launcher import launch_external_terminal

        temp_dir = Path(tempfile.mkdtemp(prefix="immich-smoke-"))
        sentinel_file = temp_dir / "sentinel.txt"
        # 2. Write a cross-platform helper script that writes the sentinel token
        token = f"SMOKE_SUCCESS_{int(time.time())}"
        if sys.platform.startswith("win"):
            helper = temp_dir / "helper.bat"
            helper.write_text(f'@echo {token}>"{sentinel_file}"\r\n', encoding="utf-8")
        else:
            helper = temp_dir / "helper.sh"
            helper.write_text(
                f'#!/bin/sh\necho "{token}" > "{sentinel_file}"\n', encoding="utf-8"
            )
            helper.chmod(0o755)

        lock_path = create_lock(
            tab_key="smoke-test",
            command_summary="smoke-test-terminal",
            binary_path=str(helper),
        )

        if sys.platform == "darwin":
            before_terminal_windows = _get_macos_terminal_window_ids()

        # 3. Preserve OS env (Windows cmd.exe needs SYSTEMROOT/PATH) and enable headless mode
        launch_env = os.environ.copy()
        launch_env["IMMICH_GO_GUI_HEADLESS"] = "1"
        result = launch_external_terminal(
            command=[str(helper)],
            env=launch_env,
            lock_path=lock_path,
        )

        if not result.ok:
            print(
                f"smoke-test-terminal: failed to launch terminal: {result.message}",
                file=sys.stderr,
            )
            return 1

        result_pid = result.pid

        # 4. Poll for sentinel file with strict timeout to prevent CI hangs
        deadline = time.time() + timeout_seconds
        success = False
        while time.time() < deadline:
            if sentinel_file.is_file():
                try:
                    content = sentinel_file.read_text(encoding="utf-8")
                    if token in content:
                        success = True
                        break
                except OSError:
                    pass
            time.sleep(0.3)

        if not success:
            print(
                f"smoke-test-terminal: timed out after {timeout_seconds}s waiting for sentinel execution",
                file=sys.stderr,
            )
            return 1

        print("smoke-test-terminal: ok")
        return 0

    except Exception as exc:
        print(f"smoke-test-terminal failed: {exc}", file=sys.stderr)
        return 1

    finally:
        # 5. Clean up only the launched terminal session and temporary files
        if result_pid:
            try:
                if sys.platform.startswith("win"):
                    import subprocess

                    subprocess.run(
                        ["taskkill", "/F", "/T", "/PID", str(result_pid)],
                        capture_output=True,
                        check=False,
                    )
                else:
                    import signal

                    os.kill(result_pid, signal.SIGTERM)
            except Exception:
                pass

        if sys.platform == "darwin":
            new_terminal_windows = (
                _get_macos_terminal_window_ids() - before_terminal_windows
            )
            _close_macos_terminal_windows(new_terminal_windows)

        if lock_path is not None:
            try:
                from core.process_tracker import release_lock

                release_lock(lock_path)
            except Exception:
                pass
        if temp_dir is not None:
            shutil.rmtree(temp_dir, ignore_errors=True)


def _configure_qt_app(app: QApplication) -> None:
    """Apply shared application icon, Fusion style, and cross-platform fonts."""
    from PySide6.QtGui import QFont, QIcon

    from theme import set_fusion_style

    icon_path = Path(__file__).resolve().parent / "immich-go-gui.ico"
    if icon_path.is_file():
        app.setWindowIcon(QIcon(str(icon_path)))
    set_fusion_style()
    base_font = QFont()
    base_font.setFamilies(
        [
            "Segoe UI",
            "Segoe UI Emoji",
            "Helvetica Neue",
            "Apple Color Emoji",
            "Noto Sans",
            "Noto Color Emoji",
            "DejaVu Sans",
            "Ubuntu",
            "sans-serif",
        ]
    )
    base_font.setPointSize(10)
    app.setFont(base_font)


def _parse_smoke_screenshot_arg(argv: list[str]) -> str | None:
    """Return optional screenshot output path from CLI args or env."""
    import os

    for idx, arg in enumerate(argv):
        if arg.startswith("--smoke-screenshot="):
            val = arg.split("=", 1)[1].strip()
            return val or None
        if arg == "--smoke-screenshot" and idx + 1 < len(argv):
            val = argv[idx + 1].strip()
            return val or None
    val = os.environ.get("IMMICH_GO_GUI_SMOKE_SCREENSHOT", "").strip()
    return val or None


def _exercise_gui_smoke(
    window: ImmichGoGUI,
    app: QApplication,
    screenshot_path: Path | None = None,
) -> None:
    """Exercise tabs, theme switching, and advanced toggle on a live window."""
    if window.width() <= 0 or window.height() <= 0:
        raise RuntimeError(
            f"Unexpected window dimensions: {window.width()}x{window.height()}"
        )

    orig_theme = getattr(window, "theme_mode", "Dark")
    orig_advanced = getattr(window, "is_advanced", False)

    try:
        # Traverse every primary sidebar page and sub-tab
        nav_sequence = [
            (1, "upload", getattr(window, "btn_upload", None)),
            (2, "archive", getattr(window, "btn_archive", None)),
            (3, "stack", getattr(window, "btn_stack", None)),
            (4, "monitor", getattr(window, "btn_monitor", None)),
            (0, "configuration", getattr(window, "btn_config", None)),
        ]
        for idx, crumb, btn in nav_sequence:
            if btn is not None and hasattr(window, "switch_tab"):
                window.switch_tab(idx, crumb, btn)
                app.processEvents()
                if idx == 1 and hasattr(window, "upload_tabs"):
                    for sub_i in range(window.upload_tabs.count()):
                        window.upload_tabs.setCurrentIndex(sub_i)
                        app.processEvents()
                elif idx == 2 and hasattr(window, "archive_tabs"):
                    for sub_i in range(window.archive_tabs.count()):
                        window.archive_tabs.setCurrentIndex(sub_i)
                        app.processEvents()

        # Stress theme stylesheet & SVG sidebar icon reloading across Light and Dark
        if hasattr(window, "apply_theme"):
            window.apply_theme("Light")
            app.processEvents()
            window.apply_theme("Dark")
            app.processEvents()

        # Toggle Advanced options visibility and trigger status validation
        if hasattr(window, "toggle_advanced"):
            window.toggle_advanced(True)
            app.processEvents()
            window.toggle_advanced(False)
            app.processEvents()

        if hasattr(window, "update_status"):
            window.update_status()
            app.processEvents()

        # Land on Upload -> From Folder (shows sidebar, header, dropzone, and footer actions)
        if hasattr(window, "btn_upload") and hasattr(window, "switch_tab"):
            window.switch_tab(1, "upload", window.btn_upload)
            if hasattr(window, "upload_tabs") and window.upload_tabs.count() > 0:
                window.upload_tabs.setCurrentIndex(0)
            app.processEvents()

        if screenshot_path is not None:
            screenshot_path.parent.mkdir(parents=True, exist_ok=True)
            pixmap = window.grab()
            if pixmap.isNull() or not pixmap.save(str(screenshot_path), "PNG"):
                raise RuntimeError(
                    f"Failed to save GUI smoke screenshot to {screenshot_path}"
                )
    finally:
        if hasattr(window, "toggle_advanced"):
            window.toggle_advanced(orig_advanced)
        if hasattr(window, "apply_theme"):
            window.apply_theme(orig_theme)
        app.processEvents()


def run_gui_smoke_test(
    duration_ms: int = 400,
    screenshot_path: str | Path | None = None,
) -> int:
    """
    Launch ImmichGoGUI with an isolated temporary config directory,
    exercise navigation, sub-tabs, Light/Dark themes, and close cleanly.

    Verifies that the compiled binary loads all Qt plugins, themes,
    SVG icons, widgets, fonts, and startup paths without crashing or
    emitting Qt critical/fatal errors.
    """
    import os
    import shutil
    import tempfile

    from PySide6.QtCore import (
        QCoreApplication,
        QEvent,
        QTimer,
        QtMsgType,
        qInstallMessageHandler,
    )
    from PySide6.QtWidgets import QApplication

    from core.logging_config import setup_logging
    from theme import set_fusion_style

    gui_cls = globals().get("ImmichGoGUI")
    if gui_cls is None:
        from gui import ImmichGoGUI as gui_cls

    temp_cfg_dir: Path | None = None
    prev_cfg_env = os.environ.get("IMMICH_GO_GUI_CONFIG")
    prev_headless_env = os.environ.get("IMMICH_GO_GUI_HEADLESS")
    resolved_screenshot = (
        Path(screenshot_path)
        if screenshot_path is not None
        else (
            Path(p)
            if (p := _parse_smoke_screenshot_arg(sys.argv)) is not None
            else None
        )
    )
    window = None
    prev_msg_handler = None
    msg_handler_installed = False
    prev_excepthook = sys.excepthook
    excepthook_installed = False
    smoke_errors: list[str] = []

    def _qt_msg_handler(msg_type, _context, message):
        if msg_type in (QtMsgType.QtCriticalMsg, QtMsgType.QtFatalMsg):
            smoke_errors.append(f"Qt error ({msg_type.name}): {message}")
            print(f"smoke-test-gui qt error: {message}", file=sys.stderr)

    def _smoke_excepthook(exc_type, exc_value, exc_tb):
        if not issubclass(exc_type, KeyboardInterrupt):
            smoke_errors.append(f"Uncaught exception: {exc_type.__name__}: {exc_value}")
        prev_excepthook(exc_type, exc_value, exc_tb)

    try:
        if prev_cfg_env is None:
            temp_cfg_dir = Path(tempfile.mkdtemp(prefix="immich-gui-smoke-"))
            os.environ["IMMICH_GO_GUI_CONFIG"] = str(temp_cfg_dir / "config.toml")
        os.environ["IMMICH_GO_GUI_HEADLESS"] = "1"

        setup_logging()
        sys.excepthook = _smoke_excepthook
        excepthook_installed = True
        prev_msg_handler = qInstallMessageHandler(_qt_msg_handler)
        msg_handler_installed = True

        app = QApplication.instance()
        own_app = app is None
        if app is None:
            if (
                sys.platform.startswith("linux")
                and not os.environ.get("DISPLAY")
                and not os.environ.get("WAYLAND_DISPLAY")
            ):
                os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
            app = QApplication(sys.argv)

        if own_app:
            _configure_qt_app(app)
        else:
            set_fusion_style()

        window = gui_cls()
        window._force_close = True
        window.show()

        def _finish() -> None:
            try:
                _exercise_gui_smoke(
                    window,
                    app,
                    screenshot_path=resolved_screenshot,
                )
            except Exception as exc:
                smoke_errors.append(f"smoke-test-gui failed: {exc}")
                print(f"smoke-test-gui failed: {exc}", file=sys.stderr)
            finally:
                if window is not None:
                    window._force_close = True
                    window.close()
                if own_app and app is not None:
                    app.quit()

        if own_app:
            QTimer.singleShot(duration_ms, _finish)
            app.exec()
        else:
            app.processEvents()
            _finish()

        if smoke_errors:
            return 1

        print("smoke-test-gui: ok")
        return 0
    except Exception as exc:
        print(f"smoke-test-gui failed: {exc}", file=sys.stderr)
        return 1
    finally:
        if msg_handler_installed:
            qInstallMessageHandler(prev_msg_handler)
        if excepthook_installed:
            sys.excepthook = prev_excepthook
        if window is not None:
            try:
                window._is_closing = True
                window._force_close = True
                window.close()
                window.deleteLater()
                if not own_app and app is not None:
                    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                    app.processEvents()
            except Exception:
                pass
        try:
            from PySide6.QtCore import QThreadPool

            QThreadPool.globalInstance().waitForDone(5000)
        except Exception:
            pass
        if prev_cfg_env is None:
            os.environ.pop("IMMICH_GO_GUI_CONFIG", None)
        if prev_headless_env is None:
            os.environ.pop("IMMICH_GO_GUI_HEADLESS", None)
        else:
            os.environ["IMMICH_GO_GUI_HEADLESS"] = prev_headless_env
        if temp_cfg_dir is not None:
            shutil.rmtree(temp_cfg_dir, ignore_errors=True)


def run_e2e_smoke_test() -> int:
    """Run real-binary, real-server E2E smoke checks for CI or local Docker runs."""
    import os
    import shutil
    import tempfile

    from core.e2e_smoke import run_real_e2e_smoke

    prev_cfg_env = os.environ.get("IMMICH_GO_GUI_CONFIG")
    temp_cfg_dir: Path | None = None
    try:
        # Always isolate E2E config state from any caller-configured desktop config.
        temp_cfg_dir = Path(tempfile.mkdtemp(prefix="immich-gui-e2e-"))
        os.environ["IMMICH_GO_GUI_CONFIG"] = str(temp_cfg_dir / "config.toml")

        media_env = os.environ.get("IMMICH_E2E_MEDIA_DIR", "").strip()
        binary_env = os.environ.get("IMMICH_E2E_BINARY", "").strip()
        go_ver_env = os.environ.get("IMMICH_E2E_GO_VERSION", "").strip()
        run_real_e2e_smoke(
            server_url=os.environ.get("IMMICH_E2E_URL", ""),
            api_key=os.environ.get("IMMICH_E2E_API_KEY", ""),
            binary_path=binary_env or None,
            media_dir=Path(media_env) if media_env else None,
            immich_go_version=go_ver_env or None,
        )
        print("smoke-test-e2e: ok")
        return 0
    except Exception as exc:
        print(f"smoke-test-e2e failed: {exc}", file=sys.stderr)
        return 1
    finally:
        if prev_cfg_env is None:
            os.environ.pop("IMMICH_GO_GUI_CONFIG", None)
        else:
            os.environ["IMMICH_GO_GUI_CONFIG"] = prev_cfg_env
        if temp_cfg_dir is not None:
            shutil.rmtree(temp_cfg_dir, ignore_errors=True)


if __name__ == "__main__":
    if "--self-test" in sys.argv:
        sys.exit(run_self_test())
    if "--smoke-test-gui" in sys.argv:
        sys.exit(run_gui_smoke_test())
    if "--smoke-test-terminal" in sys.argv:
        sys.exit(run_terminal_smoke_test())
    if "--smoke-test-e2e" in sys.argv:
        sys.exit(run_e2e_smoke_test())

    from PySide6.QtWidgets import QApplication

    from core.logging_config import setup_logging
    from gui import ImmichGoGUI

    log = setup_logging()
    _install_exception_hook(log)

    app = QApplication(sys.argv)
    _configure_qt_app(app)
    window = ImmichGoGUI()
    window.show()
    sys.exit(app.exec())
