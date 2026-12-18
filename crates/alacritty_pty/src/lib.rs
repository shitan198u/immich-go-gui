use std::collections::HashMap;
use std::ffi::OsString;
use std::io::{Read, Write};
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::thread::{self, JoinHandle};
use std::time::{Duration, Instant};

use alacritty_terminal::event::{Event, EventListener};
use alacritty_terminal::grid::Dimensions;
use alacritty_terminal::index::{Column, Line};
use alacritty_terminal::term::cell::Flags;
use alacritty_terminal::term::{Config, Term, TermMode};
use alacritty_terminal::vte::ansi::{Color, CursorShape, NamedColor, Processor, Rgb};
use parking_lot::Mutex;
use portable_pty::{Child, ChildKiller, CommandBuilder, MasterPty, PtySize, native_pty_system};
use pyo3::exceptions::{PyRuntimeError, PyValueError};
use pyo3::prelude::*;

pub const COLOR_KIND_NAMED: u32 = 0;
pub const COLOR_KIND_INDEXED: u32 = 1;
pub const COLOR_KIND_RGB: u32 = 2;

pub const NAMED_FOREGROUND: u32 = 16;
pub const NAMED_BACKGROUND: u32 = 17;
pub const NAMED_CURSOR: u32 = 18;
pub const NAMED_DIM_BASE: u32 = 19;
pub const NAMED_BRIGHT_FOREGROUND: u32 = 27;
pub const NAMED_DIM_FOREGROUND: u32 = 28;

pub const STYLE_BOLD: u16 = 1 << 0;
pub const STYLE_DIM: u16 = 1 << 1;
pub const STYLE_ITALIC: u16 = 1 << 2;
pub const STYLE_UNDERLINE: u16 = 1 << 3;
pub const STYLE_DOUBLE_UNDERLINE: u16 = 1 << 4;
pub const STYLE_UNDERCURL: u16 = 1 << 5;
pub const STYLE_STRIKEOUT: u16 = 1 << 6;
pub const STYLE_INVERSE: u16 = 1 << 7;
pub const STYLE_HIDDEN: u16 = 1 << 8;
pub const STYLE_WIDE: u16 = 1 << 9;

pub type RowRun = (usize, usize, String, u32, u32, u16);

#[derive(Clone, Copy)]
struct TermDimensions {
    columns: usize,
    screen_lines: usize,
}

impl Dimensions for TermDimensions {
    fn total_lines(&self) -> usize {
        self.screen_lines
    }

    fn screen_lines(&self) -> usize {
        self.screen_lines
    }

    fn columns(&self) -> usize {
        self.columns
    }
}

#[derive(Clone, Copy)]
struct ThemeRgb {
    fg: Rgb,
    bg: Rgb,
    cursor: Rgb,
}

impl Default for ThemeRgb {
    fn default() -> Self {
        Self {
            fg: Rgb {
                r: 232,
                g: 236,
                b: 239,
            },
            bg: Rgb {
                r: 11,
                g: 13,
                b: 14,
            },
            cursor: Rgb {
                r: 79,
                g: 179,
                b: 164,
            },
        }
    }
}

#[derive(Clone)]
struct BridgeEventProxy {
    pending_replies: Arc<Mutex<Vec<Vec<u8>>>>,
    theme_rgb: Arc<Mutex<ThemeRgb>>,
    title: Arc<Mutex<Option<String>>>,
}

impl BridgeEventProxy {
    fn new() -> Self {
        Self {
            pending_replies: Arc::new(Mutex::new(Vec::new())),
            theme_rgb: Arc::new(Mutex::new(ThemeRgb::default())),
            title: Arc::new(Mutex::new(None)),
        }
    }

    fn take_replies(&self) -> Vec<Vec<u8>> {
        let mut guard = self.pending_replies.lock();
        if guard.is_empty() {
            Vec::new()
        } else {
            std::mem::take(&mut *guard)
        }
    }
}

impl EventListener for BridgeEventProxy {
    fn send_event(&self, event: Event) {
        match event {
            Event::PtyWrite(text) => {
                if !text.is_empty() {
                    self.pending_replies.lock().push(text.into_bytes());
                }
            }
            Event::ColorRequest(index, formatter) => {
                let theme = *self.theme_rgb.lock();
                let rgb = match index {
                    256 => theme.fg,
                    257 => theme.bg,
                    258 => theme.cursor,
                    _ => theme.fg,
                };
                let reply = formatter(rgb);
                if !reply.is_empty() {
                    self.pending_replies.lock().push(reply.into_bytes());
                }
            }
            Event::Title(new_title) => {
                *self.title.lock() = Some(new_title);
            }
            Event::ResetTitle => {
                *self.title.lock() = None;
            }
            _ => {}
        }
    }
}

fn encode_color(color: Color) -> u32 {
    match color {
        Color::Named(named) => {
            let code = match named {
                NamedColor::Black => 0,
                NamedColor::Red => 1,
                NamedColor::Green => 2,
                NamedColor::Yellow => 3,
                NamedColor::Blue => 4,
                NamedColor::Magenta => 5,
                NamedColor::Cyan => 6,
                NamedColor::White => 7,
                NamedColor::BrightBlack => 8,
                NamedColor::BrightRed => 9,
                NamedColor::BrightGreen => 10,
                NamedColor::BrightYellow => 11,
                NamedColor::BrightBlue => 12,
                NamedColor::BrightMagenta => 13,
                NamedColor::BrightCyan => 14,
                NamedColor::BrightWhite => 15,
                NamedColor::Foreground => NAMED_FOREGROUND,
                NamedColor::Background => NAMED_BACKGROUND,
                NamedColor::Cursor => NAMED_CURSOR,
                NamedColor::DimBlack => NAMED_DIM_BASE,
                NamedColor::DimRed => NAMED_DIM_BASE + 1,
                NamedColor::DimGreen => NAMED_DIM_BASE + 2,
                NamedColor::DimYellow => NAMED_DIM_BASE + 3,
                NamedColor::DimBlue => NAMED_DIM_BASE + 4,
                NamedColor::DimMagenta => NAMED_DIM_BASE + 5,
                NamedColor::DimCyan => NAMED_DIM_BASE + 6,
                NamedColor::DimWhite => NAMED_DIM_BASE + 7,
                NamedColor::BrightForeground => NAMED_BRIGHT_FOREGROUND,
                NamedColor::DimForeground => NAMED_DIM_FOREGROUND,
            };
            (COLOR_KIND_NAMED << 24) | code
        }
        Color::Indexed(idx) => (COLOR_KIND_INDEXED << 24) | u32::from(idx),
        Color::Spec(Rgb { r, g, b }) => {
            (COLOR_KIND_RGB << 24) | (u32::from(r) << 16) | (u32::from(g) << 8) | u32::from(b)
        }
    }
}

fn encode_flags(flags: Flags) -> u16 {
    let mut out: u16 = 0;
    if flags.contains(Flags::BOLD) {
        out |= STYLE_BOLD;
    }
    if flags.contains(Flags::DIM) {
        out |= STYLE_DIM;
    }
    if flags.contains(Flags::ITALIC) {
        out |= STYLE_ITALIC;
    }
    if flags.contains(Flags::UNDERLINE) {
        out |= STYLE_UNDERLINE;
    }
    if flags.contains(Flags::DOUBLE_UNDERLINE) {
        out |= STYLE_DOUBLE_UNDERLINE;
    }
    if flags.contains(Flags::UNDERCURL)
        | flags.contains(Flags::DOTTED_UNDERLINE)
        | flags.contains(Flags::DASHED_UNDERLINE)
    {
        out |= STYLE_UNDERCURL;
    }
    if flags.contains(Flags::STRIKEOUT) {
        out |= STYLE_STRIKEOUT;
    }
    if flags.contains(Flags::INVERSE) {
        out |= STYLE_INVERSE;
    }
    if flags.contains(Flags::HIDDEN) {
        out |= STYLE_HIDDEN;
    }
    if flags.contains(Flags::WIDE_CHAR) {
        out |= STYLE_WIDE;
    }
    out
}

fn cursor_shape_name(shape: CursorShape) -> &'static str {
    match shape {
        CursorShape::Block => "block",
        CursorShape::Underline => "underline",
        CursorShape::Beam => "beam",
        CursorShape::HollowBlock => "hollow_block",
        CursorShape::Hidden => "hidden",
    }
}

#[pyclass(frozen)]
#[derive(Clone)]
pub struct TerminalSnapshot {
    #[pyo3(get)]
    pub cols: usize,
    #[pyo3(get)]
    pub rows: usize,
    #[pyo3(get)]
    pub history_size: usize,
    #[pyo3(get)]
    pub total_lines: usize,
    #[pyo3(get)]
    pub display_offset: usize,
    #[pyo3(get)]
    pub alt_screen: bool,
    #[pyo3(get)]
    pub bracketed_paste: bool,
    #[pyo3(get)]
    pub app_cursor: bool,
    #[pyo3(get)]
    pub show_cursor: bool,
    #[pyo3(get)]
    pub cursor_col: usize,
    #[pyo3(get)]
    pub cursor_row: i32,
    #[pyo3(get)]
    pub cursor_shape: String,
    #[pyo3(get)]
    pub revision: u64,
    #[pyo3(get)]
    pub title: Option<String>,
    #[pyo3(get)]
    pub rows_runs: Vec<Vec<RowRun>>,
}

struct SnapshotData {
    cols: usize,
    rows: usize,
    history_size: usize,
    total_lines: usize,
    display_offset: usize,
    alt_screen: bool,
    bracketed_paste: bool,
    app_cursor: bool,
    show_cursor: bool,
    cursor_col: usize,
    cursor_row: i32,
    cursor_shape: String,
    revision: u64,
    title: Option<String>,
    rows_runs: Vec<Vec<RowRun>>,
}

impl From<SnapshotData> for TerminalSnapshot {
    fn from(v: SnapshotData) -> Self {
        Self {
            cols: v.cols,
            rows: v.rows,
            history_size: v.history_size,
            total_lines: v.total_lines,
            display_offset: v.display_offset,
            alt_screen: v.alt_screen,
            bracketed_paste: v.bracketed_paste,
            app_cursor: v.app_cursor,
            show_cursor: v.show_cursor,
            cursor_col: v.cursor_col,
            cursor_row: v.cursor_row,
            cursor_shape: v.cursor_shape,
            revision: v.revision,
            title: v.title,
            rows_runs: v.rows_runs,
        }
    }
}

struct SharedState {
    term: Mutex<Term<BridgeEventProxy>>,
    processor: Mutex<Processor>,
    proxy: BridgeEventProxy,
    writer: Mutex<Option<Box<dyn Write + Send>>>,
    master: Mutex<Option<Box<dyn MasterPty + Send>>>,
    killer: Mutex<Option<Box<dyn ChildKiller + Send + Sync>>>,
    pid: Mutex<Option<u32>>,
    #[cfg(unix)]
    pgid: Mutex<Option<i32>>,
    exit_code: Mutex<Option<i32>>,
    running: AtomicBool,
    revision: AtomicU64,
}

impl SharedState {
    fn new_virtual(cols: usize, rows: usize, scrollback: usize) -> Self {
        let proxy = BridgeEventProxy::new();
        let config = Config {
            scrolling_history: scrollback,
            ..Config::default()
        };
        let dims = TermDimensions {
            columns: cols.max(1),
            screen_lines: rows.max(1),
        };
        let term = Term::new(config, &dims, proxy.clone());
        Self {
            term: Mutex::new(term),
            processor: Mutex::new(Processor::new()),
            proxy,
            writer: Mutex::new(None),
            master: Mutex::new(None),
            killer: Mutex::new(None),
            pid: Mutex::new(None),
            #[cfg(unix)]
            pgid: Mutex::new(None),
            exit_code: Mutex::new(None),
            running: AtomicBool::new(false),
            revision: AtomicU64::new(1),
        }
    }

    fn feed(&self, data: &[u8]) {
        if data.is_empty() {
            return;
        }
        {
            let mut proc = self.processor.lock();
            let mut term = self.term.lock();
            proc.advance(&mut *term, data);
        }
        let replies = self.proxy.take_replies();
        if !replies.is_empty() {
            let mut writer_guard = self.writer.lock();
            if let Some(writer) = writer_guard.as_mut() {
                for reply in replies {
                    let _ = writer.write_all(&reply);
                }
                let _ = writer.flush();
            }
        }
        self.revision.fetch_add(1, Ordering::Release);
    }

    fn resize(&self, cols: u16, rows: u16) {
        let cols_usize = usize::from(cols.max(1));
        let rows_usize = usize::from(rows.max(1));
        if let Some(master) = self.master.lock().as_ref() {
            let _ = master.resize(PtySize {
                rows: rows.max(1),
                cols: cols.max(1),
                pixel_width: 0,
                pixel_height: 0,
            });
        }
        let dims = TermDimensions {
            columns: cols_usize,
            screen_lines: rows_usize,
        };
        self.term.lock().resize(dims);
        self.revision.fetch_add(1, Ordering::Release);
    }

    fn scroll_display(&self, delta: i32) {
        use alacritty_terminal::grid::Scroll;
        let mut term = self.term.lock();
        if delta != 0 {
            term.scroll_display(Scroll::Delta(delta));
            self.revision.fetch_add(1, Ordering::Release);
        }
    }

    fn scroll_to_bottom(&self) {
        use alacritty_terminal::grid::Scroll;
        let mut term = self.term.lock();
        if term.grid().display_offset() > 0 {
            term.scroll_display(Scroll::Bottom);
            self.revision.fetch_add(1, Ordering::Release);
        }
    }

    fn scroll_to_abs_line(&self, abs_line: usize) {
        let mut term = self.term.lock();
        let history_size = term.grid().history_size();
        let screen_lines = term.grid().screen_lines();
        let total = history_size + screen_lines;
        if total == 0 {
            return;
        }
        let clamped = abs_line.min(total.saturating_sub(1));
        let grid_line = clamped as i32 - history_size as i32;
        // Target offset puts grid_line near the middle of the viewport when possible.
        let half = (screen_lines as i32) / 2;
        let desired_top = (grid_line - half).clamp(-(history_size as i32), 0);
        let target_offset = (-desired_top) as usize;
        let current_offset = term.grid().display_offset();
        let delta = target_offset as i32 - current_offset as i32;
        if delta != 0 {
            use alacritty_terminal::grid::Scroll;
            term.scroll_display(Scroll::Delta(delta));
            self.revision.fetch_add(1, Ordering::Release);
        }
    }

    fn snapshot_data(&self) -> SnapshotData {
        let term = self.term.lock();
        let content = term.renderable_content();
        let grid = term.grid();
        let cols = grid.columns();
        let rows = grid.screen_lines();
        let history_size = grid.history_size();
        let display_offset = content.display_offset;
        let mode = content.mode;

        let top_line = -(display_offset as i32);
        let mut rows_runs = Vec::with_capacity(rows);

        for row_idx in 0..rows {
            let line = Line(top_line + row_idx as i32);
            let row = &grid[line];
            let mut runs: Vec<RowRun> = Vec::new();
            let mut cur_start: usize = 0;
            let mut cur_span: usize = 0;
            let mut cur_text = String::new();
            let mut cur_fg: u32 = 0;
            let mut cur_bg: u32 = 0;
            let mut cur_style: u16 = 0;
            let mut has_run = false;

            let mut col = 0;
            while col < cols {
                let cell = &row[Column(col)];
                if cell.flags.contains(Flags::WIDE_CHAR_SPACER)
                    || cell.flags.contains(Flags::LEADING_WIDE_CHAR_SPACER)
                {
                    col += 1;
                    continue;
                }
                let span = if cell.flags.contains(Flags::WIDE_CHAR) {
                    2
                } else {
                    1
                };
                let fg = encode_color(cell.fg);
                let bg = encode_color(cell.bg);
                let style = encode_flags(cell.flags);
                let is_wide = span > 1;
                let can_merge = has_run
                    && !is_wide
                    && (cur_style & STYLE_WIDE) == 0
                    && cur_fg == fg
                    && cur_bg == bg
                    && cur_style == style
                    && cur_start + cur_span == col;

                if can_merge {
                    cur_text.push(cell.c);
                    if let Some(extra) = cell.zerowidth() {
                        for &ch in extra {
                            cur_text.push(ch);
                        }
                    }
                    cur_span += span;
                } else {
                    if has_run {
                        runs.push((
                            cur_start,
                            cur_span,
                            std::mem::take(&mut cur_text),
                            cur_fg,
                            cur_bg,
                            cur_style,
                        ));
                    }
                    cur_start = col;
                    cur_span = span;
                    cur_text.push(cell.c);
                    if let Some(extra) = cell.zerowidth() {
                        for &ch in extra {
                            cur_text.push(ch);
                        }
                    }
                    cur_fg = fg;
                    cur_bg = bg;
                    cur_style = style;
                    has_run = true;
                }
                col += span;
            }
            if has_run {
                runs.push((cur_start, cur_span, cur_text, cur_fg, cur_bg, cur_style));
            }
            rows_runs.push(runs);
        }

        let cursor_col = content.cursor.point.column.0;
        let cursor_row = content.cursor.point.line.0 + display_offset as i32;
        let cursor_shape = cursor_shape_name(content.cursor.shape).to_string();

        SnapshotData {
            cols,
            rows,
            history_size,
            total_lines: history_size + rows,
            display_offset,
            alt_screen: mode.contains(TermMode::ALT_SCREEN),
            bracketed_paste: mode.contains(TermMode::BRACKETED_PASTE),
            app_cursor: mode.contains(TermMode::APP_CURSOR),
            show_cursor: mode.contains(TermMode::SHOW_CURSOR),
            cursor_col,
            cursor_row,
            cursor_shape,
            revision: self.revision.load(Ordering::Acquire),
            title: self.proxy.title.lock().clone(),
            rows_runs,
        }
    }

    fn collect_grid_lines(&self, include_history: bool) -> Vec<(String, bool)> {
        let term = self.term.lock();
        let grid = term.grid();
        let cols = grid.columns();
        let rows = grid.screen_lines();
        let start_line = if include_history {
            -(grid.history_size() as i32)
        } else {
            0
        };
        let mut lines = Vec::new();
        for l in start_line..(rows as i32) {
            let row = &grid[Line(l)];
            let mut line_str = String::new();
            let mut wrapped = false;
            if cols > 0 {
                wrapped = row[Column(cols - 1)].flags.contains(Flags::WRAPLINE);
            }
            for col in 0..cols {
                let cell = &row[Column(col)];
                if cell.flags.contains(Flags::WIDE_CHAR_SPACER)
                    || cell.flags.contains(Flags::LEADING_WIDE_CHAR_SPACER)
                {
                    continue;
                }
                line_str.push(cell.c);
                if let Some(extra) = cell.zerowidth() {
                    for &ch in extra {
                        line_str.push(ch);
                    }
                }
            }
            if !wrapped {
                let trimmed_len = line_str.trim_end().len();
                line_str.truncate(trimmed_len);
            }
            lines.push((line_str, wrapped));
        }
        lines
    }

    fn export_plain_text(&self, include_history: bool) -> String {
        let raw_lines = self.collect_grid_lines(include_history);
        let mut out_lines: Vec<String> = Vec::new();
        let mut acc = String::new();
        for (line_str, wrapped) in raw_lines {
            acc.push_str(&line_str);
            if !wrapped {
                let trimmed_len = acc.trim_end().len();
                acc.truncate(trimmed_len);
                out_lines.push(std::mem::take(&mut acc));
            }
        }
        if !acc.is_empty() {
            let trimmed_len = acc.trim_end().len();
            acc.truncate(trimmed_len);
            out_lines.push(acc);
        }
        while out_lines.last().is_some_and(|l| l.is_empty()) {
            out_lines.pop();
        }
        out_lines.join("\n")
    }

    fn search_text(&self, query: &str) -> Vec<(usize, usize, usize)> {
        if query.is_empty() {
            return Vec::new();
        }
        let needle = query.to_lowercase();
        let term = self.term.lock();
        let grid = term.grid();
        let cols = grid.columns();
        let rows = grid.screen_lines();
        let history_size = grid.history_size();
        let total = history_size + rows;
        let mut matches = Vec::new();

        for abs_idx in 0..total {
            let line = Line(abs_idx as i32 - history_size as i32);
            let row = &grid[line];
            let mut row_chars = String::with_capacity(cols);
            let mut byte_to_col: Vec<(usize, usize)> = Vec::with_capacity(cols);
            for col in 0..cols {
                let cell = &row[Column(col)];
                if cell.flags.contains(Flags::WIDE_CHAR_SPACER)
                    || cell.flags.contains(Flags::LEADING_WIDE_CHAR_SPACER)
                {
                    continue;
                }
                let start_byte = row_chars.len();
                row_chars.push(cell.c);
                byte_to_col.push((start_byte, col));
            }
            let lower = row_chars.to_lowercase();
            let mut search_from = 0usize;
            let q_cols = query.chars().count();
            while let Some(rel_pos) = lower[search_from..].find(&needle) {
                let abs_byte = search_from + rel_pos;
                let col_idx = byte_to_col
                    .binary_search_by_key(&abs_byte, |&(b, _)| b)
                    .map(|i| byte_to_col[i].1)
                    .unwrap_or_else(|i| byte_to_col.get(i).map(|x| x.1).unwrap_or(0));
                matches.push((abs_idx, col_idx, q_cols.max(1)));
                let step = needle.len().max(1);
                search_from = abs_byte.saturating_add(step);
                if search_from >= lower.len() {
                    break;
                }
            }
        }
        matches
    }

    fn terminate_child(&self, grace_ms: u64) {
        #[cfg(unix)]
        {
            if let Some(pgid) = *self.pgid.lock()
                && pgid > 0
            {
                unsafe {
                    libc::kill(-pgid, libc::SIGTERM);
                }
                let deadline = Instant::now() + Duration::from_millis(grace_ms);
                while self.running.load(Ordering::Acquire) && Instant::now() < deadline {
                    thread::sleep(Duration::from_millis(25));
                }
                if self.running.load(Ordering::Acquire) {
                    unsafe {
                        libc::kill(-pgid, libc::SIGKILL);
                    }
                }
            }
        }
        #[cfg(not(unix))]
        let _ = grace_ms;

        if self.running.load(Ordering::Acquire)
            && let Some(killer) = self.killer.lock().as_mut()
        {
            let _ = killer.kill();
        }
    }
}

#[pyclass]
pub struct PtySession {
    state: Arc<SharedState>,
    reader_thread: Option<JoinHandle<()>>,
}

#[pymethods]
impl PtySession {
    #[staticmethod]
    #[pyo3(signature = (argv, env=None, cwd=None, cols=100, rows=30, scrollback=10000))]
    fn spawn(
        argv: Vec<String>,
        env: Option<HashMap<String, String>>,
        cwd: Option<String>,
        cols: u16,
        rows: u16,
        scrollback: usize,
    ) -> PyResult<Self> {
        if argv.is_empty() {
            return Err(PyValueError::new_err("argv must not be empty"));
        }

        let pty_system = native_pty_system();
        let pair = pty_system
            .openpty(PtySize {
                rows: rows.max(1),
                cols: cols.max(1),
                pixel_width: 0,
                pixel_height: 0,
            })
            .map_err(|e| PyRuntimeError::new_err(format!("Failed to open PTY: {e}")))?;

        let mut cmd = CommandBuilder::from_argv(argv.into_iter().map(OsString::from).collect());
        if let Some(env_map) = env {
            cmd.env_clear();
            for (k, v) in env_map {
                cmd.env(k, v);
            }
            if !cmd.get_env("TERM").is_some() {
                cmd.env("TERM", "xterm-256color");
            }
            if !cmd.get_env("COLORTERM").is_some() {
                cmd.env("COLORTERM", "truecolor");
            }
        } else {
            cmd.env("TERM", "xterm-256color");
            cmd.env("COLORTERM", "truecolor");
        }
        if let Some(work_dir) = cwd
            && !work_dir.trim().is_empty()
        {
            cmd.cwd(work_dir);
        }

        let mut child: Box<dyn Child + Send + Sync> = pair
            .slave
            .spawn_command(cmd)
            .map_err(|e| PyRuntimeError::new_err(format!("Failed to spawn process in PTY: {e}")))?;
        drop(pair.slave);

        let reader = pair
            .master
            .try_clone_reader()
            .map_err(|e| PyRuntimeError::new_err(format!("Failed to clone PTY reader: {e}")))?;
        let writer = pair
            .master
            .take_writer()
            .map_err(|e| PyRuntimeError::new_err(format!("Failed to open PTY writer: {e}")))?;

        let killer = child.clone_killer();
        let pid = child.process_id();
        #[cfg(unix)]
        let pgid = pair.master.process_group_leader();

        let state = Arc::new(SharedState::new_virtual(
            usize::from(cols.max(1)),
            usize::from(rows.max(1)),
            scrollback,
        ));
        *state.writer.lock() = Some(writer);
        *state.master.lock() = Some(pair.master);
        *state.killer.lock() = Some(killer);
        *state.pid.lock() = pid;
        #[cfg(unix)]
        {
            *state.pgid.lock() = pgid.or_else(|| pid.map(|p| p as i32));
        }
        state.running.store(true, Ordering::Release);

        let reader_state = Arc::clone(&state);
        let reader_thread = thread::Builder::new()
            .name("alacritty-pty-reader".to_string())
            .spawn(move || {
                let mut reader = reader;
                let mut buf = [0u8; 8192];
                loop {
                    match reader.read(&mut buf) {
                        Ok(0) => break,
                        Ok(n) => reader_state.feed(&buf[..n]),
                        Err(err) => {
                            if err.kind() == std::io::ErrorKind::Interrupted {
                                continue;
                            }
                            break;
                        }
                    }
                }
                let code = match child.wait() {
                    Ok(status) => status.exit_code() as i32,
                    Err(_) => -1,
                };
                *reader_state.exit_code.lock() = Some(code);
                reader_state.running.store(false, Ordering::Release);
                reader_state.revision.fetch_add(1, Ordering::Release);
            })
            .map_err(|e| PyRuntimeError::new_err(format!("Failed to start PTY reader thread: {e}")))?;

        Ok(Self {
            state,
            reader_thread: Some(reader_thread),
        })
    }

    #[staticmethod]
    #[pyo3(signature = (cols=100, rows=30, scrollback=10000))]
    fn new_virtual(cols: u16, rows: u16, scrollback: usize) -> Self {
        Self {
            state: Arc::new(SharedState::new_virtual(
                usize::from(cols.max(1)),
                usize::from(rows.max(1)),
                scrollback,
            )),
            reader_thread: None,
        }
    }

    fn feed_bytes(&self, data: &[u8]) {
        self.state.feed(data);
    }

    fn write_bytes(&self, py: Python<'_>, data: &[u8]) -> PyResult<()> {
        let owned = data.to_vec();
        let state = Arc::clone(&self.state);
        py.allow_threads(move || {
            let mut guard = state.writer.lock();
            if let Some(writer) = guard.as_mut() {
                writer
                    .write_all(&owned)
                    .map_err(|e| PyRuntimeError::new_err(format!("PTY write failed: {e}")))?;
                let _ = writer.flush();
            }
            Ok(())
        })
    }

    fn send_interrupt(&self, py: Python<'_>) -> PyResult<()> {
        self.write_bytes(py, &[0x03])
    }

    #[pyo3(signature = (grace_ms=1500))]
    fn terminate(&mut self, py: Python<'_>, grace_ms: u64) {
        let state = Arc::clone(&self.state);
        py.allow_threads(move || {
            state.terminate_child(grace_ms);
        });
        if let Some(handle) = self.reader_thread.take() {
            py.allow_threads(move || {
                let _ = handle.join();
            });
        }
    }

    fn resize(&self, cols: u16, rows: u16) {
        self.state.resize(cols, rows);
    }

    fn scroll_display(&self, delta: i32) {
        self.state.scroll_display(delta);
    }

    fn scroll_to_bottom(&self) {
        self.state.scroll_to_bottom();
    }

    fn scroll_to_abs_line(&self, abs_line: usize) {
        self.state.scroll_to_abs_line(abs_line);
    }

    fn set_theme_colors(&self, fg: (u8, u8, u8), bg: (u8, u8, u8), cursor: (u8, u8, u8)) {
        let mut theme = self.state.proxy.theme_rgb.lock();
        theme.fg = Rgb {
            r: fg.0,
            g: fg.1,
            b: fg.2,
        };
        theme.bg = Rgb {
            r: bg.0,
            g: bg.1,
            b: bg.2,
        };
        theme.cursor = Rgb {
            r: cursor.0,
            g: cursor.1,
            b: cursor.2,
        };
    }

    fn poll_exit(&self) -> Option<i32> {
        *self.state.exit_code.lock()
    }

    fn is_running(&self) -> bool {
        self.state.running.load(Ordering::Acquire)
    }

    fn process_id(&self) -> Option<u32> {
        *self.state.pid.lock()
    }

    fn revision(&self) -> u64 {
        self.state.revision.load(Ordering::Acquire)
    }

    fn snapshot(&self) -> TerminalSnapshot {
        self.state.snapshot_data().into()
    }

    #[pyo3(signature = (include_history=true))]
    fn export_plain_text(&self, include_history: bool) -> String {
        self.state.export_plain_text(include_history)
    }

    fn viewport_plain_text(&self) -> String {
        self.state.export_plain_text(false)
    }

    fn search_text(&self, query: &str) -> Vec<(usize, usize, usize)> {
        self.state.search_text(query)
    }
}

impl Drop for PtySession {
    fn drop(&mut self) {
        if self.state.running.load(Ordering::Acquire) {
            self.state.terminate_child(500);
        }
        if let Some(handle) = self.reader_thread.take() {
            let _ = handle.join();
        }
    }
}

#[pymodule]
fn alacritty_pty(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<PtySession>()?;
    m.add_class::<TerminalSnapshot>()?;
    m.add("COLOR_KIND_NAMED", COLOR_KIND_NAMED)?;
    m.add("COLOR_KIND_INDEXED", COLOR_KIND_INDEXED)?;
    m.add("COLOR_KIND_RGB", COLOR_KIND_RGB)?;
    m.add("NAMED_FOREGROUND", NAMED_FOREGROUND)?;
    m.add("NAMED_BACKGROUND", NAMED_BACKGROUND)?;
    m.add("NAMED_CURSOR", NAMED_CURSOR)?;
    m.add("NAMED_DIM_BASE", NAMED_DIM_BASE)?;
    m.add("NAMED_BRIGHT_FOREGROUND", NAMED_BRIGHT_FOREGROUND)?;
    m.add("NAMED_DIM_FOREGROUND", NAMED_DIM_FOREGROUND)?;
    m.add("STYLE_BOLD", STYLE_BOLD)?;
    m.add("STYLE_DIM", STYLE_DIM)?;
    m.add("STYLE_ITALIC", STYLE_ITALIC)?;
    m.add("STYLE_UNDERLINE", STYLE_UNDERLINE)?;
    m.add("STYLE_DOUBLE_UNDERLINE", STYLE_DOUBLE_UNDERLINE)?;
    m.add("STYLE_UNDERCURL", STYLE_UNDERCURL)?;
    m.add("STYLE_STRIKEOUT", STYLE_STRIKEOUT)?;
    m.add("STYLE_INVERSE", STYLE_INVERSE)?;
    m.add("STYLE_HIDDEN", STYLE_HIDDEN)?;
    m.add("STYLE_WIDE", STYLE_WIDE)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn virtual_term_parses_rgb_and_plain_text() {
        let state = SharedState::new_virtual(40, 10, 100);
        state.feed(b"\x1b[38;2;255;128;0mHello\x1b[0m World\r\nLine 2");
        let snap = state.snapshot_data();
        assert_eq!(snap.cols, 40);
        assert_eq!(snap.rows, 10);
        assert!(!snap.alt_screen);
        let first_run = &snap.rows_runs[0][0];
        assert_eq!(first_run.2, "Hello");
        assert_eq!(first_run.3, (COLOR_KIND_RGB << 24) | (255 << 16) | (128 << 8));
        assert_eq!(state.export_plain_text(true), "Hello World\nLine 2");
    }

    #[test]
    fn alt_screen_and_search_work() {
        let state = SharedState::new_virtual(40, 5, 100);
        state.feed(b"alpha\r\nbeta\r\ngamma\r\ndelta\r\nepsilon\r\nzeta");
        let matches = state.search_text("ALPHA");
        assert_eq!(matches, vec![(0, 0, 5)]);
        state.feed(b"\x1b[?1049h\x1b[H\x1b[2JAltTUI");
        let snap = state.snapshot_data();
        assert!(snap.alt_screen);
        assert_eq!(state.export_plain_text(false), "AltTUI");
        state.feed(b"\x1b[?1049l");
        assert!(!state.snapshot_data().alt_screen);
    }
}
