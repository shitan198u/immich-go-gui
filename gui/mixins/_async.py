"""Shared async QRunnable, signal-bridge, and QEventLoop helpers for GUI mixins."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from PySide6.QtCore import QEventLoop, QObject, QRunnable, QThreadPool


class CancellableRunnable(QRunnable):
    """Base QRunnable supporting cooperative close checks and safe signal emission."""

    def __init__(self, is_closing_fn: Callable[[], bool] | None = None) -> None:
        super().__init__()
        self._is_closing_fn = is_closing_fn

    def _is_closing(self) -> bool:
        return bool(self._is_closing_fn is not None and self._is_closing_fn())

    @staticmethod
    def _safe_emit(signal: Any, *args: Any) -> None:
        try:
            signal.emit(*args)
        except RuntimeError:
            pass


def ensure_signal_bridge(
    host: Any,
    attr_name: str,
    signal_cls: type[QObject],
    slot: Callable[..., Any],
    *,
    signal_name: str = "finished",
) -> Any:
    """Lazily create a QObject signal bridge guarded for non-QObject test stubs."""
    if not hasattr(host, attr_name):
        parent = host if isinstance(host, QObject) else None
        bridge = signal_cls(parent)
        getattr(bridge, signal_name).connect(slot)
        setattr(host, attr_name, bridge)
    return getattr(host, attr_name)


def run_in_event_loop(
    host: Any,
    task_factory: Callable[[], QRunnable],
    signals: QObject,
    *,
    loop: QEventLoop | None = None,
    extra_loops: Iterable[QEventLoop] = (),
) -> None:
    """Execute a QRunnable on QThreadPool while pumping a local QEventLoop.

    Registers the loop in ``host._active_event_loops`` so window close cancels
    it cleanly, and always schedules ``signals.deleteLater()``.
    """
    active_loop = loop if loop is not None else QEventLoop()
    loops = getattr(host, "_active_event_loops", None)
    if loops is None:
        loops = []
        host._active_event_loops = loops
    loops.append(active_loop)
    try:
        QThreadPool.globalInstance().start(task_factory())
        active_loop.exec()
    finally:
        for extra in extra_loops:
            if extra in loops:
                loops.remove(extra)
        if active_loop in loops:
            loops.remove(active_loop)
        signals.deleteLater()
