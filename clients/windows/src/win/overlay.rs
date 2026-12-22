//! Echo: the Windows companion. Echo's glossy peach-pink-purple cloud-drop
//! rests by the mouse pointer while the agent thinks, flies to each click
//! target on an arc while the line runs (never before it: no added wait),
//! lands with a ripple, and shows the brain's label in a pill under it;
//! `say` text shows in a bubble beside it, and the end of the task shows a
//! check (done) or a stop.
//!
//! The window is layered, click-through, topmost, never activated and
//! excluded from screen capture, so the model never sees it and it never
//! takes a click or a key. It draws on its own thread; the session only
//! sends it messages.

use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::mpsc::{Receiver, RecvTimeoutError, Sender, TryRecvError, channel};
use std::sync::{Mutex, Once};
use std::time::{Duration, Instant};

use freefall_client_core::overlay::{Ink, Overlay};
mod ink;
use windows::Win32::Foundation::{HWND, LPARAM, LRESULT, POINT, WPARAM};
use windows::Win32::Graphics::Gdi::{GetMonitorInfoW, MONITOR_DEFAULTTONEAREST, MONITORINFO, MonitorFromPoint};
use windows::Win32::System::LibraryLoader::GetModuleHandleW;
use windows::Win32::UI::WindowsAndMessaging::{
    CURSORINFO, CopyIcon, CreateCursor, CreateWindowExW, DefWindowProcW, DestroyCursor, DestroyWindow,
    DispatchMessageW, GetCursorInfo, GetCursorPos, GetSystemMetrics, HCURSOR, HICON, HWND_TOPMOST, MSG,
    OCR_APPSTARTING, OCR_CROSS, OCR_HAND, OCR_IBEAM, OCR_NO, OCR_NORMAL, OCR_SIZEALL, OCR_SIZENESW, OCR_SIZENS,
    OCR_SIZENWSE, OCR_SIZEWE, OCR_UP, OCR_WAIT, PM_REMOVE, PeekMessageW, RegisterClassW, SM_CXCURSOR,
    SM_CXVIRTUALSCREEN, SM_CYCURSOR, SM_XVIRTUALSCREEN, SPI_SETCURSORS, SW_HIDE, SW_SHOWNOACTIVATE, SWP_NOACTIVATE,
    SWP_NOMOVE, SWP_NOSENDCHANGING, SWP_NOSIZE, SYSTEM_CURSOR_ID, SYSTEM_PARAMETERS_INFO_UPDATE_FLAGS, SetSystemCursor,
    SetWindowDisplayAffinity, SetWindowPos, ShowWindow, SystemParametersInfoW, TranslateMessage,
    WDA_EXCLUDEFROMCAPTURE, WNDCLASSW, WS_EX_LAYERED, WS_EX_NOACTIVATE, WS_EX_TOOLWINDOW, WS_EX_TOPMOST,
    WS_EX_TRANSPARENT, WS_POPUP,
};
use windows::core::{PCWSTR, w};
use windows_numerics::Matrix3x2;

use super::paint::{self, Palette, Pen, Rgba, Surface, v};

const CLASS: PCWSTR = w!("EchoCompanion");

pub fn parse_env_flag(val: Option<&str>) -> bool {
    matches!(
        val.map(|s| s.trim().to_ascii_lowercase()).as_deref(),
        Some("1" | "true" | "yes" | "on")
    )
}

/// Opt-in demo recording mode: when `ECHO_SHOW_OVERLAY_IN_CAPTURE=1`, the Drop
/// companion stays visible to screen recorders instead of setting
/// `WDA_EXCLUDEFROMCAPTURE`. Default stays excluded (false).
/// Safety confirmation pills (`confirm.rs`) are ALWAYS excluded regardless.
pub fn show_overlay_in_capture() -> bool {
    parse_env_flag(std::env::var("ECHO_SHOW_OVERLAY_IN_CAPTURE").ok().as_deref())
}

/// Hide the real Windows system cursor while Echo's pointer is actively
/// working/flying so the OS arrow never sits on top of Echo's cursor.
/// Enabled by default (opt-out with `ECHO_HIDE_CURSOR=0`); unconditionally
/// restores system cursors on pause, takeover, done, error, exit, and panic.
pub fn hide_cursor_while_working() -> bool {
    match std::env::var("ECHO_HIDE_CURSOR").ok().as_deref() {
        Some(v) => parse_env_flag(Some(v)),
        None => true,
    }
}

/// Kept for backwards compatibility with demo-mode tests.
pub fn hide_cursor_during_demo() -> bool {
    hide_cursor_while_working()
}

/// How long the Windows cursor stays hidden after a batch of clicks, waiting
/// for the next one: the brain says Listening while the planner thinks (up to
/// ~5 s). The end of the task, a pause, or the user moving the mouse shows it at once.
const BETWEEN_STEPS_S: f64 = 8.0;

static CURSOR_HIDDEN: AtomicBool = AtomicBool::new(false);

struct DemoCursorGuard {
    hidden: bool,
}

impl DemoCursorGuard {
    fn new() -> Self {
        static PANIC_HOOK: Once = Once::new();
        if hide_cursor_while_working() {
            PANIC_HOOK.call_once(|| {
                let prev = std::panic::take_hook();
                std::panic::set_hook(Box::new(move |info| {
                    restore_system_cursors();
                    prev(info);
                }));
            });
        }
        Self { hidden: false }
    }

    fn set_hidden(&mut self, hide: bool) {
        // `restore_system_cursors` can run on another thread (a pause, a label):
        // trust the global, or this guard thinks the cursor is still hidden and
        // never hides it again (2026-12-21: the Windows cursor stayed visible).
        if hide == self.hidden && hide == CURSOR_HIDDEN.load(Ordering::Acquire) {
            return;
        }
        if hide {
            if hide_system_cursors() {
                self.hidden = true;
            }
        } else {
            restore_system_cursors();
            mag_cursor(true); // again on this thread, in case the other one's call failed
            self.hidden = false;
        }
    }
}

impl Drop for DemoCursorGuard {
    fn drop(&mut self) {
        if self.hidden || CURSOR_HIDDEN.load(Ordering::Acquire) {
            restore_system_cursors();
            self.hidden = false;
        }
    }
}

/// Hide or show the cursor for every app. Swapping the system cursors misses programs that draw
/// their own (the Photoshop and Paint canvases: 2026-12-21, the cursor sat there for 3-12 s).
/// Windows shows it again by itself if this process ends.
fn mag_cursor(show: bool) {
    use windows::Win32::UI::Magnification::{MagInitialize, MagShowSystemCursor};
    static READY: std::sync::OnceLock<bool> = std::sync::OnceLock::new();
    // SAFETY: plain calls; loaded once and kept for the life of the process.
    unsafe {
        if *READY.get_or_init(|| MagInitialize().as_bool()) {
            let _ = MagShowSystemCursor(show);
        }
    }
}

fn hide_system_cursors() -> bool {
    // SAFETY: Win32 CreateCursor requires the exact system cursor dimensions
    // (GetSystemMetrics(SM_CXCURSOR) x SM_CYCURSOR, typically 32x32 on Win11).
    // A 1x1 mask fails on Windows 11, leaving the OS cursor visible on top of Echo's arrow.
    unsafe {
        let cx = GetSystemMetrics(SM_CXCURSOR).clamp(16, 128);
        let cy = GetSystemMetrics(SM_CYCURSOR).clamp(16, 128);
        let row_bytes = ((cx as usize) + 7) / 8;
        let len = row_bytes * (cy as usize);
        let and_mask = vec![0xFFu8; len];
        let xor_mask = vec![0x00u8; len];
        let Ok(blank) = CreateCursor(
            None,
            0,
            0,
            cx,
            cy,
            and_mask.as_ptr() as *const _,
            xor_mask.as_ptr() as *const _,
        ) else {
            return false;
        };
        // All 18 Windows system cursor IDs including HELP (32651), PEN (32631),
        // CD (32663), PIN (32671), PERSON (32672) so hovering Explorer files, links,
        // text fields, or tooltips never exposes a system cursor on top of Echo's arrow.
        let all_ids: [SYSTEM_CURSOR_ID; 18] = [
            OCR_NORMAL,
            OCR_IBEAM,
            OCR_WAIT,
            OCR_CROSS,
            OCR_UP,
            OCR_SIZENWSE,
            OCR_SIZENESW,
            OCR_SIZEWE,
            OCR_SIZENS,
            OCR_SIZEALL,
            OCR_NO,
            OCR_HAND,
            OCR_APPSTARTING,
            SYSTEM_CURSOR_ID(32651), // OCR_HELP (arrow + ?)
            SYSTEM_CURSOR_ID(32631), // OCR_PEN
            SYSTEM_CURSOR_ID(32663), // OCR_CD
            SYSTEM_CURSOR_ID(32671), // OCR_PIN (link/location)
            SYSTEM_CURSOR_ID(32672), // OCR_PERSON
        ];
        let mut ok = false;
        for id in all_ids {
            if let Ok(copy) = CopyIcon(HICON(blank.0))
                && SetSystemCursor(HCURSOR(copy.0), id).is_ok()
            {
                ok = true;
            }
        }
        let _ = DestroyCursor(blank);
        if ok {
            mag_cursor(false); // before the flag: a restore from another thread must see it to undo
            CURSOR_HIDDEN.store(true, Ordering::Release);
        }
        ok
    }
}

/// Immediately restores the user's configured Windows cursor scheme.
/// Safe to call from any thread (including instantly on mouse/key takeover).
pub fn restore_system_cursors() {
    if !CURSOR_HIDDEN.swap(false, Ordering::AcqRel) {
        return;
    }
    mag_cursor(true);
    // SAFETY: restores the user's configured Windows cursor scheme.
    unsafe {
        let _ = SystemParametersInfoW(SPI_SETCURSORS, 0, None, SYSTEM_PARAMETERS_INFO_UPDATE_FLAGS(0));
    }
}

/// Where the label pill's centre is on screen (global pixels) while the
/// companion shows: the Allow / Deny pill takes its place there, as on macOS.
pub static PILL_SPOT: Mutex<Option<(i32, i32)>> = Mutex::new(None);
/// Allow / Deny pills on screen: the label pill steps aside for them.
pub static CONFIRMS_OPEN: AtomicUsize = AtomicUsize::new(0);

enum Msg {
    Draw(Ink),
    Clear,
    Label(String, Option<String>),
    Fly(f64, f64),
    Say(String),
    Finish(bool),
    Quit,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum State {
    Idle,
    Thinking,
    Working,
    Waiting,
    Paused,
    Error,
    Done,
}

impl State {
    pub fn from_label(label: &str) -> State {
        match label {
            "Thinking" => State::Thinking,
            "Working" => State::Working,
            "Paused" => State::Paused,
            "Waiting for you" => State::Waiting,
            _ => State::Idle,
        }
    }
}

/// The pill's words for a label: never show a bare "Working" pill.
/// Shows "Thinking…" while waiting on the model, the actual step when acting,
/// "Paused - say continue" on takeover, or Done/Stopped/Waiting as appropriate.
pub fn label_text(label: &str, detail: Option<&str>) -> String {
    let clean_detail = detail
        .map(str::trim)
        .filter(|d| !d.is_empty() && !d.eq_ignore_ascii_case("working"));
    match State::from_label(label) {
        State::Working => clean_detail.map(|d| d.chars().take(28).collect()).unwrap_or_default(),
        State::Thinking => clean_detail
            .map(|d| d.chars().take(28).collect())
            .unwrap_or_else(|| "Thinking…".to_string()),
        State::Paused => clean_detail
            .map(|d| d.chars().take(32).collect())
            .unwrap_or_else(|| "Paused · say continue".to_string()),
        State::Idle => String::new(),
        _ => label.to_string(),
    }
}

/// The Drop's flight: a quadratic arc that always bows up the screen.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Flight {
    pub start: (f64, f64),
    pub control: (f64, f64),
    pub end: (f64, f64),
    pub duration: f64,
    pub t0: f64,
}

/// Seconds a flight takes. The click waits for the landing (`fly_to` returns
/// this), so it is quick: the real pointer never gets there first.
fn flight_secs(pts: f64) -> f64 {
    (pts / 5000.0).clamp(0.12, 0.22)
}

impl Flight {
    /// `k`: pixels per point, so distances follow the macOS numbers.
    pub fn plan(s: (f64, f64), t: (f64, f64), now: f64, k: f64) -> Flight {
        let (dx, dy) = (t.0 - s.0, t.1 - s.1);
        let d = dx.hypot(dy).max(0.001);
        let mid = ((s.0 + t.0) / 2.0, (s.1 + t.1) / 2.0);
        let mut n = (-dy / d, dx / d);
        if n.1 > 0.0 || (n.1 == 0.0 && n.0 > 0.0) {
            n = (-n.0, -n.1);
        }
        let pts = d / k;
        let lift = (pts * 0.22).min(110.0) * k;
        Flight {
            start: s,
            control: (mid.0 + n.0 * lift, mid.1 + n.1 * lift),
            end: t,
            duration: flight_secs(pts),
            t0: now,
        }
    }
    fn ease(u: f64) -> f64 {
        if u < 0.5 {
            4.0 * u * u * u
        } else {
            1.0 - (-2.0 * u + 2.0).powi(3) / 2.0
        }
    }
    fn progress(&self, t: f64) -> f64 {
        ((t - self.t0) / self.duration).clamp(0.0, 1.0)
    }
    pub fn finished(&self, t: f64) -> bool {
        t >= self.t0 + self.duration
    }
    fn point(&self, e: f64) -> (f64, f64) {
        let (a, b, c) = ((1.0 - e) * (1.0 - e), 2.0 * (1.0 - e) * e, e * e);
        (
            a * self.start.0 + b * self.control.0 + c * self.end.0,
            a * self.start.1 + b * self.control.1 + c * self.end.1,
        )
    }
    fn tangent(&self, e: f64) -> (f64, f64) {
        (
            2.0 * (1.0 - e) * (self.control.0 - self.start.0) + 2.0 * e * (self.end.0 - self.control.0),
            2.0 * (1.0 - e) * (self.control.1 - self.start.1) + 2.0 * e * (self.end.1 - self.control.1),
        )
    }
    /// Tip position, tilt (degrees) and scale at `t`.
    pub fn pose(&self, t: f64) -> ((f64, f64), f64, f64) {
        let u = self.progress(t);
        let e = Self::ease(u);
        let tan = self.tangent(e);
        let mut angle = tan.1.atan2(tan.0).to_degrees() + 135.0;
        while angle > 180.0 {
            angle -= 360.0;
        }
        while angle < -180.0 {
            angle += 360.0;
        }
        let w = (std::f64::consts::PI * u).sin();
        ((self.point(e)), (angle * w).clamp(-40.0, 40.0), 1.0 + 0.12 * w)
    }
    /// Trail dots behind the Drop: (point, diameter in points, opacity).
    fn trail(&self, t: f64) -> Vec<((f64, f64), f64, f64)> {
        if self.finished(t) {
            return Vec::new();
        }
        let n = 12;
        let mut out = Vec::new();
        for i in 1..=n {
            let at = t - i as f64 * 0.022;
            if at <= self.t0 {
                break;
            }
            let k = (i - 1) as f64 / (n - 1) as f64;
            out.push((
                self.point(Self::ease(self.progress(at))),
                7.0 - 6.0 * k,
                0.45 * (1.0 - k),
            ));
        }
        out
    }
}

/// Playful Echo thinking status words (English + Spanish), cycled every ~1.8 s
/// in a random non-repeating order with a soft cross-fade. Real step labels
/// immediately replace them while Echo is acting.
const ECHO_THINKING_EN: [&str; 40] = [
    "Thinking…",
    "Pondering…",
    "Scheming…",
    "Tinkering…",
    "Plotting…",
    "Brewing…",
    "Noodling…",
    "Figuring…",
    "Mapping it out…",
    "Connecting dots…",
    "Sketching…",
    "Untangling…",
    "Cooking…",
    "Wrangling…",
    "Calibrating…",
    "Crunching…",
    "Assembling…",
    "Hatching a plan…",
    "Sleuthing…",
    "Mulling…",
    "Conjuring…",
    "Orchestrating…",
    "Juggling…",
    "Decoding…",
    "Weaving…",
    "Puzzling…",
    "Polishing…",
    "Charting…",
    "Spinning up…",
    "Lining up shots…",
    "Sifting clues…",
    "Checking angles…",
    "Tracing paths…",
    "Connecting wires…",
    "Tuning gears…",
    "Reading the room…",
    "Sorting pieces…",
    "Focusing in…",
    "Drafting moves…",
    "Setting the stage…",
];

const ECHO_THINKING_ES: [&str; 20] = [
    "Pensando…",
    "Maquinando…",
    "Trasteando…",
    "Trazando el plan…",
    "Cocinando…",
    "Atando cabos…",
    "Calibrando…",
    "Descifrando…",
    "Orquestando…",
    "Tejiendo…",
    "Resolviendo…",
    "Puliendo…",
    "Afinando…",
    "Encajando piezas…",
    "Armando la jugada…",
    "Buscando el hilo…",
    "Calculando…",
    "Preparando…",
    "Enfocando…",
    "Revisando detalles…",
];

const THINK_CYCLE_S: f64 = 1.8;
const THINK_FADE_S: f64 = 0.28;

fn thinking_word_index(seed: u64, slot: usize, len: usize) -> usize {
    if len <= 1 {
        return 0;
    }
    // Deterministic permutation per block of `len` slots with no repeat across boundaries.
    let block = (slot / len) as u64;
    let pos = slot % len;
    let mut order: Vec<usize> = (0..len).collect();
    let mut rng = seed
        .wrapping_add(block.wrapping_mul(0x9E37_79B9_7F4A_7C15))
        .wrapping_mul(0xBF58_476D_1CE4_E5B9)
        ^ 0x94D0_49BB_1331_11EB;
    for i in (1..len).rev() {
        rng = rng.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
        let j = ((rng >> 33) as usize) % (i + 1);
        order.swap(i, j);
    }
    if block > 0 && pos < 2 {
        let prev_last = thinking_word_index(seed, slot - pos - 1, len);
        if order[0] == prev_last {
            order.swap(0, 1);
        }
    }
    order[pos]
}

/// What the companion shows; advanced every frame.
pub struct Model {
    pub state: State,
    pub text: String,
    pub tip: (f64, f64),
    velocity: (f64, f64),
    pub flight: Option<Flight>,
    /// The task ended: the Windows cursor comes back at once.
    ended: bool,
    ripple: Option<((f64, f64), f64)>,
    burst: Option<f64>,
    /// `(text, start_t, persistent)`: questions stay until replaced (never auto-fade);
    /// non-question statements stay until replaced or task done + ~6 s.
    bubble: Option<(String, f64, bool)>,
    bubble_expire_at: Option<f64>,
    last_change: f64,
    last_activity: f64,
    thinking_started: f64,
    thinking_seed: u64,
    thinking_spanish: bool,
    error_start: Option<f64>,
    pub shown: bool,
    hide_at: Option<f64>,
    tilt: f64,
    scale: f64,
    k: f64,
}

/// Where the tip rests from the pointer (points), as on macOS.
const REST: (f64, f64) = (24.0, 20.0);

/// Same words, ignoring case and punctuation, or one a cut-off start of the other.
fn same_words(a: &str, b: &str) -> bool {
    let norm = |s: &str| -> String {
        s.chars()
            .filter(|c| c.is_alphanumeric() || c.is_whitespace())
            .collect::<String>()
            .to_lowercase()
            .split_whitespace()
            .collect::<Vec<_>>()
            .join(" ")
    };
    let (a, b) = (norm(a), norm(b));
    if a.is_empty() || b.is_empty() {
        return false;
    }
    let (short, long) = if a.len() <= b.len() { (&a, &b) } else { (&b, &a) };
    long.starts_with(short.as_str()) && short.len() * 2 >= long.len()
}

impl Model {
    pub fn new(k: f64) -> Model {
        let seed = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_nanos() as u64)
            .unwrap_or(0xE0C0_2026);
        Model {
            state: State::Idle,
            text: String::new(),
            tip: (0.0, 0.0),
            velocity: (0.0, 0.0),
            flight: None,
            ended: true,
            ripple: None,
            burst: None,
            bubble: None,
            bubble_expire_at: None,
            last_change: 0.0,
            last_activity: 0.0,
            thinking_started: 0.0,
            thinking_seed: seed,
            thinking_spanish: false,
            error_start: None,
            shown: false,
            hide_at: None,
            tilt: 0.0,
            scale: 1.0,
            k,
        }
    }

    /// Returns `(current_word, Option<(prev_word, crossfade_0_to_1)>)` when cycling
    /// playful Thinking status words, or `None` when a concrete step/detail label is shown.
    pub fn thinking_display(&self, t: f64) -> Option<(&'static str, Option<(&'static str, f32)>)> {
        if self.state != State::Thinking || (self.text != "Thinking…" && self.text != "Pensando…") {
            return None;
        }
        let list: &[&str] = if self.thinking_spanish {
            &ECHO_THINKING_ES
        } else {
            &ECHO_THINKING_EN
        };
        let elapsed = (t - self.thinking_started).max(0.0);
        let slot = (elapsed / THINK_CYCLE_S).floor() as usize;
        let within = elapsed - (slot as f64) * THINK_CYCLE_S;
        let cur = list[thinking_word_index(self.thinking_seed, slot, list.len())];
        if slot > 0 && within < THINK_FADE_S {
            let prev = list[thinking_word_index(self.thinking_seed, slot - 1, list.len())];
            let fade = (within / THINK_FADE_S).clamp(0.0, 1.0) as f32;
            Some((cur, Some((prev, fade))))
        } else {
            Some((cur, None))
        }
    }

    fn appear(&mut self, pointer: (f64, f64)) {
        if !self.shown {
            self.shown = true;
            self.tip = (pointer.0 + REST.0 * self.k, pointer.1 + REST.1 * self.k);
            self.velocity = (0.0, 0.0);
        }
        self.hide_at = None;
    }

    pub fn label(&mut self, label: &str, detail: Option<&str>, now: f64, pointer: (f64, f64)) {
        let s = State::from_label(label);
        if s == State::Idle {
            // Listening / idle: never show a 'Thinking' pill while idle.
            self.state = State::Idle;
            self.text.clear();
            // Questions stay visible until the user answers or a new step starts!
            if let Some((_, _, persistent)) = &self.bubble {
                if *persistent {
                    self.hide_at = None;
                    return;
                }
                // Non-question speech bubble lingers ~6 s after task ends.
                let until = now + 6.0;
                self.bubble_expire_at = Some(until);
                self.hide_at = Some(until + 0.45);
                return;
            }
            if self.shown && self.hide_at.is_none() {
                self.hide_at = Some(now + 1.2);
            }
            return;
        }
        self.appear(pointer);
        // Starting a real step or model call replaces any previous speech bubble
        // so ONLY ONE bubble or status pill is ever shown next to the arrow.
        // A label change alone never wipes Echo's message: the bubble stays until
        // Echo acts (fly), says something new, or the user takes over (Paused).
        // Wiping it on every Thinking/Working label made the text flicker away and
        // come back half-typed.
        let real_step = s == State::Working && detail.map(str::trim).is_some_and(|d| !d.is_empty());
        let answered = s == State::Thinking && matches!(self.bubble, Some((_, _, true)));
        if s == State::Paused || real_step || answered {
            self.bubble = None;
            self.bubble_expire_at = None;
        }
        let mut effective_detail = detail;
        if s == State::Thinking {
            if let Some(d) = detail.map(str::trim) {
                if d.eq_ignore_ascii_case("es") {
                    self.thinking_spanish = true;
                    effective_detail = None;
                } else if d.eq_ignore_ascii_case("en") {
                    self.thinking_spanish = false;
                    effective_detail = None;
                }
            }
        }
        self.set(s, label_text(label, effective_detail), now);
    }

    fn set(&mut self, s: State, text: String, now: f64) {
        if s != self.state {
            self.last_change = now;
            if s == State::Thinking {
                self.thinking_started = now;
                self.thinking_seed = self
                    .thinking_seed
                    .wrapping_mul(6364136223846793005)
                    .wrapping_add(1442695040888963407 ^ (now.to_bits()));
            }
        }
        self.last_activity = now;
        self.state = s;
        self.text = text;
        self.error_start = (s == State::Error).then_some(now);
        if s == State::Done {
            self.burst = Some(now);
        }
    }

    pub fn fly(&mut self, target: (f64, f64), now: f64, pointer: (f64, f64)) {
        self.appear(pointer);
        // Acting replaces any lingering speech bubble.
        self.bubble = None;
        self.bubble_expire_at = None;
        self.last_activity = now;
        self.flight = Some(Flight::plan(self.tip, target, now, self.k));
    }

    pub fn say(&mut self, text: &str, now: f64, pointer: (f64, f64)) {
        let trimmed = text.trim();
        if trimmed.is_empty() {
            return;
        }
        self.appear(pointer);
        let is_question = trimmed.ends_with('?') || trimmed.ends_with('？');
        let text: String = trimmed.chars().take(400).collect();
        // The same words often arrive twice (spoken line + transcript): keep the
        // bubble as it is instead of restarting the type-on.
        // Nor when they differ only in case, punctuation or a cut-off end
        // (the answer, then the same answer as the task's done reply).
        let (text, start) = match &self.bubble {
            Some((old, started, _)) if same_words(old, &text) => {
                let longer = if text.chars().count() > old.chars().count() { text } else { old.clone() };
                (longer, *started)
            }
            _ => (text, now),
        };
        self.bubble = Some((text, start, is_question));
        if is_question {
            // Question waiting for user: stays indefinitely until answered/replaced,
            // and never shows a Thinking pill underneath.
            self.state = State::Waiting;
            self.text.clear();
            self.bubble_expire_at = None;
            self.hide_at = None;
        } else {
            // Answer or completion message: stays until replaced or ~6 s after task done.
            let until = now + 6.0;
            self.bubble_expire_at = Some(until);
            if matches!(self.state, State::Idle | State::Done | State::Thinking) {
                self.state = State::Idle;
                self.text.clear();
                self.hide_at = Some(until + 0.45);
            }
        }
    }

    pub fn finish(&mut self, ok: bool, now: f64) {
        if !self.shown {
            return;
        }
        if let Some((_, _, persistent)) = &self.bubble {
            if *persistent {
                self.ended = true;
                return; // Never dismiss a question that is waiting on the user
            }
            let until = now + 6.0;
            self.bubble_expire_at = Some(until);
            self.hide_at = Some(until + 0.45);
            // Not working any more: the Windows cursor comes back while the answer shows.
            self.state = State::Idle;
            self.text.clear();
            self.ended = true;
            return;
        }
        self.ended = true;
        if ok {
            self.set(State::Done, "Done".into(), now);
        } else {
            self.set(State::Error, "Stopped".into(), now);
        }
        self.hide_at = Some(now + if ok { 1.0 } else { 1.4 });
    }

    /// The bubble's text so far and its opacity (type-on 22 ms a character, capped
    /// at 0.9 s). Persistent questions never auto-fade; non-question bubbles stay
    /// until `bubble_expire_at` (~6 s after completion) or until replaced by a new step.
    fn bubble_at(&self, t: f64) -> Option<(String, f64)> {
        let (text, start, persistent) = self.bubble.as_ref()?;
        let n = text.chars().count().max(1);
        let per = (0.9 / n as f64).min(0.022);
        let visible = (((t - start) / per).max(0.0) as usize).min(n);
        if *persistent {
            return Some((text.chars().take(visible).collect(), 1.0));
        }
        let fade_start = self.bubble_expire_at.unwrap_or(f64::INFINITY);
        let opacity = if t < fade_start {
            1.0
        } else {
            1.0 - (t - fade_start) / 0.4
        };
        (opacity > 0.0).then(|| (text.chars().take(visible).collect(), opacity))
    }

    /// One frame step. Returns false once nothing is left to show.
    pub fn advance(&mut self, pointer: (f64, f64), t: f64, dt: f64) -> bool {
        if let Some(f) = self.flight {
            let (p, tilt, scale) = f.pose(t);
            self.tip = p;
            self.tilt = tilt;
            self.scale = scale;
            if f.finished(t) {
                self.flight = None;
                self.tilt = 0.0;
                self.scale = 1.0;
                self.ripple = Some((f.end, t));
                self.velocity = (0.0, 0.0);
            }
        } else if !matches!(self.state, State::Working | State::Waiting | State::Paused) {
            // A damped spring toward the pointer's rest offset.
            let target = (pointer.0 + REST.0 * self.k, pointer.1 + REST.1 * self.k);
            let (k, damp) = (120.0, 2.0 * 120f64.sqrt() * 0.72);
            let a = (
                k * (target.0 - self.tip.0) - damp * self.velocity.0,
                k * (target.1 - self.tip.1) - damp * self.velocity.1,
            );
            self.velocity = (self.velocity.0 + a.0 * dt, self.velocity.1 + a.1 * dt);
            self.tip = (self.tip.0 + self.velocity.0 * dt, self.tip.1 + self.velocity.1 * dt);
        }
        if self.ripple.is_some_and(|(_, at)| t - at > 0.6) {
            self.ripple = None;
        }
        if self.burst.is_some_and(|b| t - b > 0.7) {
            self.burst = None;
        }
        if self.bubble.is_some() && self.bubble_at(t).is_none() {
            self.bubble = None;
            self.bubble_expire_at = None;
        }
        if self.hide_at.is_some_and(|h| t >= h) {
            self.shown = false;
            self.hide_at = None;
            self.state = State::Idle;
            self.text.clear();
            self.bubble = None;
            self.bubble_expire_at = None;
            self.flight = None;
        }
        self.shown
    }

    /// Something moves this frame (draw at 60 a second, else 30).
    pub fn busy(&self) -> bool {
        self.flight.is_some() || self.ripple.is_some() || self.burst.is_some() || self.bubble.is_some()
    }
}

/// Window size in points; the body's centre sits at `BODY` inside it.
const WIN: (f32, f32) = (600.0, 380.0);
/// Echo: per-frame (work ms, frame time ms) while Some, for the pacing probe.
static FRAME_LOG: Mutex<Option<Vec<(f64, f64)>>> = Mutex::new(None);
const BODY: (f32, f32) = (300.0, 190.0);

fn body_colors(p: &Palette, s: State) -> [Rgba; 3] {
    // Echo's cursor arrow ALWAYS stays in the peach -> pink -> purple gradient.
    // Paused/Waiting dims the arrow to ~60% so Echo's paused state feels calm.
    // Always the same full pink shade, in every state.
    let _ = s;
    [p.canopy_hi, p.canopy, p.canopy_deep]
}

/// Opt-in flag to re-enable the pink/purple glow halo (`ECHO_SCREEN_GLOW=1`).
/// Default OFF so long sessions stay clean: presence is shown by the arrow cursor + label pill only.
pub fn screen_glow_enabled() -> bool {
    matches!(
        std::env::var("ECHO_SCREEN_GLOW").ok().as_deref().map(str::trim),
        Some("1" | "true" | "TRUE" | "yes")
    )
}

fn glow(p: &Palette, s: State) -> (Rgba, f32, f32) {
    match s {
        State::Waiting | State::Paused => (p.canopy.alpha(0.24), 6.0, 3.5),
        State::Error => (p.canopy.alpha(0.36), 7.0, 4.0),
        State::Done => (p.canopy.alpha(0.42), 7.5, 4.0),
        State::Working => (p.canopy.alpha(0.50), 9.5, 5.0),
        _ => (p.canopy.alpha(0.38), 6.5, 3.5),
    }
}

/// Monitor work area in physical desktop pixels (excludes taskbar, multi-monitor aware).
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct WorkArea {
    pub left: f32,
    pub top: f32,
    pub right: f32,
    pub bottom: f32,
}

impl WorkArea {
    pub fn for_point(pt: (f64, f64)) -> WorkArea {
        // SAFETY: plain GDI monitor query.
        unsafe {
            let m = MonitorFromPoint(
                POINT {
                    x: pt.0.round() as i32,
                    y: pt.1.round() as i32,
                },
                MONITOR_DEFAULTTONEAREST,
            );
            let mut info = MONITORINFO {
                cbSize: std::mem::size_of::<MONITORINFO>() as u32,
                ..Default::default()
            };
            if GetMonitorInfoW(m, &mut info).as_bool() {
                let r = info.rcWork;
                return WorkArea {
                    left: r.left as f32,
                    top: r.top as f32,
                    right: r.right as f32,
                    bottom: r.bottom as f32,
                };
            }
            let x = GetSystemMetrics(SM_XVIRTUALSCREEN) as f32;
            let w = GetSystemMetrics(SM_CXVIRTUALSCREEN) as f32;
            WorkArea {
                left: x,
                top: 0.0,
                right: x + w.max(1920.0),
                bottom: 1040.0,
            }
        }
    }
}

/// Place a speech bubble beside arrow center `(gx, gy)` inside monitor `work` with `margin`.
/// Default: to the right of the arrow; flips left if it overflows right edge; shifts/flips
/// vertically so it stays strictly within `[work.top + margin, work.bottom - margin]`.
/// Returns `(global_bx, global_by, flipped_left)`.
pub fn place_bubble(
    gx: f32,
    gy: f32,
    bw: f32,
    bh: f32,
    gap: f32,
    tail: f32,
    margin: f32,
    work: WorkArea,
) -> (f32, f32, bool) {
    let min_x = work.left + margin;
    let max_x = (work.right - margin - bw).max(min_x);
    let min_y = work.top + margin;
    let max_y = (work.bottom - margin - bh).max(min_y);

    let right_x = gx + gap + tail;
    let left_x = gx - gap - tail - bw;
    let flip = right_x + bw > work.right - margin && left_x >= min_x;
    let raw_x = if flip { left_x } else { right_x };
    let bx = raw_x.clamp(min_x, max_x);

    let centered_y = gy - bh / 2.0;
    let raw_y = if centered_y + bh > work.bottom - margin {
        // Near bottom/taskbar: lift bubble cleanly above the bottom edge.
        (gy - bh - gap * 0.5).min(max_y)
    } else if centered_y < min_y {
        // Near top edge: drop bubble cleanly below the top edge.
        (gy + gap * 0.5).max(min_y)
    } else {
        centered_y
    };
    let by = raw_y.clamp(min_y, max_y);
    (bx, by, flip || bx + bw * 0.5 < gx)
}

/// Place the status pill below arrow center `(gx, gy)`, flipping above if it would hit
/// the taskbar/bottom edge, and clamping cleanly inside `work` with `margin`.
/// Returns `(global_px, global_py)`.
pub fn place_pill(
    gx: f32,
    gy: f32,
    pw: f32,
    ph: f32,
    below_dy: f32,
    above_dy: f32,
    margin: f32,
    work: WorkArea,
) -> (f32, f32) {
    let min_x = work.left + margin;
    let max_x = (work.right - margin - pw).max(min_x);
    let min_y = work.top + margin;
    let max_y = (work.bottom - margin - ph).max(min_y);

    let px = (gx - pw / 2.0).clamp(min_x, max_x);
    let below_y = gy + below_dy - ph / 2.0;
    let py = if below_y + ph > work.bottom - margin {
        (gy - above_dy - ph / 2.0).clamp(min_y, max_y)
    } else {
        below_y.clamp(min_y, max_y)
    };
    (px, py)
}

/// If the arrow is idle right next to an edge/corner where a long bubble would be cramped,
/// return a gentle nearby park target shifted toward the monitor's center (with a small
/// deterministic organic jitter so Echo never parks at the exact same pixel every time).
pub fn idle_park_target(tip: (f64, f64), work: WorkArea, k: f64, seed: u64) -> Option<(f64, f64)> {
    let edge_x = 110.0 * k;
    let edge_y = 90.0 * k;
    let near_left = (tip.0 as f32) < work.left + edge_x as f32;
    let near_right = (tip.0 as f32) > work.right - edge_x as f32;
    let near_top = (tip.1 as f32) < work.top + edge_y as f32;
    let near_bottom = (tip.1 as f32) > work.bottom - edge_y as f32;
    if !(near_left || near_right || near_top || near_bottom) {
        return None;
    }
    let mcx = (work.left + work.right) as f64 * 0.5;
    let mcy = (work.top + work.bottom) as f64 * 0.5;
    let jitter_x = (((seed & 0xFF) as f64 / 255.0) - 0.5) * 36.0 * k;
    let jitter_y = ((((seed >> 8) & 0xFF) as f64 / 255.0) - 0.5) * 28.0 * k;
    let mut tx = tip.0;
    let mut ty = tip.1;
    if near_left || near_right {
        tx = tip.0 + (mcx - tip.0).signum() * (110.0 * k) + jitter_x;
    }
    if near_top || near_bottom {
        ty = tip.1 + (mcy - tip.1).signum() * (85.0 * k) + jitter_y;
    }
    let pad = 48.0 * k;
    tx = tx.clamp(work.left as f64 + pad, (work.right as f64 - pad).max(work.left as f64 + pad));
    ty = ty.clamp(work.top as f64 + pad, (work.bottom as f64 - pad).max(work.top as f64 + pad));
    Some((tx, ty))
}

/// Draw one frame. `origin`: the window's top-left in global pixels.
fn render(pen: &Pen, m: &Model, pal: &Palette, origin: (f64, f64), t: f64, work: WorkArea) -> Result<(), String> {
    let k = m.k as f32;
    let local = |g: (f64, f64)| ((g.0 - origin.0) as f32, (g.1 - origin.1) as f32);
    // Body centre: the tip sits at (3, 3) of the 28-point box, the body at (16, 16).
    let (tx, ty) = local(m.tip);
    let (cx, cy) = (tx + 13.0 * k, ty + 13.0 * k);

    // Trail and ripple.
    if let Some(f) = &m.flight {
        let trail = f.trail(t);
        let len = trail.len().max(1) as f32;
        for (i, (pt, size, alpha)) in trail.into_iter().enumerate() {
            let (x, y) = local(pt);
            let u = i as f32 / (len - 1.0).max(1.0);
            let tint = if u < 0.5 {
                pal.canopy_hi.mix(pal.canopy, u * 2.0)
            } else {
                pal.canopy.mix(pal.canopy_deep, (u - 0.5) * 2.0)
            };
            pen.circle(
                x + 13.0 * k,
                y + 13.0 * k,
                size as f32 * k / 2.0,
                pen.solid(tint.alpha(alpha as f32)),
            );
        }
    }
    if let Some((pt, at)) = m.ripple {
        let q = ((t - at) / 0.6).max(0.0) as f32;
        let (x, y) = local(pt);
        let r = 13.0 * k * (0.4 + 1.2 * q);
        let fade = (1.0 - q).max(0.0);
        pen.ring(x, y, r + 2.0 * k, pal.canopy_deep.alpha(0.30 * fade), 1.4 * k);
        pen.ring(x, y, r, pal.canopy.alpha(0.75 * fade), 2.0 * k);
    }

    // The Drop: soft glow + contact shadow, cloud-drop body, specular gloss, contrast rim, glyph.
    let breath = if m.flight.is_none() && t - m.last_change > 2.0 {
        (1.0 - (std::f64::consts::TAU * (t - m.last_change - 2.0) / 3.6).cos()) / 2.0
    } else {
        0.0
    } as f32;
    let shake = match m.error_start {
        Some(e) if t - e < 0.4 => {
            (6.0 * ((t - e) / 0.4 * 3.0 * std::f64::consts::TAU).sin() * (1.0 - (t - e) / 0.4)) as f32
        }
        _ => 0.0,
    };
    if screen_glow_enabled() {
        let (gc, gr, gy) = glow(pal, m.state);
        pen.circle(
            cx,
            cy + gy * k,
            (9.5 + gr * 1.55) * k,
            pen.radial(
                v(cx, cy + gy * k),
                (9.5 + gr * 1.55) * k,
                (9.5 + gr * 1.55) * k,
                &[(0.0, gc), (0.45, gc.alpha(0.55)), (1.0, gc.alpha(0.0))],
            ),
        );
    }
    // Subtle dark contact shadow under the body so the cloud-drop lifts cleanly off pure white.
    if !pal.dark {
        pen.circle(
            cx,
            cy + 2.5 * k,
            12.5 * k,
            pen.radial(
                v(cx, cy + 2.5 * k),
                12.5 * k,
                12.5 * k,
                &[
                    (0.0, Rgba::hex(0x241436, 0.16)),
                    (0.55, Rgba::hex(0x241436, 0.06)),
                    (1.0, Rgba::hex(0x241436, 0.0)),
                ],
            ),
        );
    }
    let s = m.scale as f32 * (1.0 + 0.035 * breath);
    let center = v(cx, cy);
    let (x0, y0) = (cx - 16.0 * k, cy - 16.0 * k);
    pen.transform(
        Matrix3x2::scale_around(s, s, center)
            * Matrix3x2::rotation_around(m.tilt as f32, center)
            * Matrix3x2::translation(shake * k, -1.5 * breath * k),
    );
    if let Some(geo) = paint::drop_path(pen, x0, y0, k) {
        // Soft cursor-shaped drop shadow lifted slightly down-right.
        if let Some(shadow_geo) = paint::drop_path(pen, x0 + 0.7 * k, y0 + 2.1 * k, k) {
            let shadow_col = Rgba::hex(0x160C24, if pal.dark { 0.42 } else { 0.22 });
            pen.fill(&shadow_geo, pen.solid(shadow_col));
            pen.stroke(&shadow_geo, pen.solid(shadow_col.alpha(if pal.dark { 0.24 } else { 0.12 })), 2.6 * k);
        }
        // Subtle dark outer hairline behind the crisp white outline so the arrow stays razor-sharp on pure white AND black.
        let outer_rim = Rgba::hex(0x1F1030, if pal.dark { 0.42 } else { 0.26 });
        pen.stroke(&geo, pen.solid(outer_rim), 3.1 * k);

        let [a, b, c] = body_colors(pal, m.state);
        pen.fill(
            &geo,
            pen.linear(
                v(x0 + 3.0 * k, y0 + 3.0 * k),
                v(x0 + 20.5 * k, y0 + 23.0 * k),
                &[(0.0, a), (0.50, b), (1.0, c)],
            ),
        );
        // Subtle glossy diagonal specular highlight along the upper-left bevel of the cursor.
        let gloss = if matches!(m.state, State::Paused | State::Waiting) { 0.30 } else { 0.48 };
        pen.fill(
            &geo,
            pen.linear(
                v(x0 + 4.0 * k, y0 + 4.0 * k),
                v(x0 + 16.0 * k, y0 + 17.0 * k),
                &[
                    (0.0, Rgba(1.0, 1.0, 1.0, gloss)),
                    (0.42, Rgba(1.0, 1.0, 1.0, gloss * 0.22)),
                    (0.75, Rgba(1.0, 1.0, 1.0, 0.0)),
                ],
            ),
        );
        if m.state == State::Thinking {
            // The shimmer: a soft light band sweeping across every 1.1 s.
            let phase = ((t % 1.1) / 1.1) as f32;
            let bx = x0 - 10.0 * k + 46.0 * k * phase;
            pen.fill(
                &geo,
                pen.linear(
                    v(bx - 7.0 * k, y0),
                    v(bx + 7.0 * k, y0 + 6.0 * k),
                    &[
                        (0.0, Rgba(1.0, 1.0, 1.0, 0.0)),
                        (0.45, Rgba(1.0, 1.0, 1.0, 0.56)),
                        (0.7, pal.sky.alpha(0.32)),
                        (1.0, Rgba(1.0, 1.0, 1.0, 0.0)),
                    ],
                ),
            );
        }
        // Crisp white cursor outline (dimmed softly when paused/waiting).
        // No badges or icons on/inside the arrow: states are shown cleanly by
        // the label pill and subtle glow only.
        let rim_a = if pal.dark {
            0.94
        } else {
            0.98
        };
        pen.stroke(&geo, pen.solid(Rgba(1.0, 1.0, 1.0, rim_a)), 1.75 * k);
    }
    pen.transform(Matrix3x2::identity());
    if let Some(b) = m.burst {
        let q = ((t - b) / 0.6) as f32;
        if q < 1.0 {
            pen.ring(
                cx,
                cy,
                11.0 * k * (0.6 + 1.6 * q),
                pal.landed.alpha(0.5 * (1.0 - q)),
                2.0 * k,
            );
        }
    }

    // ONLY ONE bubble or pill at a time next to the arrow:
    // when Echo is saying/asking something, show ONLY the speech bubble and hide the status pill.
    let active_bubble = m.bubble_at(t);
    let edge_margin = 16.0 * k;
    let gx = origin.0 as f32 + cx;
    let gy = origin.1 as f32 + cy;
    if let Some((shown, opacity)) = active_bubble {
        let o = opacity as f32;
        let body = paint::text(
            if shown.is_empty() { " " } else { &shown },
            13.5 * k,
            500,
            216.0 * k,
            true,
        )?;
        let (pad_v, pad_h, tail, gap) = (9.0 * k, 12.0 * k, 8.0 * k, 16.0 * k);
        let w = body.width.max(8.0 * k) + 2.0 * pad_h;
        let h = body.height + 2.0 * pad_v;
        let lift = 4.0 * k * (1.0 - o);
        let (gbx, gby, flip) = place_bubble(gx, gy, w, h, gap, tail, edge_margin, work);
        let bx = gbx - origin.0 as f32;
        let by = gby - origin.1 as f32 - lift;
        let tip_x = if flip { cx - gap } else { cx + gap };
        pen.shadow(bx, by, w, h, 14.0 * k, k);
        let surface = pal.surface.alpha(o);
        pen.round_rect(bx, by, w, h, 14.0 * k, pen.solid(surface));
        let side = if flip { bx + w } else { bx };
        let tail_y = (cy - lift).clamp(by + 16.0 * k, (by + h - 16.0 * k).max(by + 16.0 * k));
        if let Some(tail_geo) = pen.path(|s| unsafe {
            s.BeginFigure(
                v(side, tail_y - 6.0 * k),
                windows::Win32::Graphics::Direct2D::Common::D2D1_FIGURE_BEGIN_FILLED,
            );
            s.AddLine(v(tip_x, tail_y));
            s.AddLine(v(side, tail_y + 6.0 * k));
            s.EndFigure(windows::Win32::Graphics::Direct2D::Common::D2D1_FIGURE_END_CLOSED);
        }) {
            pen.fill(&tail_geo, pen.solid(surface));
        }
        pen.round_rect_line(bx, by, w, h, 14.0 * k, pal.hairline.alpha(o), 1.0);
        pen.text(&body, bx + pad_h, by + pad_v, pen.solid(pal.ink.alpha(o)));
    } else if m.state != State::Idle && !m.text.is_empty() && CONFIRMS_OPEN.load(Ordering::Relaxed) == 0 {
        // The label pill under the body (flips above near taskbar; clamped to work area).
        // Clean text-only pill (no colored status dot in any state).
        let think_cycle = m.thinking_display(t);
        let shown_text = think_cycle.map(|(cur, _)| cur).unwrap_or(m.text.as_str());
        let label = paint::text(shown_text, 12.0 * k, 600, 300.0 * k, false)?;
        let prev_label = if let Some((_, Some((prev, _)))) = think_cycle {
            Some(paint::text(prev, 12.0 * k, 600, 300.0 * k, false)?)
        } else {
            None
        };
        let text_w = prev_label
            .as_ref()
            .map(|p| p.width.max(label.width))
            .unwrap_or(label.width);
        let h = 26.0 * k;
        let pad_x = 13.0 * k;
        let w = pad_x + text_w + pad_x;
        let (gpx, gpy) = place_pill(gx, gy, w, h, 37.0 * k, 34.0 * k, edge_margin, work);
        let px = gpx - origin.0 as f32;
        let py = gpy - origin.1 as f32;
        let pill_cy = py + h / 2.0;
        pen.shadow(px, py, w, h, h / 2.0, k);
        pen.round_rect(px, py, w, h, h / 2.0, pen.solid(pal.surface));
        pen.round_rect_line(px, py, w, h, h / 2.0, pal.hairline, 1.0);
        let cur_alpha = think_cycle
            .and_then(|(_, xfade)| xfade.map(|(_, a)| a))
            .unwrap_or(1.0);
        if let (Some(prev), Some((_, Some((_, a))))) = (&prev_label, think_cycle) {
            let prev_alpha = (1.0 - a).clamp(0.0, 1.0);
            let plx = px + (w - prev.width) / 2.0;
            let ply = pill_cy - prev.height / 2.0;
            pen.text(prev, plx, ply, pen.solid(pal.ink.alpha(prev_alpha)));
        }
        let lx = px + (w - label.width) / 2.0;
        let ly = pill_cy - label.height / 2.0;
        let brush = if m.state == State::Thinking {
            let phase = ((t % 1.1) / 1.1) as f32;
            let at = lx + label.width * phase;
            pen.linear(
                v(at - label.width * 0.4, ly),
                v(at + label.width * 0.4, ly),
                &[
                    (0.0, pal.ink.alpha(cur_alpha)),
                    (0.5, pal.sky.alpha(cur_alpha)),
                    (1.0, pal.ink.alpha(cur_alpha)),
                ],
            )
        } else {
            pen.solid(pal.ink.alpha(cur_alpha))
        };
        pen.text(&label, lx, ly, brush);
    }
    Ok(())
}

fn register() -> bool {
    static ONCE: Once = Once::new();
    static mut OK: bool = false;
    ONCE.call_once(|| {
        // SAFETY: registers a class with a static name and the default procedure.
        unsafe {
            let Ok(instance) = GetModuleHandleW(None) else { return };
            let class = WNDCLASSW {
                lpfnWndProc: Some(wndproc),
                hInstance: instance.into(),
                lpszClassName: CLASS,
                ..Default::default()
            };
            OK = RegisterClassW(&class) != 0;
        }
    });
    // SAFETY: written once inside call_once, read after it.
    unsafe { OK }
}

unsafe extern "system" fn wndproc(hwnd: HWND, msg: u32, wparam: WPARAM, lparam: LPARAM) -> LRESULT {
    // SAFETY: default handling; the window takes no input (click-through).
    unsafe { DefWindowProcW(hwnd, msg, wparam, lparam) }
}

fn pointer() -> (f64, f64) {
    let mut p = POINT::default();
    // SAFETY: reads into a local.
    let _ = unsafe { GetCursorPos(&mut p) };
    (p.x as f64, p.y as f64)
}

/// The companion's thread: window, model and frame loop.
fn run(rx: Receiver<Msg>, done: Sender<()>) {
    let k = paint::scale() as f64;
    let (ww, wh) = ((WIN.0 as f64 * k).round() as i32, (WIN.1 as f64 * k).round() as i32);
    let mut surface = match Surface::new(ww, wh) {
        Ok(s) => s,
        Err(e) => {
            eprintln!("companion: {e}");
            let _ = done.send(());
            return;
        }
    };
    if !register() {
        let _ = done.send(());
        return;
    }
    // SAFETY: a window this thread owns and destroys before it ends.
    let hwnd = unsafe {
        let instance = GetModuleHandleW(None).unwrap_or_default();
        CreateWindowExW(
            WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE,
            CLASS,
            w!("Echo companion"),
            WS_POPUP,
            0,
            0,
            ww,
            wh,
            None,
            None,
            Some(instance.into()),
            None,
        )
    };
    let Ok(hwnd) = hwnd else {
        let _ = done.send(());
        return;
    };
    // SAFETY: our own window. Default stays excluded from capture; opt-in demo
    // flag `ECHO_SHOW_OVERLAY_IN_CAPTURE=1` keeps the Drop visible to recorders.
    if !show_overlay_in_capture() {
        unsafe {
            let _ = SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE);
        }
    }
    let hide_sys_cursor = hide_cursor_while_working();
    let mut cursor_guard = DemoCursorGuard::new();
    let palette = Palette::current();
    let clock = Instant::now();
    let mut layer = ink::Layer::default();
    let mut model = Model::new(k);
    let mut visible = false;
    let mut quitting = false;
    let mut acted = false; // Echo did something in this task: only then the cursor is hidden
    let mut last = 0.0;
    let mut last_topmost_assert = 0.0;
    let mut prev_tip = (f64::NAN, f64::NAN);
    // When Echo was last acting. The brain says Listening for a moment after
    // every batch of clicks (then Working again for the next look); showing the
    // real cursor in that gap made it flash on whatever Echo's arrow hovered.
    let mut last_busy = f64::NEG_INFINITY;
    let mut rest: Option<(f64, f64)> = None;
    loop {
        let frame_start = Instant::now();
        // SAFETY: this thread's message queue.
        unsafe {
            let mut msg = MSG::default();
            while PeekMessageW(&mut msg, None, 0, 0, PM_REMOVE).as_bool() {
                let _ = TranslateMessage(&msg);
                DispatchMessageW(&msg);
            }
        }
        let first = if model.shown || quitting || layer.active() {
            match rx.try_recv() {
                Ok(m) => Some(m),
                Err(TryRecvError::Empty) => None,
                Err(TryRecvError::Disconnected) => Some(Msg::Quit),
            }
        } else {
            // Nothing on screen: sleep until a message comes.
            match rx.recv_timeout(Duration::from_millis(200)) {
                Ok(m) => Some(m),
                Err(RecvTimeoutError::Timeout) => None,
                Err(RecvTimeoutError::Disconnected) => Some(Msg::Quit),
            }
        };
        let mut next = first;
        while let Some(m) = next.take() {
            let t = clock.elapsed().as_secs_f64();
            match m {
                Msg::Label(l, d) => model.label(&l, d.as_deref(), t, pointer()),
                Msg::Fly(x, y) => model.fly((x, y), t, pointer()),
                Msg::Say(s) => {
                    model.say(&s, t, pointer());
                    if model.flight.is_none() && !matches!(model.state, State::Working) {
                        let work = WorkArea::for_point(model.tip);
                        if let Some(park) = idle_park_target(model.tip, work, model.k, model.thinking_seed) {
                            model.flight = Some(Flight::plan(model.tip, park, t, model.k));
                        }
                    }
                }
                Msg::Finish(ok) => model.finish(ok, t),
                Msg::Draw(i) => layer.add(i, t),
                Msg::Clear => layer.clear(),
                Msg::Quit => quitting = true,
            }
            next = rx.try_recv().ok();
        }
        let t = clock.elapsed().as_secs_f64();
        let dt = if last == 0.0 { 1.0 / 60.0 } else { (t - last).min(0.05) };
        last = t;
        layer.tick(t);
        let on = model.advance(pointer(), t, dt) && model.state != State::Paused;
        if on {
            let cx = model.tip.0 + 13.0 * k;
            let cy = model.tip.1 + 13.0 * k;
            let origin = ((cx - BODY.0 as f64 * k).round(), (cy - BODY.1 as f64 * k).round());
            let work = WorkArea::for_point(model.tip);
            let drawn = surface.draw(|pen| render(pen, &model, &palette, origin, t, work));
            let presented = drawn.is_ok() && surface.present(hwnd, origin.0 as i32, origin.1 as i32, 1.0).is_ok();
            if let Ok(mut log) = FRAME_LOG.lock()
                && let Some(log) = log.as_mut()
            {
                log.push((frame_start.elapsed().as_secs_f64() * 1000.0, t * 1000.0));
            }
            if presented && !visible {
                // SAFETY: our own window.
                unsafe {
                    let _ = ShowWindow(hwnd, SW_SHOWNOACTIVATE);
                    let _ = SetWindowPos(
                        hwnd,
                        Some(HWND_TOPMOST),
                        0,
                        0,
                        0,
                        0,
                        SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_NOSENDCHANGING,
                    );
                }
                visible = true;
                last_topmost_assert = t;
            } else if visible && t - last_topmost_assert > 0.12 {
                // Re-assert HWND_TOPMOST periodically so Explorer hover tooltips/menus
                // never stack above Echo's arrow.
                unsafe {
                    let _ = SetWindowPos(
                        hwnd,
                        Some(HWND_TOPMOST),
                        0,
                        0,
                        0,
                        0,
                        SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_NOSENDCHANGING,
                    );
                }
                last_topmost_assert = t;
            }
            if hide_sys_cursor {
                let busy = matches!(model.state, State::Working | State::Thinking) || model.flight.is_some();
                if busy {
                    last_busy = t;
                }
                if matches!(model.state, State::Working | State::Thinking) {
                    model.ended = false; // a new task, not a parking flight
                }
                // Until its first step the cursor is the user's (they just clicked Send).
                if model.ended {
                    acted = false;
                } else if model.state == State::Working || model.flight.is_some() {
                    acted = true;
                }
                // A takeover (Paused) or the end of a task brings it back at once.
                let at = pointer();
                if busy {
                    rest = None;
                } else {
                    let r = *rest.get_or_insert(at); // where Echo's last step left it
                    if (at.0 - r.0).hypot(at.1 - r.1) > 3.0 {
                        last_busy = f64::NEG_INFINITY; // the user moved it: theirs again
                    }
                }
                let between_steps = !model.ended && model.state == State::Idle && t - last_busy < BETWEEN_STEPS_S;
                let want_hidden = visible && acted && !quitting && !model.ended && (busy || between_steps);
                cursor_guard.set_hidden(want_hidden);
                // Guard against Explorer/shell resetting system cursors mid-act:
                // verify CURSORINFO stays valid without churning SPI_SETCURSORS.
                if want_hidden {
                    let mut ci = CURSORINFO {
                        cbSize: std::mem::size_of::<CURSORINFO>() as u32,
                        ..Default::default()
                    };
                    let _ = unsafe { GetCursorInfo(&mut ci) };
                }
            }
            if let Ok(mut spot) = PILL_SPOT.lock() {
                *spot = Some((cx.round() as i32, (cy + 37.0 * k).round() as i32));
            }
        } else {
            if hide_sys_cursor {
                cursor_guard.set_hidden(false);
            }
            if visible {
                // SAFETY: our own window.
                unsafe {
                    let _ = ShowWindow(hwnd, SW_HIDE);
                }
                visible = false;
            }
            if let Ok(mut spot) = PILL_SPOT.lock() {
                *spot = None;
            }
        }
        // Leave once nothing is moving: a done check finishes its burst first.
        if quitting && (!on || !(model.busy() || model.state == State::Done)) {
            break;
        }
        if on || layer.active() {
            // Full rate while anything moves (a flight, or trailing the
            // pointer), a slower one only when the companion is still.
            let moving = (model.tip.0 - prev_tip.0).abs() > 0.2 || (model.tip.1 - prev_tip.1).abs() > 0.2;
            prev_tip = model.tip;
            next_frame(frame_start, if model.busy() || moving { 15 } else { 30 });
        }
    }
    if let Ok(mut spot) = PILL_SPOT.lock() {
        *spot = None;
    }
    // SAFETY: our own window.
    unsafe {
        let _ = DestroyWindow(hwnd);
    }
    let _ = done.send(());
}

/// The Windows companion: messages to its drawing thread.
pub struct WinOverlay {
    tx: Sender<Msg>,
    done: Receiver<()>,
    /// Where the last flight went, to time the next one.
    last: Option<(f64, f64)>,
}

impl WinOverlay {
    pub fn start() -> Result<WinOverlay, String> {
        let (tx, rx) = channel();
        let (done_tx, done) = channel();
        std::thread::Builder::new()
            .name("echo-companion".into())
            .spawn(move || {
                let _ = super::init();
                // Echo: draw ahead of busy programs (a render on every core
                // held frames back up to 210 ms); a frame is 2-7 ms of work.
                // SAFETY: this thread's own priority.
                unsafe {
                    use windows::Win32::System::Threading::{
                        GetCurrentThread, SetThreadPriority, THREAD_PRIORITY_HIGHEST,
                    };
                    let _ = SetThreadPriority(GetCurrentThread(), THREAD_PRIORITY_HIGHEST);
                }
                run(rx, done_tx)
            })
            .map_err(|e| format!("companion: no thread ({e})"))?;
        Ok(WinOverlay { tx, done, last: None })
    }
}

impl Overlay for WinOverlay {
    fn supports_draw(&self) -> bool {
        true
    }
    fn draw(&mut self, ink: Ink) -> Result<(), String> {
        self.tx.send(Msg::Draw(ink)).map_err(|_| "overlay closed".into())
    }
    fn clear(&mut self) {
        let _ = self.tx.send(Msg::Clear);
    }
    fn label(&mut self, label: &str, detail: Option<&str>) {
        // "Listening" (Idle) comes after every batch: the drawing thread keeps the
        // Windows cursor hidden between steps. A pause or a question shows it now.
        if !matches!(State::from_label(label), State::Working | State::Thinking | State::Idle) {
            restore_system_cursors();
        }
        let _ = self.tx.send(Msg::Label(label.into(), detail.map(Into::into)));
    }
    fn fly_to(&mut self, x: f64, y: f64) -> Duration {
        if self.tx.send(Msg::Fly(x, y)).is_err() {
            return Duration::ZERO;
        }
        let from = self.last.replace((x, y));
        // Pixels, not points: on a scaled display this only rounds up.
        let far = from.map_or(f64::INFINITY, |(a, b)| (x - a).hypot(y - b));
        if far < 4.0 {
            return Duration::ZERO; // already there
        }
        Duration::from_secs_f64(flight_secs(far))
    }
    fn say(&mut self, text: &str) {
        let _ = self.tx.send(Msg::Say(text.into()));
    }
    fn finish(&mut self, ok: bool) {
        restore_system_cursors();
        let _ = self.tx.send(Msg::Finish(ok));
    }
}

impl Drop for WinOverlay {
    fn drop(&mut self) {
        restore_system_cursors();
        // The end of the task shows (at most 1.2 s, only after a done or a
        // stop), then the window goes.
        let _ = self.tx.send(Msg::Quit);
        // The Done check shows for 1 s; leave room for a busy CPU.
        let _ = self.done.recv_timeout(Duration::from_millis(1600));
        restore_system_cursors();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_same_answer_twice_does_not_retype() {
        let mut m = Model::new(1.0);
        m.say("The flight to Rovaniemi is 189 euros.", 1.0, (0.0, 0.0));
        m.say("The flight to Rovaniemi is 189 euros", 2.0, (0.0, 0.0));
        let (text, start, _) = m.bubble.clone().unwrap();
        assert_eq!(start, 1.0);
        assert_eq!(text, "The flight to Rovaniemi is 189 euros.");
        m.say("Something else entirely.", 3.0, (0.0, 0.0));
        assert_eq!(m.bubble.clone().unwrap().1, 3.0);
    }

    #[test]
    fn labels_map_as_on_macos() {
        assert_eq!(State::from_label("Waiting for you"), State::Waiting);
        assert_eq!(State::from_label("Listening"), State::Idle);
        assert_eq!(
            label_text("Working", Some("Opening the search page of YouTube now")),
            "Opening the search page of Y"
        );
        // Never show a bare "Working" pill.
        assert_eq!(label_text("Working", None), "");
        assert_eq!(label_text("Working", Some("Working")), "");
        assert_eq!(label_text("Thinking", None), "Thinking…");
        assert_eq!(label_text("Paused", None), "Paused · say continue");
        assert_eq!(label_text("Listening", None), "");
    }

    #[test]
    fn state_driven_single_bubble_and_persistent_question() {
        let mut m = Model::new(1.0);
        // 1. State-driven: Working stays Working (never timer-flips to Thinking)
        m.label("Working", Some("Clicking Enviar"), 0.0, (10.0, 10.0));
        assert_eq!(m.state, State::Working);
        m.advance((10.0, 10.0), 3.0, 1.0 / 60.0);
        assert_eq!(m.state, State::Working);
        assert_eq!(m.text, "Clicking Enviar");

        // 2. Question stays visible indefinitely (no auto-fade) and clears Thinking pill
        m.label("Thinking", None, 4.0, (10.0, 10.0));
        m.say("Should I check the compression status?", 4.5, (10.0, 10.0));
        assert_eq!(m.state, State::Waiting);
        assert!(m.text.is_empty());
        assert!(m.thinking_display(5.0).is_none());
        // Still visible 120 seconds later while waiting for user!
        assert!(m.advance((10.0, 10.0), 124.5, 1.0 / 60.0));
        assert_eq!(m.bubble_at(124.5).unwrap().0, "Should I check the compression status?");
        // Listening/idle does NOT dismiss an unanswered question
        m.label("Listening", None, 125.0, (10.0, 10.0));
        assert!(m.bubble_at(130.0).is_some());

        // 3. New step or Thinking clears the question bubble immediately
        m.label("Thinking", None, 131.0, (10.0, 10.0));
        assert!(m.bubble.is_none());
        assert!(m.thinking_display(131.5).is_some());
    }

    #[test]
    fn a_flight_arcs_up_and_lands_on_the_target() {
        let f = Flight::plan((100.0, 500.0), (900.0, 500.0), 0.0, 1.0);
        assert!(f.control.1 < 500.0, "bows up the screen");
        assert!((0.12..=0.22).contains(&f.duration), "{}", f.duration);
        assert_eq!(f.pose(f.duration).0, (900.0, 500.0));
        assert!(f.pose(f.duration / 2.0).0.1 < 500.0);
        assert!(!f.trail(f.duration / 2.0).is_empty());
    }

    #[test]
    fn the_model_lands_with_a_ripple_and_fades_after_done() {
        let mut m = Model::new(1.0);
        m.label("Working", Some("click"), 0.0, (10.0, 10.0));
        assert!(m.shown);
        assert_eq!(m.tip, (34.0, 30.0));
        m.fly((500.0, 300.0), 0.0, (10.0, 10.0));
        let end = m.flight.unwrap().duration + 0.01;
        m.advance((10.0, 10.0), end, 1.0 / 60.0);
        assert_eq!(m.tip, (500.0, 300.0));
        assert!(m.ripple.is_some() && m.flight.is_none());
        // Working: it stays where it landed.
        m.advance((10.0, 10.0), end + 0.5, 1.0 / 60.0);
        assert_eq!(m.tip, (500.0, 300.0));
        m.finish(true, end + 1.0);
        assert_eq!(m.state, State::Done);
        assert!(m.advance((10.0, 10.0), end + 1.5, 1.0 / 60.0));
        assert!(!m.advance((10.0, 10.0), end + 2.1, 1.0 / 60.0));
    }

    #[test]
    fn the_bubble_types_on_and_fades() {
        let mut m = Model::new(1.0);
        m.say("Opened YouTube for you", 0.0, (0.0, 0.0));
        assert_eq!(m.bubble_at(0.0).unwrap().0, "");
        assert_eq!(m.bubble_at(1.0).unwrap().0, "Opened YouTube for you");
        assert!(m.bubble_at(5.5).is_some()); // stays ~6 s after completion
        assert!(m.bubble_at(7.0).is_none()); // faded cleanly after 6.4 s
    }

    /// Pictures of the companion's states, for a person to look at:
    /// `ECHO_SNAPSHOTS=<folder> cargo test -- --ignored snapshots`.
    #[test]
    #[ignore]
    fn snapshots() {
        let _ = super::super::init();
        let dir = std::path::PathBuf::from(std::env::var("ECHO_SNAPSHOTS").unwrap());
        let k = paint::scale() as f64;
        for dark in [false, true] {
            let pal = Palette::new(dark);
            let bg = if dark {
                Rgba::hex(0x202124, 1.0)
            } else {
                Rgba::hex(0xE8EAED, 1.0)
            };
            type Setup = Box<dyn Fn(&mut Model) -> f64>;
            let cases: Vec<(&str, Setup)> = vec![
                (
                    "thinking",
                    Box::new(|m: &mut Model| {
                        m.label("Thinking", None, 0.0, (0.0, 0.0));
                        0.5
                    }),
                ),
                (
                    "working-say",
                    Box::new(|m: &mut Model| {
                        m.label("Working", None, 0.0, (0.0, 0.0));
                        m.say("Opening YouTube and searching for cat videos.", 0.0, (0.0, 0.0));
                        1.5
                    }),
                ),
                (
                    "flying",
                    Box::new(|m: &mut Model| {
                        m.label("Working", Some("click"), 0.0, (0.0, 0.0));
                        m.fly((m.tip.0 - 220.0, m.tip.1 + 60.0), 0.0, (0.0, 0.0));
                        0.22
                    }),
                ),
                (
                    "waiting",
                    Box::new(|m: &mut Model| {
                        m.label("Waiting for you", None, 0.0, (0.0, 0.0));
                        0.5
                    }),
                ),
                (
                    "done",
                    Box::new(|m: &mut Model| {
                        m.label("Working", None, 0.0, (0.0, 0.0));
                        m.finish(true, 0.0);
                        0.25
                    }),
                ),
            ];
            for (name, setup) in cases {
                let mut m = Model::new(k);
                let start = (
                    BODY.0 as f64 * k - 13.0 * k - REST.0 * k,
                    BODY.1 as f64 * k - 13.0 * k - REST.1 * k,
                );
                m.appear(start);
                let t = setup(&mut m);
                // Step frames up to t (the flight's pose is a pure function of t).
                let mut at = 0.0;
                while at < t {
                    at += 1.0 / 60.0;
                    m.advance(start, at.min(t), 1.0 / 60.0);
                }
                let mut s = Surface::new((WIN.0 as f64 * k) as i32, (WIN.1 as f64 * k) as i32).unwrap();
                s.draw(|pen| {
                    pen.round_rect(0.0, 0.0, s_w(k), s_h(k), 0.0, pen.solid(bg));
                    let cx = BODY.0 as f64 * k;
                    let cy = BODY.1 as f64 * k;
                    let origin = (m.tip.0 + 13.0 * k - cx, m.tip.1 + 13.0 * k - cy);
                    let origin = if name == "flying" { (0.0, 0.0) } else { origin };
                    render(pen, &m, &pal, origin, t, WorkArea { left: -1.0e5, top: -1.0e5, right: 1.0e6, bottom: 1.0e6 })
                })
                .unwrap();
                let file = dir.join(format!("companion-{name}-{}.bmp", if dark { "dark" } else { "light" }));
                paint::save_bmp(&s, &file);
            }
        }
    }

    fn s_w(k: f64) -> f32 {
        (WIN.0 as f64 * k) as f32
    }
    fn s_h(k: f64) -> f32 {
        (WIN.1 as f64 * k) as f32
    }

    struct PreviewCase {
        name: &'static str,
        size: (f32, f32),
        anchor: (f32, f32),
        setup: fn(&mut Model, f64) -> f64,
    }

    fn preview_cases() -> &'static [PreviewCase] {
        &[
            PreviewCase {
                name: "rest",
                size: (160.0, 120.0),
                anchor: (80.0, 60.0),
                setup: |_, _| 0.0,
            },
            PreviewCase {
                name: "flying",
                size: (340.0, 170.0),
                anchor: (96.0, 82.0),
                setup: |m, k| {
                    m.label("Working", Some("click"), 0.0, (0.0, 0.0));
                    m.fly((m.tip.0 - 170.0 * k, m.tip.1 + 32.0 * k), 0.0, (0.0, 0.0));
                    0.22
                },
            },
            PreviewCase {
                name: "landed-ripple",
                size: (200.0, 150.0),
                anchor: (100.0, 62.0),
                setup: |m, k| {
                    m.label("Working", Some("click"), 0.0, (0.0, 0.0));
                    m.fly((m.tip.0 - 120.0 * k, m.tip.1 + 20.0 * k), 0.0, (0.0, 0.0));
                    m.flight.unwrap().duration + 0.18
                },
            },
            PreviewCase {
                name: "pill",
                size: (200.0, 150.0),
                anchor: (100.0, 60.0),
                setup: |m, _| {
                    m.label("Thinking", None, 0.0, (0.0, 0.0));
                    0.55
                },
            },
            PreviewCase {
                name: "bubble",
                size: (390.0, 160.0),
                anchor: (76.0, 64.0),
                setup: |m, _| {
                    m.label("Working", None, 0.0, (0.0, 0.0));
                    m.say("Opening YouTube and searching for cat videos.", 0.0, (0.0, 0.0));
                    1.5
                },
            },
            PreviewCase {
                name: "done",
                size: (200.0, 150.0),
                anchor: (100.0, 60.0),
                setup: |m, _| {
                    m.label("Working", None, 0.0, (0.0, 0.0));
                    m.finish(true, 0.0);
                    0.20
                },
            },
            PreviewCase {
                name: "stop",
                size: (200.0, 150.0),
                anchor: (100.0, 60.0),
                setup: |m, _| {
                    m.label("Working", None, 0.0, (0.0, 0.0));
                    m.finish(false, 0.0);
                    0.45
                },
            },
            PreviewCase {
                name: "waiting",
                size: (220.0, 150.0),
                anchor: (110.0, 60.0),
                setup: |m, _| {
                    m.label("Waiting for you", None, 0.0, (0.0, 0.0));
                    0.5
                },
            },
            PreviewCase {
                name: "paused",
                size: (250.0, 150.0),
                anchor: (125.0, 60.0),
                setup: |m, _| {
                    m.label("Paused", None, 0.0, (0.0, 0.0));
                    0.5
                },
            },
        ]
    }

    fn render_preview_surface(case: &PreviewCase, dark: bool, k: f64) -> Result<Surface, String> {
        let pal = Palette::new(dark);
        let bg = if dark {
            Rgba::hex(0x202124, 1.0)
        } else {
            Rgba::hex(0xE8EAED, 1.0)
        };
        let mut m = Model::new(k);
        let start = (400.0 * k, 400.0 * k);
        m.appear(start);
        let t = (case.setup)(&mut m, k);
        let mut at = 0.0;
        while at < t {
            at += 1.0 / 60.0;
            m.advance(start, at.min(t), 1.0 / 60.0);
        }
        let w = (case.size.0 as f64 * k).round() as i32;
        let h = (case.size.1 as f64 * k).round() as i32;
        let mut s = Surface::new_software(w, h)?;
        let origin = (
            m.tip.0 + 13.0 * k - case.anchor.0 as f64 * k,
            m.tip.1 + 13.0 * k - case.anchor.1 as f64 * k,
        );
        s.draw(|pen| {
            pen.round_rect(0.0, 0.0, w as f32, h as f32, 0.0, pen.solid(bg));
            render(pen, &m, &pal, origin, t, WorkArea { left: -1.0e5, top: -1.0e5, right: 1.0e6, bottom: 1.0e6 })
        })?;
        Ok(s)
    }

    /// Matrix of the Drop at 100%, 150% and 200% DPI on pure white, light, dark
    /// and pure black backgrounds — purely offscreen.
    fn render_dpi_contrast_surface() -> Result<Surface, String> {
        let cols: [(&str, Rgba, bool); 4] = [
            ("White", Rgba::hex(0xFFFFFF, 1.0), false),
            ("Light", Rgba::hex(0xE8EAED, 1.0), false),
            ("Dark", Rgba::hex(0x202124, 1.0), true),
            ("Black", Rgba::hex(0x000000, 1.0), true),
        ];
        let scales: [(&str, f64); 3] = [("100%", 1.0), ("150%", 1.5), ("200%", 2.0)];
        let (cell_w, cell_h) = (150.0f32, 120.0f32);
        let (w, h) = (
            (cell_w * cols.len() as f32) as i32,
            (cell_h * scales.len() as f32) as i32,
        );
        let mut s = Surface::new_software(w, h)?;
        s.draw(|pen| {
            for (ci, (col_name, bg, dark)) in cols.iter().enumerate() {
                let x = ci as f32 * cell_w;
                pen.round_rect(x, 0.0, cell_w, h as f32, 0.0, pen.solid(*bg));
                let pal = Palette::new(*dark);
                let label_ink = if *dark {
                    Rgba::hex(0xC4C7CE, 1.0)
                } else {
                    Rgba::hex(0x4A4F59, 1.0)
                };
                for (ri, (dpi_name, k)) in scales.iter().enumerate() {
                    let y = ri as f32 * cell_h;
                    let caption = paint::text(&format!("{col_name} {dpi_name}"), 11.0, 500, cell_w - 16.0, false)?;
                    pen.text(&caption, x + 10.0, y + 8.0, pen.solid(label_ink));
                    let mut m = Model::new(*k);
                    m.appear((0.0, 0.0));
                    let cx = (x + cell_w / 2.0) as f64;
                    let cy = (y + cell_h / 2.0 + 10.0) as f64;
                    let origin = (m.tip.0 + 13.0 * *k - cx, m.tip.1 + 13.0 * *k - cy);
                    render(pen, &m, &pal, origin, 0.0, WorkArea { left: -1.0e5, top: -1.0e5, right: 1.0e6, bottom: 1.0e6 })?;
                }
            }
            Ok(())
        })?;
        Ok(s)
    }

    /// Non-interactive check: every Drop preview state renders offscreen into
    /// valid PNG bytes in light and dark mode without touching the screen.
    #[test]
    fn offscreen_previews_render_all_states_to_png() {
        let _ = super::super::init();
        for dark in [false, true] {
            for case in preview_cases() {
                let s = render_preview_surface(case, dark, 2.0).unwrap();
                let png = s.encode_png().unwrap();
                assert_eq!(&png[..8], b"\x89PNG\r\n\x1a\n", "{} dark={dark}", case.name);
            }
        }
        let matrix = render_dpi_contrast_surface().unwrap();
        let png = matrix.encode_png().unwrap();
        assert_eq!(&png[..8], b"\x89PNG\r\n\x1a\n");
    }

    #[test]
    fn no_thinking_word_comes_twice_in_a_row_whatever_the_start() {
        let len = ECHO_THINKING_EN.len();
        for seed in 0..500u64 {
            let words: Vec<usize> = (0..3 * len).map(|slot| thinking_word_index(seed.wrapping_mul(0x9E37_79B9), slot, len)).collect();
            assert!(words.windows(2).all(|w| w[0] != w[1]), "seed {seed}");
        }
    }

    #[test]
    fn thinking_words_cycle_without_back_to_back_repeats() {
        let mut m = Model::new(1.0);
        m.label("Thinking", None, 0.0, (100.0, 100.0));
        let mut prev = "";
        for slot in 0..85 {
            let t = slot as f64 * THINK_CYCLE_S + 0.5;
            let (word, xfade) = m.thinking_display(t).expect("thinking cycling active");
            assert!(xfade.is_none());
            assert_ne!(word, prev, "repeated word at slot {slot}: {word}");
            prev = word;
        }
        // Cross-fade active in the first 0.28 s of slot 1
        let (cur, xfade) = m.thinking_display(THINK_CYCLE_S + 0.14).unwrap();
        let (old, alpha) = xfade.expect("cross-fade active");
        assert_ne!(cur, old);
        assert!(alpha > 0.3 && alpha < 0.7);

        // Spanish mode uses Spanish list
        m.label("Thinking", Some("es"), 10.0, (100.0, 100.0));
        let (es_word, _) = m.thinking_display(10.5).unwrap();
        assert!(ECHO_THINKING_ES.contains(&es_word));

        // Concrete detail (e.g. "Retrying…") suppresses playful cycle
        m.label("Thinking", Some("Retrying…"), 12.0, (100.0, 100.0));
        assert!(m.thinking_display(12.5).is_none());
    }

    #[test]
    fn hide_and_restore_system_cursors_works() {
        // Verifies CreateCursor with SM_CXCURSOR x SM_CYCURSOR succeeds on Windows 11
        // and immediately restores the user's cursor scheme.
        let hid = hide_system_cursors();
        restore_system_cursors();
        assert!(hid, "CreateCursor + SetSystemCursor must succeed on Windows");
    }

    /// Write PNG previews for every Drop state (light & dark) plus the DPI/contrast
    /// matrix without showing windows or moving the mouse:
    /// `ECHO_PREVIEWS=<folder> cargo test --lib write_previews -- --ignored`
    #[test]
    #[ignore]
    fn write_previews() {
        let _ = super::super::init();
        let dir = std::path::PathBuf::from(std::env::var("ECHO_PREVIEWS").expect("set ECHO_PREVIEWS=<folder>"));
        let prefix = std::env::var("ECHO_PREVIEW_PREFIX").unwrap_or_default();
        for dark in [false, true] {
            let mode = if dark { "dark" } else { "light" };
            for case in preview_cases() {
                let s = render_preview_surface(case, dark, 2.0).unwrap();
                let file = dir.join(format!("{prefix}drop-{}-{mode}.png", case.name));
                paint::save_png(&s, &file).unwrap();
            }
        }
        let matrix = render_dpi_contrast_surface().unwrap();
        paint::save_png(&matrix, &dir.join(format!("{prefix}drop-dpi-contrast.png"))).unwrap();

        // Single-bubble & state-driven proofs (question waiting, thinking, acting, done)
        let state_cases: &[(&str, fn(&mut Model) -> f64)] = &[
            ("state-question-waiting.png", |m| {
                m.label("Thinking", None, 0.0, (0.0, 0.0));
                m.say("No problem. Should I check the compression status?", 0.2, (0.0, 0.0));
                15.0 // 15s later: still visible, ZERO pill overlapping!
            }),
            ("state-thinking.png", |m| {
                m.label("Thinking", None, 0.0, (0.0, 0.0));
                0.5
            }),
            ("state-acting.png", |m| {
                m.label("Working", Some("Clicking Save"), 0.0, (0.0, 0.0));
                0.5
            }),
            ("state-done.png", |m| {
                m.label("Working", Some("Opening Gmail"), 0.0, (0.0, 0.0));
                m.finish(true, 0.2);
                0.45
            }),
        ];
        for (fname, setup) in state_cases {
            let k = 2.0f64;
            let pal = Palette::new(true);
            let mut m = Model::new(k);
            let start = (BODY.0 as f64 * k - 13.0 * k - REST.0 * k, BODY.1 as f64 * k - 13.0 * k - REST.1 * k);
            m.appear(start);
            let t = setup(&mut m);
            let mut s = Surface::new_software(900, 320).unwrap();
            s.draw(|pen| {
                pen.round_rect(0.0, 0.0, 900.0, 320.0, 0.0, pen.solid(Rgba::hex(0x1E1F26, 1.0)));
                let origin = (m.tip.0 + 13.0 * k - 220.0, m.tip.1 + 13.0 * k - 140.0);
                render(pen, &m, &pal, origin, t, WorkArea { left: -1.0e5, top: -1.0e5, right: 1.0e6, bottom: 1.0e6 })
            })
            .unwrap();
            paint::save_png(&s, &dir.join(fname)).unwrap();
        }

        // Edge placement proofs: right edge (bubble flips left) & bottom-right corner above taskbar
        let work = WorkArea { left: 0.0, top: 0.0, right: 900.0, bottom: 480.0 };
        for (fname, ax, ay) in [
            ("edge-right.png", 862.0f64, 240.0f64),
            ("edge-bottom-right.png", 862.0f64, 456.0f64),
        ] {
            let k = 1.5f64;
            let pal = Palette::new(true);
            let mut m = Model::new(k);
            m.appear((ax, ay));
            m.tip = (ax, ay);
            m.say(
                "No problem. Should I check the compression status and show you a summary?",
                0.0,
                (ax, ay),
            );
            let mut s = Surface::new_software(900, 520).unwrap();
            s.draw(|pen| {
                // Desktop area + visible taskbar strip at y = 480..520
                pen.round_rect(0.0, 0.0, 900.0, 480.0, 0.0, pen.solid(Rgba::hex(0x1E1F26, 1.0)));
                pen.round_rect(0.0, 480.0, 900.0, 40.0, 0.0, pen.solid(Rgba::hex(0x111218, 1.0)));
                pen.line(v(0.0, 480.0), v(900.0, 480.0), Rgba::hex(0xFFFFFF, 0.14), 1.0);
                render(pen, &m, &pal, (0.0, 0.0), 5.0, work)
            })
            .unwrap();
            paint::save_png(&s, &dir.join(fname)).unwrap();
        }
    }

    #[test]
    fn bubble_and_pill_stay_within_work_area_at_all_edges_and_corners() {
        // Primary monitor 1920x1080 with 40px taskbar (work area bottom = 1040)
        let w1 = WorkArea { left: 0.0, top: 0.0, right: 1920.0, bottom: 1040.0 };
        let margin = 16.0;
        let (bw, bh) = (260.0, 96.0);

        // Center: defaults to right of arrow
        let (bx, by, flip) = place_bubble(800.0, 500.0, bw, bh, 16.0, 8.0, margin, w1);
        assert!(!flip && bx > 800.0 && bx + bw <= w1.right - margin && by >= margin);

        // Right edge: flips to left of arrow, fully inside [margin, right-margin]
        let (bx, by, flip) = place_bubble(1890.0, 500.0, bw, bh, 16.0, 8.0, margin, w1);
        assert!(flip && bx + bw < 1890.0 && bx >= margin && bx + bw <= w1.right - margin);
        assert!(by >= margin && by + bh <= w1.bottom - margin);

        // Bottom-right corner above taskbar: flips left AND stays above work.bottom - margin
        let (bx, by, flip) = place_bubble(1900.0, 1025.0, bw, bh, 16.0, 8.0, margin, w1);
        assert!(flip && bx >= margin && bx + bw <= w1.right - margin);
        assert!(by >= margin && by + bh <= w1.bottom - margin);

        // Top-left corner: stays inside top & left margins
        let (bx, by, _) = place_bubble(12.0, 10.0, bw, bh, 16.0, 8.0, margin, w1);
        assert!(bx >= margin && by >= margin && by + bh <= w1.bottom - margin);

        // Long text near bottom-left corner: never overflows bottom/taskbar or left
        let (bx, by, _) = place_bubble(15.0, 1030.0, 320.0, 220.0, 16.0, 8.0, margin, w1);
        assert!(bx >= margin && bx + 320.0 <= w1.right - margin);
        assert!(by >= margin && by + 220.0 <= w1.bottom - margin);

        // Multi-monitor negative coordinates (left monitor -1920..0)
        let w2 = WorkArea { left: -1920.0, top: 0.0, right: 0.0, bottom: 1040.0 };
        let (bx, by, flip) = place_bubble(-20.0, 500.0, bw, bh, 16.0, 8.0, margin, w2);
        assert!(flip && bx >= w2.left + margin && bx + bw <= w2.right - margin);
        assert!(by >= margin && by + bh <= w2.bottom - margin);

        // Pill near taskbar flips ABOVE arrow
        let (px, py) = place_pill(900.0, 1020.0, 180.0, 26.0, 37.0, 34.0, margin, w1);
        assert!(py + 26.0 <= w1.bottom - margin && py < 1020.0);
        assert!(px >= margin && px + 180.0 <= w1.right - margin);

        // Idle park glides away from corner (not center) and varies by seed
        assert!(idle_park_target((900.0, 500.0), w1, 1.0, 42).is_none());
        let p1 = idle_park_target((1900.0, 1020.0), w1, 1.0, 100).unwrap();
        let p2 = idle_park_target((1900.0, 1020.0), w1, 1.0, 99999).unwrap();
        assert!(p1.0 < 1850.0 && p1.1 < 980.0);
        assert_ne!(p1, p2);
    }

    /// A real companion (it shows for a moment by the pointer): it draws,
    /// flies, says and finishes without an error, then goes away.
    #[test]
    fn a_real_companion_draws_and_goes_away() {
        let mut o = WinOverlay::start().unwrap();
        o.label("Thinking", None);
        std::thread::sleep(Duration::from_millis(300));
        let p = pointer();
        o.fly_to(p.0 - 200.0, p.1 - 100.0);
        o.say("Testing the companion");
        o.label("Working", Some("click 1 2"));
        std::thread::sleep(Duration::from_millis(900));
        assert!(PILL_SPOT.lock().unwrap().is_some());
        o.finish(true);
        drop(o);
        assert!(PILL_SPOT.lock().unwrap().is_none());
    }
}

/// Echo: hold each frame to a fixed period measured from its start, so the
/// draw time (about 7 ms here) is part of the period instead of added to it
/// (a plain 16 ms sleep after drawing gave 21-36 ms frames, a visible
/// stutter). 15 ms is 3 refreshes at 200 Hz and about one at 60 Hz.
fn next_frame(frame_start: Instant, period_ms: u64) {
    if let Some(rest) = Duration::from_millis(period_ms).checked_sub(frame_start.elapsed()) {
        std::thread::sleep(rest);
    }
}

#[cfg(test)]
mod echo_pacing_probe {
    use freefall_client_core::overlay::Overlay;
    use std::time::{Duration, Instant};
    /// Manual: frame intervals of the old sleep and of next_frame.
    #[test]
    #[ignore]
    fn print_frame_pacing() {
        let stats = |name: &str, f: &dyn Fn(Instant)| {
            let mut v = Vec::new();
            for _ in 0..90 {
                let s = Instant::now();
                f(s);
                v.push(s.elapsed().as_secs_f64() * 1000.0);
            }
            let mean = v.iter().sum::<f64>() / v.len() as f64;
            let sd = (v.iter().map(|x| (x - mean).powi(2)).sum::<f64>() / v.len() as f64).sqrt();
            let (lo, hi) = v.iter().fold((f64::MAX, 0.0f64), |(a, b), x| (a.min(*x), b.max(*x)));
            eprintln!("{name}: mean {mean:.1} ms, sd {sd:.1}, min {lo:.1}, max {hi:.1}");
        };
        stats("sleep(16)", &|_| std::thread::sleep(Duration::from_millis(16)));
        stats("next_frame(14)", &|s| super::next_frame(s, 14));
    }

    /// Manual: draw time and frame gaps of a real flight.
    #[test]
    #[ignore]
    fn print_a_real_flights_frames() {
        // ECHO_PROBE_LOAD=N: N busy threads, like a render using every core.
        let load: usize = std::env::var("ECHO_PROBE_LOAD")
            .ok()
            .and_then(|v| v.parse().ok())
            .unwrap_or(0);
        let stop = std::sync::Arc::new(std::sync::atomic::AtomicBool::new(false));
        for _ in 0..load {
            let stop = stop.clone();
            std::thread::spawn(move || {
                let mut x = 0u64;
                while !stop.load(std::sync::atomic::Ordering::Relaxed) {
                    x = std::hint::black_box(x.wrapping_mul(31).wrapping_add(7));
                }
            });
        }
        *super::FRAME_LOG.lock().unwrap() = Some(Vec::new());
        let mut o = super::WinOverlay::start().unwrap();
        o.label("Working", None);
        std::thread::sleep(Duration::from_millis(200));
        let p = super::pointer();
        o.fly_to(p.0 - 900.0, p.1 - 400.0);
        std::thread::sleep(Duration::from_millis(1200));
        o.finish(true);
        drop(o);
        stop.store(true, std::sync::atomic::Ordering::Relaxed);
        let log = super::FRAME_LOG.lock().unwrap().take().unwrap();
        let work: Vec<f64> = log.iter().map(|x| x.0).collect();
        let gaps: Vec<f64> = log.windows(2).map(|w| w[1].1 - w[0].1).collect();
        let s = |v: &[f64]| {
            let m = v.iter().sum::<f64>() / v.len() as f64;
            let mx = v.iter().cloned().fold(0.0, f64::max);
            format!("mean {m:.1} max {mx:.1} n {}", v.len())
        };
        eprintln!("work (draw+present): {}", s(&work));
        for (i, (w, t)) in log.iter().enumerate() {
            if *w > 10.0 {
                eprintln!("slow frame {i} at {:.0} ms: {w:.1} ms", t - log[0].1);
            }
        }
        eprintln!("frame gaps: {}", s(&gaps));
        let mut sorted = gaps.clone();
        sorted.sort_by(|a, b| a.partial_cmp(b).unwrap());
        eprintln!(
            "gaps p50 {:.1} p90 {:.1} p99 {:.1}",
            sorted[sorted.len() / 2],
            sorted[sorted.len() * 9 / 10],
            sorted[sorted.len() * 99 / 100]
        );
    }
}
