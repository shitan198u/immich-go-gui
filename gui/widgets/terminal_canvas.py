"""Embedded Alacritty-backed Qt QPainter terminal canvas widget."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from PySide6.QtCore import QEvent, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QResizeEvent,
    QWheelEvent,
)
from PySide6.QtWidgets import QApplication, QMenu, QSizePolicy, QWidget

from core.run_engine import load_alacritty_pty
from theme import theme_tokens


@dataclass(frozen=True)
class _PtyProtocol:
    color_kind_indexed: int
    color_kind_rgb: int
    named_foreground: int
    named_background: int
    named_cursor: int
    named_dim_base: int
    named_bright_foreground: int
    named_dim_foreground: int
    style_bold: int
    style_dim: int
    style_italic: int
    style_underline: int
    style_double_underline: int
    style_undercurl: int
    style_strikeout: int
    style_inverse: int
    style_hidden: int


_PROTOCOL_CACHE: _PtyProtocol | None = None


def _pty_protocol() -> _PtyProtocol:
    """Lazily read snapshot color/style protocol constants from ``alacritty_pty``."""
    global _PROTOCOL_CACHE
    if _PROTOCOL_CACHE is None:
        mod = load_alacritty_pty()
        _PROTOCOL_CACHE = _PtyProtocol(
            color_kind_indexed=mod.COLOR_KIND_INDEXED,
            color_kind_rgb=mod.COLOR_KIND_RGB,
            named_foreground=mod.NAMED_FOREGROUND,
            named_background=mod.NAMED_BACKGROUND,
            named_cursor=mod.NAMED_CURSOR,
            named_dim_base=mod.NAMED_DIM_BASE,
            named_bright_foreground=mod.NAMED_BRIGHT_FOREGROUND,
            named_dim_foreground=mod.NAMED_DIM_FOREGROUND,
            style_bold=mod.STYLE_BOLD,
            style_dim=mod.STYLE_DIM,
            style_italic=mod.STYLE_ITALIC,
            style_underline=mod.STYLE_UNDERLINE,
            style_double_underline=mod.STYLE_DOUBLE_UNDERLINE,
            style_undercurl=mod.STYLE_UNDERCURL,
            style_strikeout=mod.STYLE_STRIKEOUT,
            style_inverse=mod.STYLE_INVERSE,
            style_hidden=mod.STYLE_HIDDEN,
        )
    return _PROTOCOL_CACHE


_ANSI_16_HEX: tuple[str, ...] = (
    "#181B20",  # 0 Black
    "#F38BA8",  # 1 Red
    "#4FB3A4",  # 2 Green (teal accent)
    "#E5C07B",  # 3 Yellow
    "#7AA2F7",  # 4 Blue
    "#C678DD",  # 5 Magenta
    "#56B6C2",  # 6 Cyan
    "#D0D7DE",  # 7 White
    "#5B6570",  # 8 Bright Black
    "#FF7B9C",  # 9 Bright Red
    "#6FD6C5",  # 10 Bright Green
    "#F5D38E",  # 11 Bright Yellow
    "#8FB5FF",  # 12 Bright Blue
    "#D998EC",  # 13 Bright Magenta
    "#7AD3DF",  # 14 Bright Cyan
    "#F4F7FA",  # 15 Bright White
)


def _build_xterm_256_colors(ansi16: list[QColor]) -> list[QColor]:
    palette = list(ansi16)
    steps = (0, 95, 135, 175, 215, 255)
    for r in steps:
        for g in steps:
            for b in steps:
                palette.append(QColor(r, g, b))
    for i in range(24):
        v = 8 + i * 10
        palette.append(QColor(v, v, v))
    return palette


def _dim_color(color: QColor) -> QColor:
    return QColor(
        int(color.red() * 0.66),
        int(color.green() * 0.66),
        int(color.blue() * 0.66),
    )


def _hex_to_rgb_tuple(hex_color: str) -> tuple[int, int, int]:
    c = QColor(hex_color)
    return (c.red(), c.green(), c.blue())


def _normalize_text_for_virtual_term(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\n", "\r\n")


class TerminalCanvas(QWidget):
    """Hardware-lightweight Qt canvas rendering ``alacritty_pty.PtySession``."""

    findRequested = Signal()
    viewportChanged = Signal(int, int)  # (cols, rows)
    contentInvalidated = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("TerminalCanvas")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self.setMouseTracking(False)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        self._pad_x = 12
        self._pad_y = 10
        self._cols = 100
        self._rows = 30
        self._char_width = 8.0
        self._char_height = 17.0
        self._ascent = 13.0

        self._font = self._make_terminal_font()
        self._font_bold = QFont(self._font)
        self._font_bold.setBold(True)
        self._font_italic = QFont(self._font)
        self._font_italic.setItalic(True)
        self._font_bold_italic = QFont(self._font)
        self._font_bold_italic.setBold(True)
        self._font_bold_italic.setItalic(True)
        self._update_font_metrics()

        self._theme = "dark"
        self._fg_color = QColor("#ECE7DD")
        self._bg_color = QColor("#0B0D0E")
        self._cursor_color = QColor("#4FB3A4")
        self._selection_bg = QColor(79, 179, 164, 90)
        self._match_bg = QColor(229, 192, 123, 85)
        self._active_match_bg = QColor(225, 81, 46, 170)
        self._ansi16 = [QColor(h) for h in _ANSI_16_HEX]
        self._xterm256 = _build_xterm_256_colors(self._ansi16)
        self._color_cache: dict[int, QColor] = {}

        self._session: Any = None
        self._interactive = False
        self._last_revision = -1
        self._cached_snap: Any = None
        self._cursor_blink_on = True

        self._selecting = False
        self._sel_anchor: tuple[int, int] | None = None  # (abs_line, col)
        self._sel_active: tuple[int, int] | None = None

        self._search_matches: list[tuple[int, int, int]] = []
        self._active_match_idx = -1

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(33)
        self._poll_timer.timeout.connect(self._on_poll_tick)

        self._blink_timer = QTimer(self)
        self._blink_timer.setInterval(550)
        self._blink_timer.timeout.connect(self._on_blink_tick)

        self.refresh_theme()

    @staticmethod
    def _make_terminal_font() -> QFont:
        font = QFont()
        font.setFamilies(
            [
                "JetBrains Mono",
                "Cascadia Mono",
                "Menlo",
                "Consolas",
                "DejaVu Sans Mono",
                "Noto Sans Mono",
                "Monospace",
            ]
        )
        font.setStyleHint(QFont.StyleHint.Monospace)
        font.setFixedPitch(True)
        font.setPointSize(10)
        return font

    def _update_font_metrics(self) -> None:
        fm = QFontMetricsF(self._font)
        self._char_width = max(6.0, float(fm.horizontalAdvance("M")))
        self._char_height = max(12.0, float(fm.height()))
        self._ascent = float(fm.ascent())

    def current_grid_size(self) -> tuple[int, int]:
        return (self._cols, self._rows)

    def refresh_theme(self, theme: str | None = None) -> None:
        if theme is None:
            app = QApplication.instance()
            prop = app.property("theme") if app is not None else None
            theme = str(prop) if prop in ("dark", "light") else "dark"
        self._theme = theme
        tokens = theme_tokens(theme)
        self._bg_color = QColor(tokens["terminal_bg"])
        self._fg_color = QColor(tokens["terminal_text"])
        self._cursor_color = QColor(tokens["accent"])
        accent = QColor(tokens["accent"])
        self._selection_bg = QColor(accent.red(), accent.green(), accent.blue(), 95)
        self._color_cache.clear()
        if self._session is not None:
            try:
                self._session.set_theme_colors(
                    _hex_to_rgb_tuple(tokens["terminal_text"]),
                    _hex_to_rgb_tuple(tokens["terminal_bg"]),
                    _hex_to_rgb_tuple(tokens["accent"]),
                )
            except Exception:
                pass
        self.update()

    def attach_session(self, session: Any, *, interactive: bool = True) -> None:
        """Bind an active or virtual ``PtySession`` to this canvas."""
        self._session = session
        self._interactive = interactive
        self._last_revision = -1
        self._cached_snap = None
        self.clear_selection()
        self.clear_search()

        tokens = theme_tokens(self._theme)
        try:
            session.set_theme_colors(
                _hex_to_rgb_tuple(tokens["terminal_text"]),
                _hex_to_rgb_tuple(tokens["terminal_bg"]),
                _hex_to_rgb_tuple(tokens["accent"]),
            )
            session.resize(self._cols, self._rows)
        except Exception:
            pass

        self._refresh_snapshot_if_dirty()
        if interactive:
            self._poll_timer.start()
            self._blink_timer.start()
        else:
            self._poll_timer.stop()
            self._blink_timer.stop()
        self.contentInvalidated.emit()
        self.update()

    def set_interactive(self, interactive: bool) -> None:
        """Toggle interactive input and live cursor/poll timers without replacing the grid."""
        self._interactive = bool(interactive and self._session is not None)
        if self._interactive:
            if not self._poll_timer.isActive():
                self._poll_timer.start()
            if not self._blink_timer.isActive():
                self._blink_timer.start()
        else:
            self._poll_timer.stop()
            self._blink_timer.stop()
            self._cursor_blink_on = True
            if self._refresh_snapshot_if_dirty():
                self.contentInvalidated.emit()
        self.update()

    def show_static_text(self, text: str) -> None:
        """Render read-only saved log text inside the themed Alacritty grid."""
        pty_mod = load_alacritty_pty()
        session_cls = getattr(pty_mod, "PtySession")
        session = session_cls.new_virtual(
            cols=self._cols, rows=self._rows, scrollback=10000
        )
        normalized = _normalize_text_for_virtual_term(text)
        if normalized:
            session.feed_bytes(normalized.encode("utf-8", errors="replace"))
        self.attach_session(session, interactive=False)

    def detach_session(self) -> None:
        self._poll_timer.stop()
        self._blink_timer.stop()
        self._session = None
        self._cached_snap = None
        self._interactive = False
        self._last_revision = -1
        self.clear_selection()
        self.clear_search()
        self.contentInvalidated.emit()
        self.update()

    def _on_poll_tick(self) -> None:
        if self._refresh_snapshot_if_dirty():
            self.contentInvalidated.emit()
            self.update()

    def _on_blink_tick(self) -> None:
        if not self._interactive or not self.hasFocus():
            if not self._cursor_blink_on:
                self._cursor_blink_on = True
                self.update()
            return
        self._cursor_blink_on = not self._cursor_blink_on
        self.update()

    def _refresh_snapshot_if_dirty(self) -> bool:
        if self._session is None:
            return False
        rev = self._session.revision()
        if rev == self._last_revision and self._cached_snap is not None:
            return False
        self._cached_snap = self._session.snapshot()
        self._last_revision = rev
        return True

    def set_search_matches(
        self, matches: list[tuple[int, int, int]], active_index: int = 0
    ) -> None:
        self._search_matches = list(matches)
        self._active_match_idx = (
            max(0, min(active_index, len(self._search_matches) - 1))
            if self._search_matches
            else -1
        )
        if 0 <= self._active_match_idx < len(self._search_matches) and self._session:
            abs_line = self._search_matches[self._active_match_idx][0]
            self._session.scroll_to_abs_line(abs_line)
            self._refresh_snapshot_if_dirty()
        self.update()

    def active_search_index(self) -> int:
        return self._active_match_idx

    def refresh_search(self, query: str) -> list[tuple[int, int, int]]:
        """Recompute Find matches without navigating/scrolling to a result."""
        if self._session is None or not query:
            self.clear_search()
            return []
        old_index = self._active_match_idx
        old_match = (
            self._search_matches[old_index]
            if 0 <= old_index < len(self._search_matches)
            else None
        )
        matches = self._session.search_text(query)
        if not matches:
            self._search_matches = []
            self._active_match_idx = -1
            self.update()
            return []
        if old_match is not None and old_match in matches:
            active = matches.index(old_match)
        elif old_index >= 0:
            active = min(old_index, len(matches) - 1)
        else:
            active = 0
        self._search_matches = list(matches)
        self._active_match_idx = active
        self.update()
        return matches

    def clear_search(self) -> None:
        self._search_matches = []
        self._active_match_idx = -1
        self.update()

    def search(self, query: str) -> list[tuple[int, int, int]]:
        if self._session is None or not query:
            self.clear_search()
            return []
        matches = self._session.search_text(query)
        self.set_search_matches(matches, 0 if matches else -1)
        return matches

    def _resolve_color(self, packed: int, *, is_bg: bool) -> QColor:
        cached = self._color_cache.get(packed)
        if cached is not None:
            return cached
        proto = _pty_protocol()
        kind = (packed >> 24) & 0xFF
        payload = packed & 0xFFFFFF
        if kind == proto.color_kind_rgb:
            r = (payload >> 16) & 0xFF
            g = (payload >> 8) & 0xFF
            b = payload & 0xFF
            color = QColor(r, g, b)
        elif kind == proto.color_kind_indexed:
            color = (
                self._xterm256[payload]
                if payload < len(self._xterm256)
                else self._fg_color
            )
        else:
            if payload < 16:
                color = self._ansi16[payload]
            elif payload == proto.named_foreground:
                color = self._fg_color
            elif payload == proto.named_background:
                color = self._bg_color
            elif payload == proto.named_cursor:
                color = self._cursor_color
            elif proto.named_dim_base <= payload < proto.named_dim_base + 8:
                color = _dim_color(self._ansi16[payload - proto.named_dim_base])
            elif payload == proto.named_bright_foreground:
                color = QColor("#FFFFFF")
            elif payload == proto.named_dim_foreground:
                color = _dim_color(self._fg_color)
            else:
                color = self._bg_color if is_bg else self._fg_color
        self._color_cache[packed] = color
        return color

    def _normalized_selection(self) -> tuple[tuple[int, int], tuple[int, int]] | None:
        if self._sel_anchor is None or self._sel_active is None:
            return None
        if self._sel_anchor <= self._sel_active:
            return self._sel_anchor, self._sel_active
        return self._sel_active, self._sel_anchor

    def clear_selection(self) -> None:
        self._selecting = False
        self._sel_anchor = None
        self._sel_active = None
        self.update()

    def selected_text(self) -> str:
        sel = self._normalized_selection()
        if sel is None or self._session is None:
            return ""
        start, end = sel
        if start == end:
            return ""
        s_line, s_col = start
        e_line, e_col = end
        return self._session.extract_selection_text(s_line, s_col, e_line, e_col)

    def copy_selection(self) -> bool:
        text = self.selected_text()
        if not text:
            return False
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(text)
            return True
        return False

    def paste_clipboard(self) -> bool:
        if not self._interactive or self._session is None:
            return False
        cb = QApplication.clipboard()
        text = cb.text() if cb is not None else ""
        if not text:
            return False
        snap = self._cached_snap or self._session.snapshot()
        if snap.bracketed_paste:
            payload = f"\x1b[200~{text}\x1b[201~"
        else:
            payload = text
        self._session.write_bytes(payload.encode("utf-8", errors="replace"))
        return True

    def _pos_to_grid(self, x: float, y: float) -> tuple[int, int]:
        snap = self._cached_snap
        cols = snap.cols if snap is not None else self._cols
        rows = snap.rows if snap is not None else self._rows
        history_size = snap.history_size if snap is not None else 0
        display_offset = snap.display_offset if snap is not None else 0
        col = max(0, min(cols - 1, int((x - self._pad_x) // self._char_width)))
        view_row = max(0, min(rows - 1, int((y - self._pad_y) // self._char_height)))
        abs_line = history_size - display_offset + view_row
        return (abs_line, col)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        new_cols = max(20, int((self.width() - 2 * self._pad_x) // self._char_width))
        new_rows = max(6, int((self.height() - 2 * self._pad_y) // self._char_height))
        if new_cols != self._cols or new_rows != self._rows:
            self._cols = new_cols
            self._rows = new_rows
            if self._session is not None:
                try:
                    self._session.resize(new_cols, new_rows)
                    self._refresh_snapshot_if_dirty()
                except Exception:
                    pass
            self.viewportChanged.emit(new_cols, new_rows)
            self.contentInvalidated.emit()
            self.update()

    def paintEvent(self, _event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), self._bg_color)

        if self._session is None:
            return
        self._refresh_snapshot_if_dirty()
        snap = self._cached_snap
        if snap is None:
            return

        cw = self._char_width
        ch = self._char_height
        ox = float(self._pad_x)
        oy = float(self._pad_y)

        sel = self._normalized_selection()
        matches_by_view_row: dict[int, list[tuple[int, int, bool]]] = {}
        if self._search_matches:
            top_abs = snap.history_size - snap.display_offset
            for idx, (abs_line, start_col, length) in enumerate(self._search_matches):
                view_row = abs_line - top_abs
                if 0 <= view_row < snap.rows:
                    matches_by_view_row.setdefault(view_row, []).append(
                        (start_col, length, idx == self._active_match_idx)
                    )

        proto = _pty_protocol()
        for row_idx, runs in enumerate(snap.rows_runs):
            y_top = oy + row_idx * ch
            for start_col, col_span, text, fg_packed, bg_packed, style in runs:
                fg = self._resolve_color(fg_packed, is_bg=False)
                bg = self._resolve_color(bg_packed, is_bg=True)
                if style & proto.style_inverse:
                    fg, bg = bg, fg
                if style & proto.style_dim:
                    fg = _dim_color(fg)

                x0 = ox + start_col * cw
                run_w = col_span * cw
                if bg != self._bg_color:
                    painter.fillRect(QRectF(x0, y_top, run_w, ch), bg)

                if (style & proto.style_hidden) or not text or text == " " * len(text):
                    continue

                is_bold = bool(style & proto.style_bold)
                is_italic = bool(style & proto.style_italic)
                if is_bold and is_italic:
                    painter.setFont(self._font_bold_italic)
                elif is_bold:
                    painter.setFont(self._font_bold)
                elif is_italic:
                    painter.setFont(self._font_italic)
                else:
                    painter.setFont(self._font)

                painter.setPen(fg)
                baseline_y = y_top + self._ascent
                if col_span > len(text):
                    # Render wide glyphs cell-by-cell so grid stays aligned.
                    col_cursor = x0
                    for glyph in text:
                        painter.drawText(round(col_cursor), round(baseline_y), glyph)
                        col_cursor += cw * 2
                else:
                    painter.drawText(round(x0), round(baseline_y), text)

                if style & (
                    proto.style_underline
                    | proto.style_double_underline
                    | proto.style_undercurl
                ):
                    ul_y = y_top + self._ascent + 2.0
                    painter.drawLine(
                        round(x0),
                        round(ul_y),
                        round(x0 + run_w),
                        round(ul_y),
                    )
                if style & proto.style_strikeout:
                    st_y = y_top + ch * 0.52
                    painter.drawLine(
                        round(x0),
                        round(st_y),
                        round(x0 + run_w),
                        round(st_y),
                    )

            # Search highlights for this visible row
            if row_idx in matches_by_view_row:
                for m_col, m_len, is_active in matches_by_view_row[row_idx]:
                    painter.fillRect(
                        QRectF(ox + m_col * cw, y_top, m_len * cw, ch),
                        self._active_match_bg if is_active else self._match_bg,
                    )

            # Selection overlay for this visible row
            if sel is not None:
                abs_l = snap.history_size - snap.display_offset + row_idx
                (s_line, s_col), (e_line, e_col) = sel
                if s_line <= abs_l <= e_line:
                    c0 = s_col if abs_l == s_line else 0
                    c1 = (e_col + 1) if abs_l == e_line else snap.cols
                    if c1 > c0:
                        painter.fillRect(
                            QRectF(ox + c0 * cw, y_top, (c1 - c0) * cw, ch),
                            self._selection_bg,
                        )

        # Draw cursor when live and visible
        if (
            self._interactive
            and snap.show_cursor
            and snap.cursor_shape != "hidden"
            and 0 <= snap.cursor_row < snap.rows
            and (self._cursor_blink_on or not self.hasFocus())
        ):
            cx = ox + snap.cursor_col * cw
            cy = oy + snap.cursor_row * ch
            if snap.cursor_shape == "beam":
                painter.fillRect(QRectF(cx, cy, 2.0, ch), self._cursor_color)
            elif snap.cursor_shape == "underline":
                painter.fillRect(QRectF(cx, cy + ch - 2.0, cw, 2.0), self._cursor_color)
            else:
                if self.hasFocus():
                    cursor_fill = QColor(
                        self._cursor_color.red(),
                        self._cursor_color.green(),
                        self._cursor_color.blue(),
                        145,
                    )
                    painter.fillRect(QRectF(cx, cy, cw, ch), cursor_fill)
                else:
                    painter.setPen(self._cursor_color)
                    painter.drawRect(QRectF(cx, cy, cw, ch))

    def event(self, e: QEvent) -> bool:
        if e.type() == QEvent.Type.KeyPress and self._interactive:
            key_event = e  # type: ignore[assignment]
            if isinstance(key_event, QKeyEvent) and key_event.key() == Qt.Key.Key_Tab:
                self.keyPressEvent(key_event)
                return True
        return super().event(e)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        mods = event.modifiers()
        key = event.key()

        if (mods & Qt.KeyboardModifier.ControlModifier) and key == Qt.Key.Key_F:
            self.findRequested.emit()
            event.accept()
            return

        if (
            (mods & Qt.KeyboardModifier.ControlModifier)
            and (mods & Qt.KeyboardModifier.ShiftModifier)
            and key == Qt.Key.Key_C
        ):
            self.copy_selection()
            event.accept()
            return

        if (
            (mods & Qt.KeyboardModifier.ControlModifier)
            and (mods & Qt.KeyboardModifier.ShiftModifier)
            and key == Qt.Key.Key_V
        ):
            self.paste_clipboard()
            event.accept()
            return

        if self._session is None:
            super().keyPressEvent(event)
            return

        if (mods & Qt.KeyboardModifier.ShiftModifier) and key in (
            Qt.Key.Key_PageUp,
            Qt.Key.Key_PageDown,
        ):
            step = max(1, self._rows // 2)
            self._session.scroll_display(step if key == Qt.Key.Key_PageUp else -step)
            self._refresh_snapshot_if_dirty()
            self.update()
            event.accept()
            return

        if not self._interactive:
            super().keyPressEvent(event)
            return

        snap = self._cached_snap or self._session.snapshot()
        seq = self._translate_key_event(event, app_cursor=snap.app_cursor)
        if seq:
            self._session.scroll_to_bottom()
            self._session.write_bytes(seq)
            event.accept()
            return
        super().keyPressEvent(event)

    @staticmethod
    def _translate_key_event(event: QKeyEvent, *, app_cursor: bool) -> bytes:
        key = event.key()
        mods = event.modifiers()
        ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
        alt = bool(mods & Qt.KeyboardModifier.AltModifier)

        special: dict[int, bytes] = {
            Qt.Key.Key_Return: b"\r",
            Qt.Key.Key_Enter: b"\r",
            Qt.Key.Key_Backspace: b"\x7f",
            Qt.Key.Key_Tab: b"\t",
            Qt.Key.Key_Backtab: b"\x1b[Z",
            Qt.Key.Key_Escape: b"\x1b",
            Qt.Key.Key_Up: b"\x1bOA" if app_cursor else b"\x1b[A",
            Qt.Key.Key_Down: b"\x1bOB" if app_cursor else b"\x1b[B",
            Qt.Key.Key_Right: b"\x1bOC" if app_cursor else b"\x1b[C",
            Qt.Key.Key_Left: b"\x1bOD" if app_cursor else b"\x1b[D",
            Qt.Key.Key_Home: b"\x1b[H",
            Qt.Key.Key_End: b"\x1b[F",
            Qt.Key.Key_Insert: b"\x1b[2~",
            Qt.Key.Key_Delete: b"\x1b[3~",
            Qt.Key.Key_PageUp: b"\x1b[5~",
            Qt.Key.Key_PageDown: b"\x1b[6~",
            Qt.Key.Key_F1: b"\x1bOP",
            Qt.Key.Key_F2: b"\x1bOQ",
            Qt.Key.Key_F3: b"\x1bOR",
            Qt.Key.Key_F4: b"\x1bOS",
            Qt.Key.Key_F5: b"\x1b[15~",
            Qt.Key.Key_F6: b"\x1b[17~",
            Qt.Key.Key_F7: b"\x1b[18~",
            Qt.Key.Key_F8: b"\x1b[19~",
            Qt.Key.Key_F9: b"\x1b[20~",
            Qt.Key.Key_F10: b"\x1b[21~",
            Qt.Key.Key_F11: b"\x1b[23~",
            Qt.Key.Key_F12: b"\x1b[24~",
        }
        if key in special:
            raw = special[key]
            return (b"\x1b" + raw) if alt else raw

        if ctrl and Qt.Key.Key_A <= key <= Qt.Key.Key_Z:
            ctrl_byte = bytes([key - Qt.Key.Key_A + 1])
            return (b"\x1b" + ctrl_byte) if alt else ctrl_byte

        text = event.text()
        if text:
            encoded = text.encode("utf-8", errors="replace")
            return (b"\x1b" + encoded) if alt else encoded
        return b""

    def mousePressEvent(self, event: QMouseEvent) -> None:
        self.setFocus()
        if event.button() == Qt.MouseButton.LeftButton and self._session is not None:
            pos = self._pos_to_grid(event.position().x(), event.position().y())
            self._selecting = True
            self._sel_anchor = pos
            self._sel_active = pos
            self.update()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._selecting and self._session is not None:
            self._sel_active = self._pos_to_grid(
                event.position().x(), event.position().y()
            )
            self.update()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._selecting:
            self._selecting = False
            self._sel_active = self._pos_to_grid(
                event.position().x(), event.position().y()
            )
            self.update()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def wheelEvent(self, event: QWheelEvent) -> None:
        if self._session is None:
            super().wheelEvent(event)
            return
        delta_y = event.angleDelta().y()
        if delta_y:
            lines = 3 if delta_y > 0 else -3
            self._session.scroll_display(lines)
            self._refresh_snapshot_if_dirty()
            self.update()
            event.accept()
            return
        super().wheelEvent(event)

    def contextMenuEvent(self, event) -> None:
        menu = QMenu(self)
        act_copy = menu.addAction("Copy")
        act_copy.setEnabled(bool(self.selected_text()))
        act_copy.triggered.connect(self.copy_selection)

        if self._interactive:
            act_paste = menu.addAction("Paste")
            act_paste.triggered.connect(self.paste_clipboard)

        act_find = menu.addAction("Find…")
        act_find.triggered.connect(self.findRequested.emit)
        menu.exec(event.globalPos())
