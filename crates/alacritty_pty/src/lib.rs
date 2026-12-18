use std::collections::HashMap;
use std::ffi::OsString;
use std::io::{Read, Write};
use std::sync::mpsc::{self, SyncSender, TrySendError};
use std::sync::{Arc, Condvar, Mutex as StdMutex};
use std::thread::{self, JoinHandle};
use std::time::{Duration, Instant};

use alacritty_terminal::event::{Event, EventListener};
use alacritty_terminal::grid::Dimensions;
use alacritty_terminal::index::{Column, Line};
use alacritty_terminal::term::cell::Flags;
use alacritty_terminal::term::color::{COUNT as COLOR_COUNT, Colors};
use alacritty_terminal::term::{Config, Term, TermMode};
use alacritty_terminal::vte::ansi::{Color, CursorShape, NamedColor, Processor, Rgb};
use parking_lot::Mutex;
use portable_pty::{Child, ChildKiller, CommandBuilder, MasterPty, PtySize, native_pty_system};
use pyo3::exceptions::{PyRuntimeError, PyValueError};
use pyo3::prelude::*;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};

const MIN_COLUMNS: usize = 2;
const INPUT_QUEUE_CAPACITY: usize = 256;

const ANSI_16_RGB: [Rgb; 16] = [
    Rgb {
        r: 0x18,
        g: 0x1B,
        b: 0x20,
    },
    Rgb {
        r: 0xF3,
        g: 0x8B,
        b: 0xA8,
    },
    Rgb {
        r: 0x4F,
        g: 0xB3,
        b: 0xA4,
    },
    Rgb {
        r: 0xE5,
        g: 0xC0,
        b: 0x7B,
    },
    Rgb {
        r: 0x7A,
        g: 0xA2,
        b: 0xF7,
    },
    Rgb {
        r: 0xC6,
        g: 0x78,
        b: 0xDD,
    },
    Rgb {
        r: 0x56,
        g: 0xB6,
        b: 0xC2,
    },
    Rgb {
        r: 0xD0,
        g: 0xD7,
        b: 0xDE,
    },
    Rgb {
        r: 0x5B,
        g: 0x65,
        b: 0x70,
    },
    Rgb {
        r: 0xFF,
        g: 0x7B,
        b: 0x9C,
    },
    Rgb {
        r: 0x6F,
        g: 0xD6,
        b: 0xC5,
    },
    Rgb {
        r: 0xF5,
        g: 0xD3,
        b: 0x8E,
    },
    Rgb {
        r: 0x8F,
        g: 0xB5,
        b: 0xFF,
    },
    Rgb {
        r: 0xD9,
        g: 0x98,
        b: 0xEC,
    },
    Rgb {
        r: 0x7A,
        g: 0xD3,
        b: 0xDF,
    },
    Rgb {
        r: 0xF4,
        g: 0xF7,
        b: 0xFA,
    },
];

fn indexed_palette_rgb(index: usize, theme: ThemeRgb) -> Rgb {
    match index {
        0..=15 => ANSI_16_RGB[index],
        16..=231 => {
            let idx = index - 16;
            const STEPS: [u8; 6] = [0, 95, 135, 175, 215, 255];
            Rgb {
                r: STEPS[idx / 36],
                g: STEPS[(idx / 6) % 6],
                b: STEPS[idx % 6],
            }
        }
        232..=255 => {
            let v = (8 + (index - 232) * 10) as u8;
            Rgb { r: v, g: v, b: v }
        }
        256 => theme.fg,
        257 => theme.bg,
        258 => theme.cursor,
        _ => theme.fg,
    }
}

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

fn resolve_palette_rgb(index: usize, colors: &Colors, theme: ThemeRgb) -> Rgb {
    if index < COLOR_COUNT
        && let Some(rgb) = colors[index]
    {
        return rgb;
    }
    indexed_palette_rgb(index, theme)
}

fn fold_for_search(text: &str) -> String {
    let mut folded = String::with_capacity(text.len());
    for ch in text.chars() {
        for lower in ch.to_lowercase() {
            if lower == 'ς' {
                folded.push('σ');
            } else {
                folded.push(lower);
            }
        }
    }
    folded
}

#[cfg(unix)]
fn process_group_exists(pgid: i32) -> bool {
    if pgid <= 0 {
        return false;
    }
    let result = unsafe { libc::kill(-pgid, 0) };
    if result == 0 {
        return true;
    }
    std::io::Error::last_os_error().raw_os_error() != Some(libc::ESRCH)
}

fn join_with_timeout(handle: JoinHandle<()>, timeout: Duration) -> bool {
    let deadline = Instant::now() + timeout;
    while !handle.is_finished() {
        if Instant::now() >= deadline {
            return false;
        }
        thread::sleep(Duration::from_millis(10));
    }
    let _ = handle.join();
    true
}

fn wait_reader_done(reader_done: &Arc<(StdMutex<bool>, Condvar)>, timeout: Duration) -> bool {
    let (done_lock, done_cv) = &**reader_done;
    let guard = done_lock.lock().expect("reader_done poisoned");
    if *guard {
        true
    } else {
        let (after, _) = done_cv
            .wait_timeout_while(guard, timeout, |done| !*done)
            .expect("reader_done poisoned");
        *after
    }
}

enum PendingBridgeEvent {
    PtyWrite(String),
    ColorRequest(usize, Arc<dyn Fn(Rgb) -> String + Send + Sync + 'static>),
}

#[derive(Clone)]
struct BridgeEventProxy {
    pending_events: Arc<Mutex<Vec<PendingBridgeEvent>>>,
    theme_rgb: Arc<Mutex<ThemeRgb>>,
    title: Arc<Mutex<Option<String>>>,
}

impl BridgeEventProxy {
    fn new() -> Self {
        Self {
            pending_events: Arc::new(Mutex::new(Vec::new())),
            theme_rgb: Arc::new(Mutex::new(ThemeRgb::default())),
            title: Arc::new(Mutex::new(None)),
        }
    }

    fn take_events(&self) -> Vec<PendingBridgeEvent> {
        let mut guard = self.pending_events.lock();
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
                    self.pending_events
                        .lock()
                        .push(PendingBridgeEvent::PtyWrite(text));
                }
            }
            Event::ColorRequest(index, formatter) => {
                self.pending_events
                    .lock()
                    .push(PendingBridgeEvent::ColorRequest(index, formatter));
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

fn rgb_packed_value(Rgb { r, g, b }: Rgb) -> u32 {
    (COLOR_KIND_RGB << 24) | (u32::from(r) << 16) | (u32::from(g) << 8) | u32::from(b)
}

fn encode_color(color: Color, colors: &Colors) -> u32 {
    match color {
        Color::Named(named) => {
            let index = named as usize;
            if index < COLOR_COUNT
                && let Some(rgb) = colors[index]
            {
                return rgb_packed_value(rgb);
            }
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
        Color::Indexed(idx) => {
            if let Some(rgb) = colors[idx as usize] {
                return rgb_packed_value(rgb);
            }
            (COLOR_KIND_INDEXED << 24) | u32::from(idx)
        }
        Color::Spec(rgb) => rgb_packed_value(rgb),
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

#[cfg(windows)]
struct WinJobHandle(windows_sys::Win32::Foundation::HANDLE);

#[cfg(windows)]
unsafe impl Send for WinJobHandle {}

#[cfg(windows)]
unsafe impl Sync for WinJobHandle {}

#[cfg(windows)]
impl WinJobHandle {
    fn create_and_assign(pid: u32) -> Option<Self> {
        use windows_sys::Win32::Foundation::CloseHandle;
        use windows_sys::Win32::System::JobObjects::{
            AssignProcessToJobObject, CreateJobObjectW, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
            JOBOBJECT_EXTENDED_LIMIT_INFORMATION, JobObjectExtendedLimitInformation,
            SetInformationJobObject,
        };
        use windows_sys::Win32::System::Threading::{
            OpenProcess, PROCESS_SET_QUOTA, PROCESS_TERMINATE,
        };

        unsafe {
            let job = CreateJobObjectW(std::ptr::null(), std::ptr::null());
            if job.is_null() {
                return None;
            }
            let mut info: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = std::mem::zeroed();
            info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
            let info_ok = SetInformationJobObject(
                job,
                JobObjectExtendedLimitInformation,
                (&raw const info).cast(),
                std::mem::size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
            );
            if info_ok == 0 {
                CloseHandle(job);
                return None;
            }
            let proc = OpenProcess(PROCESS_SET_QUOTA | PROCESS_TERMINATE, 0, pid);
            if proc.is_null() {
                CloseHandle(job);
                return None;
            }
            let assigned = AssignProcessToJobObject(job, proc);
            CloseHandle(proc);
            if assigned == 0 {
                CloseHandle(job);
                return None;
            }
            Some(Self(job))
        }
    }

    fn terminate_all(&self) {
        use windows_sys::Win32::System::JobObjects::TerminateJobObject;
        unsafe {
            TerminateJobObject(self.0, 1);
        }
    }
}

#[cfg(windows)]
impl Drop for WinJobHandle {
    fn drop(&mut self) {
        use windows_sys::Win32::Foundation::CloseHandle;
        unsafe {
            CloseHandle(self.0);
        }
    }
}

struct SharedState {
    term: Mutex<Term<BridgeEventProxy>>,
    processor: Mutex<Processor>,
    proxy: BridgeEventProxy,
    input_tx: Mutex<Option<SyncSender<Vec<u8>>>>,
    master: Mutex<Option<Box<dyn MasterPty + Send>>>,
    killer: Mutex<Option<Box<dyn ChildKiller + Send + Sync>>>,
    pid: Mutex<Option<u32>>,
    #[cfg(unix)]
    pgid: Mutex<Option<i32>>,
    #[cfg(windows)]
    win_job: Mutex<Option<WinJobHandle>>,
    exit_code: Mutex<Option<i32>>,
    spawned: AtomicBool,
    running: AtomicBool,
    revision: AtomicU64,
    terminate_lock: Mutex<()>,
    reader_done: Arc<(StdMutex<bool>, Condvar)>,
}

fn drain_bridge_replies(proxy: &BridgeEventProxy, colors: &Colors, replies: &mut Vec<Vec<u8>>) {
    let events = proxy.take_events();
    if events.is_empty() {
        return;
    }
    let theme = *proxy.theme_rgb.lock();
    for event in events {
        match event {
            PendingBridgeEvent::PtyWrite(text) => {
                replies.push(text.into_bytes());
            }
            PendingBridgeEvent::ColorRequest(index, formatter) => {
                let rgb = resolve_palette_rgb(index, colors, theme);
                let reply = formatter(rgb);
                if !reply.is_empty() {
                    replies.push(reply.into_bytes());
                }
            }
        }
    }
}

impl SharedState {
    fn new_virtual(cols: usize, rows: usize, scrollback: usize) -> Self {
        let proxy = BridgeEventProxy::new();
        let config = Config {
            scrolling_history: scrollback,
            ..Config::default()
        };
        let dims = TermDimensions {
            columns: cols.max(MIN_COLUMNS),
            screen_lines: rows.max(1),
        };
        let term = Term::new(config, &dims, proxy.clone());
        Self {
            term: Mutex::new(term),
            processor: Mutex::new(Processor::new()),
            proxy,
            input_tx: Mutex::new(None),
            master: Mutex::new(None),
            killer: Mutex::new(None),
            pid: Mutex::new(None),
            #[cfg(unix)]
            pgid: Mutex::new(None),
            #[cfg(windows)]
            win_job: Mutex::new(None),
            exit_code: Mutex::new(None),
            spawned: AtomicBool::new(false),
            running: AtomicBool::new(false),
            revision: AtomicU64::new(1),
            terminate_lock: Mutex::new(()),
            reader_done: Arc::new((StdMutex::new(true), Condvar::new())),
        }
    }

    fn enqueue_write(&self, data: Vec<u8>) -> Result<(), &'static str> {
        if data.is_empty() {
            return Ok(());
        }
        let sender = self.input_tx.lock().as_ref().cloned();
        if let Some(tx) = sender {
            match tx.try_send(data) {
                Ok(()) => Ok(()),
                Err(TrySendError::Full(_)) => Err("PTY input buffer is full"),
                Err(TrySendError::Disconnected(_)) => Err("PTY writer has closed"),
            }
        } else if self.spawned.load(Ordering::Acquire) {
            Err("PTY writer has closed")
        } else {
            Ok(())
        }
    }

    fn feed(&self, data: &[u8]) {
        if data.is_empty() {
            return;
        }
        let replies = {
            let mut proc = self.processor.lock();
            let mut term = self.term.lock();
            let mut replies = Vec::new();
            // Flush replies immediately at OSC terminators so a query followed
            // by a palette override in the same buffer observes pre-override state.
            let mut start = 0usize;
            for (idx, &byte) in data.iter().enumerate() {
                if byte == 0x07 || byte == b'\\' || byte == 0x9c {
                    let end = idx + 1;
                    proc.advance(&mut *term, &data[start..end]);
                    drain_bridge_replies(&self.proxy, term.colors(), &mut replies);
                    start = end;
                }
            }
            if start < data.len() {
                proc.advance(&mut *term, &data[start..]);
                drain_bridge_replies(&self.proxy, term.colors(), &mut replies);
            }
            replies
        };
        for reply in replies {
            let _ = self.enqueue_write(reply);
        }
        self.revision.fetch_add(1, Ordering::Release);
    }

    fn resize(&self, cols: u16, rows: u16) {
        let clamped_cols = cols.max(MIN_COLUMNS as u16);
        let clamped_rows = rows.max(1);
        let cols_usize = usize::from(clamped_cols);
        let rows_usize = usize::from(clamped_rows);
        if let Some(master) = self.master.lock().as_ref() {
            let _ = master.resize(PtySize {
                rows: clamped_rows,
                cols: clamped_cols,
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
        let colors = term.colors();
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
                let fg = encode_color(cell.fg, colors);
                let bg = encode_color(cell.bg, colors);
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

    fn extract_selection_text(
        &self,
        start_line: usize,
        start_col: usize,
        end_line: usize,
        end_col: usize,
    ) -> String {
        let term = self.term.lock();
        let grid = term.grid();
        let cols = grid.columns();
        let rows = grid.screen_lines();
        let history_size = grid.history_size();
        let total = history_size + rows;
        if cols == 0 || total == 0 || start_line > end_line {
            return String::new();
        }

        let s_line = start_line.min(total - 1);
        let e_line = end_line.min(total - 1);
        let mut out_lines: Vec<String> = Vec::new();
        let mut acc = String::new();

        for abs_idx in s_line..=e_line {
            let line = Line(abs_idx as i32 - history_size as i32);
            let row = &grid[line];
            let wrapped = row[Column(cols - 1)].flags.contains(Flags::WRAPLINE);
            let c0 = if abs_idx == s_line {
                let mut start = start_col.min(cols);
                if start > 0
                    && start < cols
                    && row[Column(start)].flags.contains(Flags::WIDE_CHAR_SPACER)
                    && !row[Column(start)]
                        .flags
                        .contains(Flags::LEADING_WIDE_CHAR_SPACER)
                    && row[Column(start - 1)].flags.contains(Flags::WIDE_CHAR)
                {
                    start -= 1;
                }
                start
            } else {
                0
            };
            let c1 = if abs_idx == e_line {
                end_col.saturating_add(1).min(cols)
            } else {
                cols
            };

            let mut seg = String::new();
            for col in c0..c1 {
                let cell = &row[Column(col)];
                if cell.flags.contains(Flags::WIDE_CHAR_SPACER)
                    || cell.flags.contains(Flags::LEADING_WIDE_CHAR_SPACER)
                {
                    continue;
                }
                seg.push(cell.c);
                if let Some(extra) = cell.zerowidth() {
                    for &ch in extra {
                        seg.push(ch);
                    }
                }
            }
            let trim_this = !wrapped || abs_idx == e_line;
            if trim_this {
                let trimmed = seg.trim_end().len();
                seg.truncate(trimmed);
            }
            acc.push_str(&seg);
            if trim_this {
                out_lines.push(std::mem::take(&mut acc));
            }
        }
        if !acc.is_empty() {
            let trimmed = acc.trim_end().len();
            acc.truncate(trimmed);
            out_lines.push(acc);
        }
        out_lines.join("\n")
    }

    fn search_text(&self, query: &str) -> Vec<(usize, usize, usize)> {
        if query.is_empty() {
            return Vec::new();
        }
        let needle = fold_for_search(query);
        if needle.is_empty() {
            return Vec::new();
        }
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
            let mut lower = String::with_capacity(cols);
            let mut byte_to_cells: Vec<(usize, usize)> = Vec::with_capacity(cols);
            for col in 0..cols {
                let cell = &row[Column(col)];
                if cell.flags.contains(Flags::WIDE_CHAR_SPACER)
                    || cell.flags.contains(Flags::LEADING_WIDE_CHAR_SPACER)
                {
                    continue;
                }
                let cell_width = if cell.flags.contains(Flags::WIDE_CHAR) {
                    2
                } else {
                    1
                };
                let cell_end = (col + cell_width).min(cols);
                let mut cell_text = String::new();
                cell_text.push(cell.c);
                if let Some(extra) = cell.zerowidth() {
                    for &ch in extra {
                        cell_text.push(ch);
                    }
                }
                let folded = fold_for_search(&cell_text);
                for _ in 0..folded.len() {
                    byte_to_cells.push((col, cell_end));
                }
                lower.push_str(&folded);
            }

            let mut search_from = 0usize;
            while let Some(rel_pos) = lower[search_from..].find(&needle) {
                let abs_byte = search_from + rel_pos;
                let end_byte = abs_byte + needle.len() - 1;
                if let (Some(&(start_col, _)), Some(&(_, end_col))) =
                    (byte_to_cells.get(abs_byte), byte_to_cells.get(end_byte))
                {
                    let span = end_col.saturating_sub(start_col).max(1);
                    matches.push((abs_idx, start_col, span));
                }
                let step = needle.len().max(1);
                search_from = abs_byte.saturating_add(step);
                while search_from < lower.len() && !lower.is_char_boundary(search_from) {
                    search_from += 1;
                }
                if search_from >= lower.len() {
                    break;
                }
            }
        }
        matches
    }

    fn terminate_child(&self, grace_ms: u64) {
        let _term_guard = self.terminate_lock.lock();
        // Close the input queue so the writer thread exits cleanly.
        self.input_tx.lock().take();

        #[cfg(unix)]
        {
            let pgid_opt = *self.pgid.lock();
            if let Some(pgid) = pgid_opt
                && pgid > 0
                && process_group_exists(pgid)
            {
                unsafe {
                    libc::kill(-pgid, libc::SIGTERM);
                }
                let deadline = Instant::now() + Duration::from_millis(grace_ms);
                while (self.running.load(Ordering::Acquire) || process_group_exists(pgid))
                    && Instant::now() < deadline
                {
                    thread::sleep(Duration::from_millis(25));
                }
                if process_group_exists(pgid) {
                    unsafe {
                        libc::kill(-pgid, libc::SIGKILL);
                    }
                    let kill_deadline = Instant::now() + Duration::from_millis(250);
                    while process_group_exists(pgid) && Instant::now() < kill_deadline {
                        thread::sleep(Duration::from_millis(10));
                    }
                }
            }
            *self.pgid.lock() = None;
        }
        #[cfg(windows)]
        {
            let _ = grace_ms;
            if let Some(job) = self.win_job.lock().as_ref() {
                job.terminate_all();
            }
        }
        #[cfg(all(not(unix), not(windows)))]
        let _ = grace_ms;

        if self.running.load(Ordering::Acquire)
            && let Some(killer) = self.killer.lock().as_mut()
        {
            let _ = killer.kill();
        }
        // Release PTY master so any blocked reader sees hangup/EOF.
        self.master.lock().take();
    }
}

struct SpawnRollbackGuard {
    child: Option<Box<dyn Child + Send + Sync>>,
}

impl SpawnRollbackGuard {
    fn disarm(&mut self) -> Option<Box<dyn Child + Send + Sync>> {
        self.child.take()
    }
}

impl Drop for SpawnRollbackGuard {
    fn drop(&mut self) {
        if let Some(mut child) = self.child.take() {
            let _ = child.kill();
            let _ = child.wait();
        }
    }
}

#[pyclass]
pub struct PtySession {
    state: Arc<SharedState>,
    reader_thread: Option<JoinHandle<()>>,
    writer_thread: Option<JoinHandle<()>>,
    waiter_thread: Option<JoinHandle<()>>,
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

        let clamped_cols = cols.max(MIN_COLUMNS as u16);
        let clamped_rows = rows.max(1);

        let pty_system = native_pty_system();
        let pair = pty_system
            .openpty(PtySize {
                rows: clamped_rows,
                cols: clamped_cols,
                pixel_width: 0,
                pixel_height: 0,
            })
            .map_err(|e| PyRuntimeError::new_err(format!("Failed to open PTY: {e}")))?;

        let reader = pair
            .master
            .try_clone_reader()
            .map_err(|e| PyRuntimeError::new_err(format!("Failed to clone PTY reader: {e}")))?;
        let writer = pair
            .master
            .take_writer()
            .map_err(|e| PyRuntimeError::new_err(format!("Failed to open PTY writer: {e}")))?;

        let mut cmd = CommandBuilder::from_argv(argv.into_iter().map(OsString::from).collect());
        if let Some(env_map) = env {
            cmd.env_clear();
            for (k, v) in env_map {
                cmd.env(k, v);
            }
            if cmd.get_env("TERM").is_none() {
                cmd.env("TERM", "xterm-256color");
            }
            if cmd.get_env("COLORTERM").is_none() {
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

        let spawned = pair
            .slave
            .spawn_command(cmd)
            .map_err(|e| PyRuntimeError::new_err(format!("Failed to spawn process in PTY: {e}")))?;
        drop(pair.slave);

        let mut child_guard = SpawnRollbackGuard {
            child: Some(spawned),
        };
        let child_ref = child_guard
            .child
            .as_ref()
            .ok_or_else(|| PyRuntimeError::new_err("Missing child handle"))?;
        let killer = child_ref.clone_killer();
        let pid = child_ref.process_id();
        #[cfg(unix)]
        let pgid = pair.master.process_group_leader();

        let (input_tx, input_rx) = mpsc::sync_channel::<Vec<u8>>(INPUT_QUEUE_CAPACITY);

        let state = Arc::new(SharedState::new_virtual(
            usize::from(clamped_cols),
            usize::from(clamped_rows),
            scrollback,
        ));
        *state.input_tx.lock() = Some(input_tx);
        *state.master.lock() = Some(pair.master);
        *state.killer.lock() = Some(killer);
        *state.pid.lock() = pid;
        #[cfg(unix)]
        {
            *state.pgid.lock() = pgid.or_else(|| pid.map(|p| p as i32));
        }
        #[cfg(windows)]
        {
            let job = pid
                .and_then(WinJobHandle::create_and_assign)
                .ok_or_else(|| {
                    PyRuntimeError::new_err(
                        "Failed to create Windows Job Object for process tree containment",
                    )
                })?;
            *state.win_job.lock() = Some(job);
        }
        {
            let (done_lock, _) = &*state.reader_done;
            *done_lock.lock().expect("reader_done poisoned") = false;
        }
        state.spawned.store(true, Ordering::Release);
        state.running.store(true, Ordering::Release);

        let writer_state = Arc::clone(&state);
        let writer_thread = thread::Builder::new()
            .name("alacritty-pty-writer".to_string())
            .spawn(move || {
                let mut writer = writer;
                while let Ok(chunk) = input_rx.recv() {
                    if writer.write_all(&chunk).is_err() {
                        break;
                    }
                    let _ = writer.flush();
                }
                writer_state.input_tx.lock().take();
            })
            .map_err(|e| {
                PyRuntimeError::new_err(format!("Failed to start PTY writer thread: {e}"))
            })?;

        let reader_state = Arc::clone(&state);
        let reader_thread = match thread::Builder::new()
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
                let (done_lock, done_cv) = &*reader_state.reader_done;
                *done_lock.lock().expect("reader_done poisoned") = true;
                done_cv.notify_all();
            }) {
            Ok(handle) => handle,
            Err(e) => {
                state.input_tx.lock().take();
                let _ = join_with_timeout(writer_thread, Duration::from_millis(200));
                return Err(PyRuntimeError::new_err(format!(
                    "Failed to start PTY reader thread: {e}"
                )));
            }
        };

        let mut child = child_guard
            .disarm()
            .ok_or_else(|| PyRuntimeError::new_err("Missing child handle"))?;
        let waiter_state = Arc::clone(&state);
        let waiter_thread = match thread::Builder::new()
            .name("alacritty-pty-waiter".to_string())
            .spawn(move || {
                let code = match child.wait() {
                    Ok(status) => status.exit_code() as i32,
                    Err(_) => -1,
                };
                // Give the PTY reader a brief moment to flush remaining buffered output
                // on normal exits without blocking indefinitely if a grandchild keeps the fd.
                let (done_lock, done_cv) = &*waiter_state.reader_done;
                let guard = done_lock.lock().expect("reader_done poisoned");
                if !*guard {
                    let _ = done_cv
                        .wait_timeout_while(guard, Duration::from_millis(150), |done| !*done);
                } else {
                    drop(guard);
                }
                *waiter_state.exit_code.lock() = Some(code);
                waiter_state.running.store(false, Ordering::Release);
                waiter_state.input_tx.lock().take();
                #[cfg(unix)]
                {
                    let pgid_opt = *waiter_state.pgid.lock();
                    if let Some(pgid) = pgid_opt
                        && !process_group_exists(pgid)
                    {
                        *waiter_state.pgid.lock() = None;
                    }
                }
                waiter_state.revision.fetch_add(1, Ordering::Release);
            }) {
            Ok(handle) => handle,
            Err(e) => {
                state.terminate_child(200);
                let _ = join_with_timeout(writer_thread, Duration::from_millis(200));
                return Err(PyRuntimeError::new_err(format!(
                    "Failed to start PTY waiter thread: {e}"
                )));
            }
        };

        Ok(Self {
            state,
            reader_thread: Some(reader_thread),
            writer_thread: Some(writer_thread),
            waiter_thread: Some(waiter_thread),
        })
    }

    #[staticmethod]
    #[pyo3(signature = (cols=100, rows=30, scrollback=10000))]
    fn new_virtual(cols: u16, rows: u16, scrollback: usize) -> Self {
        Self {
            state: Arc::new(SharedState::new_virtual(
                usize::from(cols.max(MIN_COLUMNS as u16)),
                usize::from(rows.max(1)),
                scrollback,
            )),
            reader_thread: None,
            writer_thread: None,
            waiter_thread: None,
        }
    }

    fn feed_bytes(&self, data: &[u8]) {
        self.state.feed(data);
    }

    fn write_bytes(&self, py: Python<'_>, data: &[u8]) -> PyResult<()> {
        let owned = data.to_vec();
        let state = Arc::clone(&self.state);
        py.detach(move || state.enqueue_write(owned))
            .map_err(PyRuntimeError::new_err)
    }

    fn send_interrupt(&self, py: Python<'_>) -> PyResult<()> {
        self.write_bytes(py, &[0x03])
    }

    #[pyo3(signature = (grace_ms=1500))]
    fn terminate(&mut self, py: Python<'_>, grace_ms: u64) {
        let state = Arc::clone(&self.state);
        py.detach(move || {
            state.terminate_child(grace_ms);
        });
        if let Some(handle) = self.waiter_thread.take() {
            py.detach(move || {
                let _ = join_with_timeout(handle, Duration::from_millis(250));
            });
        }
        if let Some(handle) = self.writer_thread.take() {
            py.detach(move || {
                let _ = join_with_timeout(handle, Duration::from_millis(250));
            });
        }
        let reader_done = Arc::clone(&self.state.reader_done);
        let reader_finished =
            py.detach(move || wait_reader_done(&reader_done, Duration::from_millis(250)));
        if reader_finished && let Some(handle) = self.reader_thread.take() {
            py.detach(move || {
                let _ = handle.join();
            });
        } else {
            self.reader_thread.take();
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

    fn extract_selection_text(
        &self,
        start_line: usize,
        start_col: usize,
        end_line: usize,
        end_col: usize,
    ) -> String {
        self.state
            .extract_selection_text(start_line, start_col, end_line, end_col)
    }
}

impl Drop for PtySession {
    fn drop(&mut self) {
        let needs_terminate = self.state.running.load(Ordering::Acquire) || {
            #[cfg(unix)]
            {
                self.state.pgid.lock().is_some()
            }
            #[cfg(not(unix))]
            {
                false
            }
        };
        if needs_terminate {
            self.state.terminate_child(500);
        } else {
            self.state.input_tx.lock().take();
            self.state.master.lock().take();
        }
        if let Some(handle) = self.waiter_thread.take() {
            let _ = join_with_timeout(handle, Duration::from_millis(200));
        }
        if let Some(handle) = self.writer_thread.take() {
            let _ = join_with_timeout(handle, Duration::from_millis(200));
        }
        let finished = wait_reader_done(&self.state.reader_done, Duration::from_millis(200));
        if finished && let Some(handle) = self.reader_thread.take() {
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
    let ansi16: Vec<(u8, u8, u8)> = ANSI_16_RGB.iter().map(|c| (c.r, c.g, c.b)).collect();
    m.add("ANSI_16_RGB", ansi16)?;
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
        assert_eq!(
            first_run.3,
            (COLOR_KIND_RGB << 24) | (255 << 16) | (128 << 8)
        );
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

    #[test]
    fn min_columns_palette_query_unicode_search_and_selection() {
        // 1. MIN_COLUMNS clamped cleanly even when 1 column requested
        let narrow = SharedState::new_virtual(1, 4, 10);
        assert_eq!(narrow.snapshot_data().cols, MIN_COLUMNS);
        narrow.feed("界".as_bytes());

        // 2. OSC 4 palette query replies with requested palette color via input queue
        let (tx, rx) = mpsc::sync_channel::<Vec<u8>>(8);
        *narrow.input_tx.lock() = Some(tx);
        narrow.feed(b"\x1b]4;1;?\x07");
        let reply = rx.try_recv().expect("expected OSC 4 palette reply");
        assert!(String::from_utf8_lossy(&reply).contains("f3f3/8b8b/a8a8"));

        // 3. Unicode combining chars, case-folding expansion (İX), and wide char (界) search
        let uni = SharedState::new_virtual(20, 4, 10);
        uni.feed("e\u{0301} \u{0130}X 界".as_bytes());
        assert_eq!(uni.search_text("e\u{0301}"), vec![(0, 0, 1)]);
        assert_eq!(uni.search_text("x"), vec![(0, 3, 1)]);
        assert_eq!(uni.search_text("界"), vec![(0, 5, 2)]);

        // 4. Physical soft-wrapped selection extraction
        let wrapped = SharedState::new_virtual(20, 4, 10);
        wrapped.feed(b"abcdefghijklmnopqrstUV\r\nNEXT");
        assert_eq!(wrapped.extract_selection_text(1, 0, 1, 1), "UV");
        assert_eq!(wrapped.extract_selection_text(0, 18, 1, 1), "stUV");

        // 5. OSC 4 override updates both reply and snapshot RGB, then OSC 104 resets
        let pal = SharedState::new_virtual(20, 4, 10);
        let (ptx, prx) = mpsc::sync_channel::<Vec<u8>>(8);
        *pal.input_tx.lock() = Some(ptx);
        pal.feed(b"\x1b]4;1;#010203\x07\x1b[31mR\x1b]4;1;?\x07");
        let override_reply = prx.try_recv().expect("expected overridden OSC 4 reply");
        assert!(String::from_utf8_lossy(&override_reply).contains("0101/0202/0303"));
        let override_snap = pal.snapshot_data();
        assert_eq!(
            override_snap.rows_runs[0][0].3,
            (COLOR_KIND_RGB << 24) | (0x01 << 16) | (0x02 << 8) | 0x03
        );
        pal.feed(b"\x1b]104;1\x07\x1b]4;1;?\x07");
        let reset_reply = prx.try_recv().expect("expected reset OSC 4 reply");
        assert!(String::from_utf8_lossy(&reset_reply).contains("f3f3/8b8b/a8a8"));

        // Single-buffer query before override must observe the pre-override color
        pal.feed(b"\x1b]4;1;?\x07\x1b]4;1;#010203\x07\x1b]4;1;?\x07");
        let before_reply = prx
            .try_recv()
            .expect("expected pre-override reply in combined buffer");
        let after_reply = prx
            .try_recv()
            .expect("expected post-override reply in combined buffer");
        assert!(String::from_utf8_lossy(&before_reply).contains("f3f3/8b8b/a8a8"));
        assert!(String::from_utf8_lossy(&after_reply).contains("0101/0202/0303"));
        // Same ordering holds for split ESC-\ ST terminators across feeds
        pal.feed(b"\x1b]104;1\x07\x1b]4;1;?\x1b");
        pal.feed(b"\\\x1b]4;1;#040506\x1b\\\x1b]4;1;?\x07");
        let st_before = prx.try_recv().expect("expected pre-override ST reply");
        let st_after = prx.try_recv().expect("expected post-override ST reply");
        assert!(String::from_utf8_lossy(&st_before).contains("f3f3/8b8b/a8a8"));
        assert!(String::from_utf8_lossy(&st_after).contains("0404/0505/0606"));

        // 6. Selection starting on trailing wide spacer includes the wide glyph
        let wide_sel = SharedState::new_virtual(10, 2, 10);
        wide_sel.feed("界X".as_bytes());
        assert_eq!(wide_sel.extract_selection_text(0, 1, 0, 2), "界X");
        assert_eq!(wide_sel.extract_selection_text(0, 2, 0, 2), "X");

        // 7. Greek final sigma folds identically for query and cells
        let greek = SharedState::new_virtual(20, 2, 10);
        greek.feed("ΟΣ οσ ος".as_bytes());
        assert_eq!(
            greek.search_text("ΟΣ"),
            vec![(0, 0, 2), (0, 3, 2), (0, 6, 2)]
        );

        // 8. Spawned session rejects nonempty writes after writer closes; virtual/empty are ok
        let closed = SharedState::new_virtual(10, 2, 10);
        assert!(closed.enqueue_write(b"x".to_vec()).is_ok());
        closed.spawned.store(true, Ordering::Release);
        assert!(closed.enqueue_write(Vec::new()).is_ok());
        assert!(closed.enqueue_write(b"x".to_vec()).is_err());
    }
}
