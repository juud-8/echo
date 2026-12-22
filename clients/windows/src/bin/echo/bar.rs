//! The Echo bar: a pill at the top of the screen, expanded on a click or
//! Ctrl+Alt+Space into a panel with a text box, a mic button, Live, Stop, the
//! steps of the running task and its result.
//!
//! A layered window with per-pixel alpha, so clicks fall through everywhere
//! but its own shapes. Always on top, hidden from screen capture (the agent
//! and the phone's view never see it), never activated unless the user types
//! in it, and it steps aside (lets input through) when Freefall's pointer
//! will land on it. Idle, it draws nothing and runs no timer.

use std::cell::RefCell;
use std::time::{Duration, Instant};

use freefall_windows::win::paint::{self, Palette, Pen, Rgba, Surface};
use serde_json::{Value, json};
use windows::Win32::Foundation::{HWND, LPARAM, LRESULT, POINT, RECT, WPARAM};
use windows::Win32::Graphics::Gdi::{
    GetMonitorInfoW, MONITOR_DEFAULTTONULL, MONITOR_DEFAULTTOPRIMARY, MONITORINFO, MonitorFromPoint,
};
use windows::Win32::System::DataExchange::{CloseClipboard, GetClipboardData, OpenClipboard};
use windows::Win32::System::LibraryLoader::GetModuleHandleW;
use windows::Win32::System::Memory::{GlobalLock, GlobalUnlock};
use windows::Win32::UI::HiDpi::{GetDpiForMonitor, MDT_EFFECTIVE_DPI};
use windows::Win32::UI::Input::KeyboardAndMouse::{
    GetKeyState, MOD_ALT, MOD_CONTROL, MOD_NOREPEAT, RegisterHotKey, ReleaseCapture, SetCapture, SetFocus, TME_LEAVE,
    TRACKMOUSEEVENT, TrackMouseEvent, VK_BACK, VK_CONTROL, VK_DELETE, VK_END, VK_ESCAPE, VK_HOME, VK_LEFT, VK_RETURN,
    VK_RIGHT,
};
use windows::Win32::UI::WindowsAndMessaging::{
    BringWindowToTop, CreateWindowExW, DefWindowProcW, DispatchMessageW, GWL_EXSTYLE, GetCursorPos,
    GetForegroundWindow, GetMessageExtraInfo, GetMessageW, GetWindowLongPtrW, GetWindowThreadProcessId, IDC_ARROW,
    IDC_HAND, IDC_IBEAM, DestroyWindow, IsWindow, KillTimer, LoadCursorW, LoadIconW, MSG, PostQuitMessage, RegisterClassW,
    SC_MINIMIZE, SC_RESTORE, SPI_GETCLIENTAREAANIMATION, SPI_SETCURSORS, SW_SHOWMINNOACTIVE, SW_SHOWNOACTIVATE,
    SYSTEM_PARAMETERS_INFO_UPDATE_FLAGS, SetCursor, SetForegroundWindow, SetTimer, SetWindowDisplayAffinity,
    SetWindowLongPtrW, ShowWindow, SystemParametersInfoW, TranslateMessage, WA_INACTIVE, WDA_EXCLUDEFROMCAPTURE,
    WM_ACTIVATE, WM_APP, WM_CHAR, WM_CLOSE, WM_DESTROY, WM_DISPLAYCHANGE, WM_HOTKEY, WM_KEYDOWN, WM_LBUTTONDOWN,
    WM_LBUTTONUP, WM_MOUSEMOVE, WM_RBUTTONUP, WM_SETCURSOR, WM_SYSCOMMAND, WM_TIMER, WNDCLASSW, WS_EX_APPWINDOW,
    WS_EX_LAYERED, WS_EX_NOACTIVATE, WS_EX_TOPMOST, WS_EX_TRANSPARENT, WS_MINIMIZEBOX, WS_POPUP, WS_SYSMENU,
};
use windows::core::{PCWSTR, w};

use windows::Win32::Graphics::Direct2D::Common::{D2D_SIZE_F, D2D1_FIGURE_BEGIN_HOLLOW, D2D1_FIGURE_END_OPEN};
use windows::Win32::Graphics::Direct2D::{
    D2D1_ARC_SEGMENT, D2D1_ARC_SIZE_SMALL, D2D1_SWEEP_DIRECTION_COUNTER_CLOCKWISE,
};

use windows::Win32::System::Threading::{AttachThreadInput, GetCurrentThreadId};

use crate::link::Link;
use crate::{menu, panel, store, tour};

/// Must match `freefall_windows::win::input::ECHO_BAR_CLASS`.
pub const CLASS: PCWSTR = w!("EchoBarWindow");
/// Show the bar: from a second launch.
pub const WM_SHOW: u32 = WM_APP + 0x52;
const WM_LINK: u32 = WM_APP + 0x53;

const STEP_ASIDE: u32 = freefall_windows::win::input::ECHO_BAR_STEP_ASIDE;

const T_ANIM: usize = 1;
const T_ASIDE: usize = 2;
const T_CARET: usize = 3;
const T_FLASH: usize = 4;
const T_CAPTION: usize = 5;
const T_PAINT: usize = 6;
const T_UPDCARD: usize = 41;
const HOTKEY_ID: i32 = 7;
const WM_MOUSELEAVE: u32 = 0x02A3;

const MARGIN: f32 = 26.0; // room for shadow and soft orb glow without ever clipping the top screen edge
const EVENT_TAG: i64 = freefall_client_core::safety::EVENT_TAG;

#[derive(Debug, Clone, Copy, PartialEq)]
enum Hit {
    Header,
    Input,
    Mic,
    Send,
    Resume,
    Stop,
}

#[derive(Clone, Copy)]
struct R {
    x: f32,
    y: f32,
    w: f32,
    h: f32,
}

impl R {
    fn has(&self, x: f32, y: f32) -> bool {
        x >= self.x && x < self.x + self.w && y >= self.y && y < self.y + self.h
    }
}

#[derive(Default, PartialEq, Clone, Copy)]
enum LinkState {
    #[default]
    Starting,
    Up,
    Failed,
}

/// Echo's own update, shown as a card under the cloud: a spinner while it
/// checks or installs, a filling bar while it downloads, then a check (or a
/// cross) that pops in before the card folds away.
#[derive(Clone, Copy, PartialEq, Debug)]
enum UpdPhase {
    Busy,
    Progress,
    Done,
    Failed,
}

struct UpdCard {
    phase: UpdPhase,
    title: String,
    /// Target and shown progress, 0..1 (shown eases toward the target).
    pct: f32,
    shown: f32,
    at: Instant,
    phase_at: Instant,
    out: Option<Instant>,
}

const UPD_OPEN_S: f32 = 0.38;
const UPD_CLOSE_S: f32 = 0.34;
const UPD_W: f32 = 320.0;

#[derive(Default)]
struct Bar {
    hwnd: HWND,
    link: Option<Link>,
    place: Option<store::Place>,
    expanded: bool,
    visible: bool,
    link_state: LinkState,
    // From the bridge.
    busy: bool,
    paused: bool,
    paused_detail: Option<String>,
    live: bool,
    auto_live_sent: bool,
    getting_ready: Option<String>,
    voice: bool,
    recording: bool,
    voice_level: f32,
    voice_smooth: f32,
    orb_phase: f32,
    /// The cloud's turn while it thinks, and how fast it turns now.
    spin: f32,
    spin_vel: f32,
    /// Heard you; thinking until the task starts (or this passes).
    thinking_until: Option<Instant>,
    last_anim: Option<Instant>,
    task_id: Option<String>,
    label: String,
    steps: Vec<String>,
    result: Option<(bool, String)>,
    waiting_ok: Option<String>,
    transcript: Vec<(bool, String)>, // (agent, text)
    model: String,
    /// Saved API keys, one bit per menu::KEYS row (names only; keys never reach the bar).
    keys: u8,
    flash: Option<String>,
    caption: Option<String>,
    /// When the caption opened, and when it started to close (it stretches open
    /// sideways, then shrinks and fades away).
    caption_at: Option<Instant>,
    caption_out: Option<Instant>,
    upd: Option<UpdCard>,
    // The text box.
    input: Vec<u16>,
    caret: usize,
    all: bool,
    focused: bool,
    caret_on: bool,
    prev_front: isize,
    // Pointer.
    hits: Vec<(Hit, R)>,
    hover: Option<Hit>,
    tracking: bool,
    drag: Option<(POINT, store::Place, bool)>,
    aside: bool,
    anim: Option<u32>,
    started: Option<Instant>,
    hotkey: bool,
    /// The newer version on GitHub, empty while up to date.
    update: String,
    win: (i32, i32, i32, i32), // x, y, w, h of the window
    paint_pending: bool,
    surface: Option<(i32, i32, Surface)>,
}

thread_local! {
    static BAR: RefCell<Bar> = RefCell::new(Bar::default());
}

fn with<T>(f: impl FnOnce(&mut Bar) -> T) -> Option<T> {
    BAR.with(|b| b.try_borrow_mut().ok().map(|mut b| f(&mut b)))
}

// --- place and scale ----------------------------------------------------------

fn monitor_k(p: store::Place) -> f32 {
    // SAFETY: plain monitor queries.
    unsafe {
        let m = MonitorFromPoint(POINT { x: p.cx, y: p.top + 4 }, MONITOR_DEFAULTTOPRIMARY);
        let (mut dx, mut dy) = (96u32, 96u32);
        let _ = GetDpiForMonitor(m, MDT_EFFECTIVE_DPI, &mut dx, &mut dy);
        dx.max(96) as f32 / 96.0
    }
}

fn default_place() -> store::Place {
    // SAFETY: plain monitor queries.
    unsafe {
        let m = MonitorFromPoint(POINT { x: 0, y: 0 }, MONITOR_DEFAULTTOPRIMARY);
        let mut info = MONITORINFO {
            cbSize: size_of::<MONITORINFO>() as u32,
            ..Default::default()
        };
        let _ = GetMonitorInfoW(m, &mut info);
        let w = info.rcWork;
        let (mut dx, mut dy) = (96u32, 96u32);
        let _ = GetDpiForMonitor(m, MDT_EFFECTIVE_DPI, &mut dx, &mut dy);
        store::Place {
            cx: (w.left + w.right) / 2,
            top: w.top + (14.0 * dx as f32 / 96.0) as i32,
            visible: true,
        }
    }
}

fn on_a_monitor(p: store::Place) -> bool {
    // SAFETY: a plain query.
    !unsafe { MonitorFromPoint(POINT { x: p.cx, y: p.top + 4 }, MONITOR_DEFAULTTONULL) }.is_invalid()
}

// --- what the bar says ------------------------------------------------------

#[derive(Clone, Copy, PartialEq)]
pub(crate) enum Mood {
    Idle,
    Listening,
    Thinking,
    Working,
    Paused,
    Hold,
    Off,
}

fn mood(b: &Bar) -> Mood {
    match b.link_state {
        LinkState::Failed => Mood::Off,
        LinkState::Starting => Mood::Thinking,
        LinkState::Up if b.waiting_ok.is_some() => Mood::Hold,
        LinkState::Up if b.paused => Mood::Paused,
        LinkState::Up if b.busy && matches!(b.label.as_str(), "" | "Thinking" | "Starting" | "Thinking…") => Mood::Thinking,
        LinkState::Up if b.busy => Mood::Working,
        LinkState::Up if b.thinking_until.is_some_and(|u| Instant::now() < u) => Mood::Thinking,
        LinkState::Up if b.recording || b.live => Mood::Listening,
        LinkState::Up => Mood::Idle,
    }
}

/// The one word under the orb (None: the orb alone).
fn status(b: &Bar) -> Option<String> {
    match b.link_state {
        LinkState::Failed => return Some("Echo didn't start".into()),
        LinkState::Starting => return Some("Starting".into()),
        LinkState::Up => {}
    }
    if b.waiting_ok.is_some() {
        return Some("Waiting for your OK".into());
    }
    if b.paused {
        return Some(
            b.paused_detail
                .clone()
                .filter(|s| !s.trim().is_empty())
                .unwrap_or_else(|| "Paused · say continue".into()),
        );
    }
    if let Some(f) = &b.flash {
        return Some(f.clone());
    }
    if b.busy {
        // A small Stop pill while Echo works (typed or spoken task), like Skydive's.
        return Some("Stop".into());
    }
    // Replies & status belong ONLY in the cursor bubble — never show a 'Live' or
    // duplicate 'Working' label under the orb.
    b.getting_ready.clone()
}

/// How often the cloud moves, in ms (None: it holds still). Idle it only
/// floats, slowly and at a low frame rate; with Windows' animation effects
/// off it moves only while something happens.
fn frame_ms(b: &Bar) -> Option<u32> {
    if b.upd.is_some() {
        return Some(16);
    }
    if caption_anim(b).is_some_and(|(open, close)| open < 1.0 || close < 1.0) {
        return Some(16);
    }
    match mood(b) {
        Mood::Off => None,
        Mood::Idle if b.expanded && b.focused => Some(80),
        Mood::Idle => animations_on().then_some(80),
        _ => Some(33),
    }
}

fn animations_on() -> bool {
    let mut on = windows::core::BOOL(1);
    // SAFETY: reads one system setting into a local.
    unsafe {
        let _ = SystemParametersInfoW(
            SPI_GETCLIENTAREAANIMATION,
            0,
            Some(&mut on as *mut _ as *mut std::ffi::c_void),
            SYSTEM_PARAMETERS_INFO_UPDATE_FLAGS(0),
        );
    }
    on.as_bool()
}

/// The caption's animation: (how far open 0..1, how much is left while closing 1..0).
const CAPTION_OPEN_S: f32 = 0.34;
const CAPTION_CLOSE_S: f32 = 0.26;

fn caption_anim(b: &Bar) -> Option<(f32, f32)> {
    b.caption.as_ref()?;
    if !animations_on() {
        return Some((1.0, if b.caption_out.is_some() { 0.0 } else { 1.0 }));
    }
    let open = b
        .caption_at
        .map(|t| (t.elapsed().as_secs_f32() / CAPTION_OPEN_S).min(1.0))
        .unwrap_or(1.0);
    let close = b
        .caption_out
        .map(|t| (1.0 - t.elapsed().as_secs_f32() / CAPTION_CLOSE_S).max(0.0))
        .unwrap_or(1.0);
    Some((open, close))
}

fn smooth(a: f32, b: f32, x: f32) -> f32 {
    let t = ((x - a) / (b - a)).clamp(0.0, 1.0);
    t * t * (3.0 - 2.0 * t)
}

// --- layout and drawing -------------------------------------------------------

const ORB: f32 = 54.0;
const INPUT_W: f32 = 460.0;
const CAPTION_W: f32 = 440.0;
const TAU: f32 = std::f32::consts::TAU;

/// The cloud's puffs: (angle in degrees, distance from the centre, radius),
/// in units of its radius. The app icon is drawn from the same numbers.
const PUFFS: [(f32, f32, f32); 7] = [
    (0.0, 0.0, 0.60),
    (-100.0, 0.40, 0.46),
    (-38.0, 0.44, 0.42),
    (22.0, 0.43, 0.45),
    (84.0, 0.42, 0.44),
    (146.0, 0.45, 0.40),
    (205.0, 0.43, 0.46),
];
const EDGE_N: usize = 180;

/// The cloud's outline: its edge's distance from the centre at EDGE_N
/// angles (largest 0.98). `wob` makes the puffs breathe, each in its own time.
fn cloud_edge(wob: Option<(f32, f32, f32)>) -> [f32; EDGE_N] {
    let mut best = [0f32; EDGE_N];
    for (j, (ang, dist, r)) in PUFFS.iter().enumerate() {
        // (time, how much, how fast): each puff breathes in its own time.
        let r = match wob {
            Some((t, amp, speed)) => r * (1.0 + amp * (t * speed + j as f32 * 1.7).sin()),
            None => *r,
        };
        let (px, py) = (dist * ang.to_radians().cos(), dist * ang.to_radians().sin());
        for (i, e) in best.iter_mut().enumerate() {
            let th = -std::f32::consts::PI + i as f32 * TAU / EDGE_N as f32;
            let bd = px * th.cos() + py * th.sin();
            let disc = bd * bd - (px * px + py * py - r * r);
            if disc >= 0.0 {
                *e = e.max(bd + disc.sqrt());
            }
        }
    }
    // Soften the joins between puffs a little.
    let k = 2usize;
    let mut out = [0f32; EDGE_N];
    for (i, o) in out.iter_mut().enumerate() {
        let sm: f32 = (0..=2 * k).map(|d| best[(i + EDGE_N + d - k) % EDGE_N]).sum::<f32>() / (2 * k + 1) as f32;
        *o = (best[i] * 0.6 + sm * 0.4).max(sm);
    }
    let max = out.iter().cloned().fold(0.0, f32::max).max(1e-3);
    out.map(|e| e / max * 0.98)
}

/// The cloud's colours, light to deep.
fn orb_colors(m: Mood) -> [Rgba; 4] {
    let p = Palette::new(true);
    match m {
        Mood::Paused => [
            Rgba::hex(0xF5D9E4, 0.82),
            p.canopy_hi.alpha(0.76),
            p.canopy.alpha(0.72),
            p.canopy_deep.alpha(0.74),
        ],
        Mood::Hold => [Rgba::hex(0xFFF5D6, 1.0), Rgba::hex(0xFFD060, 1.0), p.hold, p.hold_deep],
        Mood::Off => [
            Rgba::hex(0xF0F0F4, 1.0),
            Rgba::hex(0xBDBDC6, 1.0),
            Rgba::hex(0x8E8E9A, 1.0),
            Rgba::hex(0x5E5E6A, 1.0),
        ],
        _ => [Rgba::hex(0xFFF2EA, 1.0), p.canopy_hi, p.canopy, p.canopy_deep],
    }
}

/// Echo's cloud: soft and glassy. It breathes while it listens, and its
/// puffs drift and its light turns while it works.
pub(crate) fn orb(pen: &Pen, cx: f32, cy: f32, r: f32, m: Mood, t: f32, phase: f32, hover: bool, voice_level: f32, spin: f32) {
    // Each mood moves its own way (no outer ring/circle, NO rotation/jerks while listening):
    //   idle      very slow, calm breathing morph (~5.0 s cycle);
    //   listening smooth growth (~8-20%, scaled by attack/release smoothed mic level)
    //             + gentle faster phase-continuous morph; ZERO rotation;
    //   thinking  soft morph while its highlight circles;
    //   working   lively morph while its highlight circles;
    //   paused    calm orb (no glow unless ECHO_SCREEN_GLOW=1) + 'Paused · say continue' pill;
    //   waiting   breathes slowly, amber.
    // sqrt: quiet speech already shows, loud speech fills out.
    let vl = voice_level.clamp(0.0, 1.0).sqrt();
    let (amp, light, bob, size_scale, pulse) = match m {
        Mood::Idle => (0.026, 0.25, 1.4, 1.00, 0.012),
        Mood::Listening => (0.05 + 0.09 * vl, 0.45, 0.0, 1.04 + 0.26 * vl, 0.018),
        Mood::Thinking => (0.045, 1.6, 0.8, 1.02, 0.0),
        Mood::Working => (0.045, 2.2, 0.0, 1.03, 0.0),
        Mood::Paused => (0.018, 0.3, 0.4, 0.96, 0.01),
        Mood::Hold => (0.03, 0.4, 0.0, 1.00, 0.025),
        Mood::Off => (0.0, 0.0, 0.0, 1.00, 0.0),
    };
    let breath_rate = if m == Mood::Listening { TAU / 1.4 } else { TAU / 5.0 };
    let r_draw = r * (size_scale + pulse * (t * breath_rate).sin());
    let cy = cy + bob * (t * TAU / 5.0).sin() * (r / 27.0);
    // Phase-continuous morph: passing (phase, amp, 1.0) guarantees ZERO jumps even when mic level changes!
    let wob = (m != Mood::Off).then_some((phase, amp, 1.0));
    // Turns only while thinking, slowly; the turn eases in and out (bar's T_ANIM), so it never jerks.
    let c = orb_colors(m);
    let glow_opt_in = matches!(
        std::env::var("ECHO_SCREEN_GLOW").ok().as_deref().map(str::trim),
        Some("1" | "true" | "TRUE" | "yes")
    );
    let glow = if m == Mood::Paused && !glow_opt_in {
        0.0
    } else {
        (if hover {
            0.52
        } else if m == Mood::Idle {
            0.18
        } else if m == Mood::Listening {
            0.44 + 0.34 * vl
        } else if m == Mood::Paused {
            0.22
        } else if m == Mood::Thinking {
            0.30 + 0.10 * (t * TAU * 0.8).sin()
        } else {
            0.36
        })
        .min(0.84)
    };
    if glow > 0.001 {
        // Keep the ambient soft glow strictly inside the window bounds so it never
        // clips into a flat pink horizontal line at the top edge of the screen.
        let glow_r = (r_draw * (1.38 + 0.14 * vl)).min((cy - 2.0).max(r_draw * 1.12));
        pen.circle(
            cx,
            cy,
            glow_r,
            pen.radial(
                paint::v(cx, cy),
                glow_r,
                glow_r,
                &[(0.45, c[2].alpha(glow)), (1.0, c[2].alpha(0.0))],
            ),
        );
    }
    let r = r_draw;
    let edge = cloud_edge(wob);
    let pts: Vec<(f32, f32)> = edge
        .iter()
        .enumerate()
        .map(|(i, e)| {
            let th = -std::f32::consts::PI + i as f32 * TAU / EDGE_N as f32;
            let th = th + spin;
            (cx + th.cos() * e * r, cy + th.sin() * e * r)
        })
        .collect();
    let Some(shape) = paint::polygon(pen, &pts) else { return };
    let a = -2.27
        + 0.35 * (t * light).sin()
        + if matches!(m, Mood::Thinking | Mood::Working) {
            t * light
        } else {
            0.0
        };
    let (hx, hy) = (cx + a.cos() * 0.5 * r, cy + a.sin() * 0.5 * r);
    pen.fill(
        &shape,
        pen.radial(
            paint::v(hx, hy),
            r * 1.6,
            r * 1.6,
            &[(0.0, c[0]), (0.35, c[1]), (0.7, c[2]), (1.0, c[3])],
        ),
    );
    pen.stroke(&shape, pen.solid(Rgba::hex(0xFFFFFF, 0.35)), 1.3);
    // Gloss: a highlight on top, a little bounce light below.
    pen.ellipse(
        cx - 0.22 * r,
        cy - 0.45 * r,
        0.5 * r,
        0.26 * r,
        pen.radial(
            paint::v(cx - 0.22 * r, cy - 0.45 * r),
            0.5 * r,
            0.26 * r,
            &[(0.0, Rgba::hex(0xFFFFFF, 0.9)), (1.0, Rgba::hex(0xFFFFFF, 0.0))],
        ),
    );
    pen.ellipse(
        cx + 0.15 * r,
        cy + 0.6 * r,
        0.45 * r,
        0.16 * r,
        pen.radial(
            paint::v(cx + 0.15 * r, cy + 0.6 * r),
            0.45 * r,
            0.16 * r,
            &[(0.0, Rgba::hex(0xFFFFFF, 0.25)), (1.0, Rgba::hex(0xFFFFFF, 0.0))],
        ),
    );
}

/// A microphone: a capsule in a U-shaped holder on a short stand.
fn mic_glyph(pen: &Pen, mx: f32, my: f32, k: f32, ink: Rgba) {
    pen.round_rect(mx - 3.4 * k, my - 9.0 * k, 6.8 * k, 11.5 * k, 3.4 * k, pen.solid(ink));
    let (l, r) = (
        paint::v(mx - 6.5 * k, my - 2.0 * k),
        paint::v(mx + 6.5 * k, my - 2.0 * k),
    );
    if let Some(geo) = pen.path(|s| unsafe {
        s.BeginFigure(l, D2D1_FIGURE_BEGIN_HOLLOW);
        s.AddArc(&D2D1_ARC_SEGMENT {
            point: r,
            size: D2D_SIZE_F {
                width: 6.5 * k,
                height: 6.5 * k,
            },
            rotationAngle: 0.0,
            sweepDirection: D2D1_SWEEP_DIRECTION_COUNTER_CLOCKWISE,
            arcSize: D2D1_ARC_SIZE_SMALL,
        });
        s.EndFigure(D2D1_FIGURE_END_OPEN);
    }) {
        pen.stroke(&geo, pen.solid(ink), 1.6 * k);
    }
    pen.line(paint::v(mx, my + 4.5 * k), paint::v(mx, my + 8.5 * k), ink, 1.6 * k);
    pen.line(
        paint::v(mx - 3.5 * k, my + 8.5 * k),
        paint::v(mx + 3.5 * k, my + 8.5 * k),
        ink,
        1.6 * k,
    );
}

/// A dark capsule or bubble.
fn plate(pen: &Pen, x: f32, y: f32, w: f32, h: f32, rad: f32, k: f32) {
    pen.shadow(x, y, w, h, rad, k);
    pen.round_rect(x, y, w, h, rad, pen.solid(Rgba::hex(0x17181E, 1.0)));
    pen.round_rect_line(x, y, w, h, rad, Rgba::hex(0xFFFFFF, 0.10), k);
}

/// The update card (see UpdCard); returns the y under it.
#[allow(clippy::too_many_arguments)]
fn upd_card(
    pen: Option<&Pen>,
    u: &UpdCard,
    title: &paint::Text,
    pct_text: Option<&paint::Text>,
    cx: f32,
    y: f32,
    k: f32,
    p: &Palette,
) -> Result<f32, String> {
    let full_w = UPD_W * k;
    let full_h = 54.0 * k;
    let anim = animations_on();
    let open = if anim { (u.at.elapsed().as_secs_f32() / UPD_OPEN_S).min(1.0) } else { 1.0 };
    let close = match u.out {
        Some(t) if anim => (1.0 - t.elapsed().as_secs_f32() / UPD_CLOSE_S).max(0.0),
        Some(_) => 0.0,
        None => 1.0,
    };
    let Some(pen) = pen else {
        return Ok(y + full_h + 8.0 * k);
    };
    // Opens like the caption: stretched sideways from the middle with a soft
    // overshoot; closes by folding in, shrinking and fading.
    let o = 1.0 - (1.0 - open).powi(3);
    let stretch = (o + 0.06 * (open * std::f32::consts::PI).sin()).min(1.04);
    let shrink = 0.5 + 0.5 * smooth(0.0, 1.0, close);
    let w = (full_h + (full_w - full_h) * stretch).max(full_h) * shrink;
    let h = full_h * (0.82 + 0.18 * smooth(0.0, 0.5, open)) * (0.75 + 0.25 * close);
    let x = cx - w / 2.0;
    let yy = y + (full_h - h) / 2.0;
    let fade = smooth(0.0, 0.6, close) * smooth(0.0, 0.35, open);
    let ca = smooth(0.6, 1.0, open) * smooth(0.45, 1.0, close);
    let rad = (16.0 * k).min(h / 2.0);
    if fade > 0.97 {
        plate(pen, x, yy, w, h, rad, k);
    } else if fade > 0.0 {
        pen.round_rect(x, yy, w, h, rad, pen.solid(Rgba::hex(0x17181E, fade)));
        pen.round_rect_line(x, yy, w, h, rad, Rgba::hex(0xFFFFFF, 0.10 * fade), k);
    }
    if ca <= 0.0 {
        return Ok(y + full_h + 8.0 * k);
    }
    let t = u.at.elapsed().as_secs_f32();
    let since = u.phase_at.elapsed().as_secs_f32();
    let white = Rgba::hex(0xFFFFFF, 1.0);
    // The badge on the left.
    let bx = x + 16.0 * k + 13.0 * k;
    let by = y + full_h / 2.0;
    let br = 13.0 * k;
    match u.phase {
        UpdPhase::Busy | UpdPhase::Progress => {
            pen.ring(bx, by, br - 1.5 * k, white.alpha(0.12 * ca), 2.6 * k);
            // A turning arc in the brand gradient.
            let a0 = t * 5.2;
            let len = 1.6 + 0.6 * (t * 2.1).sin();
            let r = br - 1.5 * k;
            let (s0, s1) = (a0, a0 + len);
            if let Some(geo) = pen.path(|sk| unsafe {
                sk.BeginFigure(paint::v(bx + r * s0.sin(), by - r * s0.cos()), D2D1_FIGURE_BEGIN_HOLLOW);
                sk.AddArc(&windows::Win32::Graphics::Direct2D::D2D1_ARC_SEGMENT {
                    point: paint::v(bx + r * s1.sin(), by - r * s1.cos()),
                    size: D2D_SIZE_F { width: r, height: r },
                    rotationAngle: 0.0,
                    sweepDirection: windows::Win32::Graphics::Direct2D::D2D1_SWEEP_DIRECTION_CLOCKWISE,
                    arcSize: windows::Win32::Graphics::Direct2D::D2D1_ARC_SIZE_SMALL,
                });
                sk.EndFigure(D2D1_FIGURE_END_OPEN);
            }) {
                let g = pen.linear(
                    paint::v(bx - r, by - r),
                    paint::v(bx + r, by + r),
                    &[(0.0, p.canopy_hi.alpha(ca)), (0.5, p.canopy.alpha(ca)), (1.0, p.canopy_deep.alpha(ca))],
                );
                pen.stroke(&geo, g, 2.8 * k);
            }
        }
        UpdPhase::Done | UpdPhase::Failed => {
            let ok = u.phase == UpdPhase::Done;
            // Pop: grows past full size and settles.
            let pop_t = (since / 0.42).min(1.0);
            let pop = if pop_t < 0.6 {
                smooth(0.0, 0.6, pop_t) * 1.18
            } else {
                1.18 - 0.18 * smooth(0.6, 1.0, pop_t)
            };
            let col = if ok { p.landed } else { p.cutaway };
            // A soft halo that spreads out once.
            let halo = (since / 0.7).min(1.0);
            if halo < 1.0 {
                pen.circle(bx, by, br * (1.0 + 0.9 * halo), pen.solid(col.alpha(0.35 * (1.0 - halo) * ca)));
            }
            pen.circle(bx, by, br * pop, pen.solid(col.alpha(ca)));
            // The mark draws itself after the pop.
            let draw = smooth(0.18, 0.62, since);
            let s = br * pop / 13.0 / k * k;
            if ok {
                let p0 = (bx - 5.6 * s, by + 0.2 * s);
                let p1 = (bx - 1.6 * s, by + 4.2 * s);
                let p2 = (bx + 6.0 * s, by - 4.4 * s);
                let l1 = 0.38;
                let a = (draw / l1).min(1.0);
                if draw > 0.0 {
                    pen.line(
                        paint::v(p0.0, p0.1),
                        paint::v(p0.0 + (p1.0 - p0.0) * a, p0.1 + (p1.1 - p0.1) * a),
                        white.alpha(ca),
                        2.6 * k,
                    );
                }
                if draw > l1 {
                    let b2 = ((draw - l1) / (1.0 - l1)).min(1.0);
                    pen.line(
                        paint::v(p1.0, p1.1),
                        paint::v(p1.0 + (p2.0 - p1.0) * b2, p1.1 + (p2.1 - p1.1) * b2),
                        white.alpha(ca),
                        2.6 * k,
                    );
                }
            } else {
                let d = 4.6 * s * draw;
                pen.line(paint::v(bx - d, by - d), paint::v(bx + d, by + d), white.alpha(ca), 2.6 * k);
                pen.line(paint::v(bx + d, by - d), paint::v(bx - d, by + d), white.alpha(ca), 2.6 * k);
            }
        }
    }
    // Title (and the percentage on the right).
    let tx = x + 50.0 * k;
    let right = x + w - 18.0 * k;
    let ty = y + 10.0 * k;
    pen.clip(x, yy, w, h);
    pen.text(title, tx, ty, pen.solid(white.alpha(0.95 * ca)));
    if let Some(pt) = pct_text {
        pen.text(pt, right - pt.width, ty + 1.0 * k, pen.solid(white.alpha(0.62 * ca)));
    }
    // The track.
    let track_x = tx;
    let track_w = (right - tx).max(1.0);
    let track_y = y + full_h - 17.0 * k;
    let th = 5.0 * k;
    pen.round_rect(track_x, track_y, track_w, th, th / 2.0, pen.solid(white.alpha(0.10 * ca)));
    let brand = |a: f32| {
        pen.linear(
            paint::v(track_x, track_y),
            paint::v(track_x + track_w, track_y),
            &[(0.0, p.canopy_hi.alpha(a)), (0.55, p.canopy.alpha(a)), (1.0, p.canopy_deep.alpha(a))],
        )
    };
    match u.phase {
        UpdPhase::Progress => {
            let fw = (track_w * u.shown.clamp(0.0, 1.0)).max(th);
            pen.round_rect(track_x, track_y, fw, th, th / 2.0, brand(ca));
            // A shine that runs along the filled part.
            let band = 46.0 * k;
            let sx = track_x - band + ((t * 0.55) % 1.0) * (fw + band);
            pen.clip(track_x, track_y, fw, th);
            pen.round_rect(
                sx,
                track_y,
                band,
                th,
                th / 2.0,
                pen.linear(
                    paint::v(sx, track_y),
                    paint::v(sx + band, track_y),
                    &[(0.0, white.alpha(0.0)), (0.5, white.alpha(0.55 * ca)), (1.0, white.alpha(0.0))],
                ),
            );
            pen.unclip();
        }
        UpdPhase::Busy => {
            // Indeterminate: a segment glides across and back.
            let seg = track_w * 0.32;
            let ph = (t * 0.9) % 2.0;
            let f = if ph < 1.0 { ph } else { 2.0 - ph };
            let e = f * f * (3.0 - 2.0 * f);
            let sx = track_x + (track_w - seg) * e;
            pen.round_rect(sx, track_y, seg, th, th / 2.0, brand(ca));
        }
        UpdPhase::Done | UpdPhase::Failed => {
            let col = if u.phase == UpdPhase::Done { p.landed } else { p.cutaway };
            let fill = if u.phase == UpdPhase::Done { 1.0 } else { u.shown.clamp(0.05, 1.0) };
            pen.round_rect(track_x, track_y, track_w * fill, th, th / 2.0, pen.solid(col.alpha(0.9 * ca)));
        }
    }
    pen.unclip();
    Ok(y + full_h + 8.0 * k)
}

/// Lays the bar out (and draws it when `pen` is given): its size in physical
/// pixels and where its controls are. A column, centred: the orb; under it
/// the status label (with a stop while a task runs); the text field when
/// open; and Echo's last words in a caption.
fn compose(b: &Bar, k: f32, pen: Option<&Pen>) -> Result<(f32, f32, Vec<(Hit, R)>), String> {
    // The bar's capsules are always dark glass (#17181E), so use the dark-mode Echo palette.
    let p = Palette::new(true);
    let m = MARGIN * k;
    let white = Rgba::hex(0xFFFFFF, 1.0);
    let t = b.started.map(|s| s.elapsed().as_secs_f32()).unwrap_or(0.0);
    let md = mood(b);
    let mut hits = Vec::new();

    // Measure everything first: the window is as wide as its widest part.
    let d = ORB * k;
    let label = status(b)
        .map(|w| paint::text(&w, 12.5 * k, 600, 400.0 * k, false))
        .transpose()?;
    let resume = b.paused && !b.busy;
    let stop = b.busy || b.paused;
    let stop_only = b.busy && !b.paused && b.waiting_ok.is_none() && b.flash.is_none();
    let extra_w = match (resume, stop) {
        (true, true) => 68.0 * k,
        (false, true) => 46.0 * k,
        _ => 24.0 * k,
    };
    let label_w = label.as_ref().map(|t| t.width + extra_w);
    let caption = b
        .caption
        .as_ref()
        .map(|c| paint::text(c, 14.0 * k, 500, CAPTION_W * k - 28.0 * k, true))
        .transpose()?;
    let mut inner_w = d * 1.6;
    if let Some(w) = label_w {
        inner_w = inner_w.max(w);
    }
    if b.expanded {
        inner_w = inner_w.max(INPUT_W * k);
    }
    if let Some(c) = &caption {
        inner_w = inner_w.max(c.width + 28.0 * k);
    }
    let upd_title = b
        .upd
        .as_ref()
        .map(|u| paint::text(&u.title, 13.0 * k, 600, UPD_W * k - 110.0 * k, false))
        .transpose()?;
    let upd_pct = match &b.upd {
        Some(u) if u.phase == UpdPhase::Progress => {
            Some(paint::text(&format!("{}%", (u.shown * 100.0).round() as i32), 12.0 * k, 600, 60.0 * k, false)?)
        }
        _ => None,
    };
    if b.upd.is_some() {
        inner_w = inner_w.max(UPD_W * k);
    }
    let width = inner_w + 2.0 * m;
    let cx = width / 2.0;

    // The orb.
    let oy = m;
    hits.push((
        Hit::Header,
        R {
            x: cx - d / 2.0,
            y: oy,
            w: d,
            h: d,
        },
    ));
    if let Some(pen) = pen {
        orb(
            pen,
            cx,
            oy + d / 2.0,
            d / 2.0,
            md,
            t,
            b.orb_phase,
            b.hover == Some(Hit::Header),
            b.voice_smooth,
            b.spin,
        );
    }
    let mut y = oy + d + 7.0 * k;

    // The label.
    if let (Some(tx), Some(lw)) = (&label, label_w) {
        let h = 26.0 * k;
        let x = cx - lw / 2.0;
        let stop_r = R {
            x: x + lw - 24.0 * k,
            y: y + 3.0 * k,
            w: 20.0 * k,
            h: 20.0 * k,
        };
        let resume_r = R {
            x: stop_r.x - 23.0 * k,
            y: y + 3.0 * k,
            w: 20.0 * k,
            h: 20.0 * k,
        };
        if resume {
            hits.insert(0, (Hit::Resume, resume_r));
        }
        if stop {
            // While working, the whole "Stop" pill is the button.
            let whole = R { x, y, w: lw, h };
            hits.insert(0, (Hit::Stop, if stop_only { whole } else { stop_r }));
        }
        if let Some(pen) = pen {
            plate(pen, x, y, lw, h, h / 2.0, k);
            pen.text(
                tx,
                x + 12.0 * k,
                y + (h - tx.height) / 2.0,
                pen.solid(white.alpha(0.95)),
            );
            if resume {
                let (rx, ry) = (resume_r.x + resume_r.w / 2.0, resume_r.y + resume_r.h / 2.0);
                let hot = b.hover == Some(Hit::Resume);
                pen.circle(
                    rx,
                    ry,
                    9.0 * k,
                    pen.solid(if hot { p.landed } else { p.landed.alpha(0.82) }),
                );
                if let Some(tri) = paint::polygon(
                    pen,
                    &[
                        (rx - 2.3 * k, ry - 3.6 * k),
                        (rx + 3.8 * k, ry),
                        (rx - 2.3 * k, ry + 3.6 * k),
                    ],
                ) {
                    pen.fill(&tri, pen.solid(white));
                }
            }
            if stop {
                let (sx, sy) = (stop_r.x + stop_r.w / 2.0, stop_r.y + stop_r.h / 2.0);
                let hot = b.hover == Some(Hit::Stop);
                pen.circle(
                    sx,
                    sy,
                    9.0 * k,
                    pen.solid(if hot { p.cutaway } else { Rgba::hex(0xFFFFFF, 0.16) }),
                );
                pen.round_rect(sx - 3.2 * k, sy - 3.2 * k, 6.4 * k, 6.4 * k, 1.2 * k, pen.solid(white));
            }
        }
        y += h + 8.0 * k;
    }

    // The text field.
    if b.expanded {
        let w = INPUT_W * k;
        let h = 48.0 * k;
        let x = cx - w / 2.0;
        let send = R {
            x: x + w - 42.0 * k,
            y: y + 7.0 * k,
            w: 34.0 * k,
            h: 34.0 * k,
        };
        let mic = R {
            x: send.x - 38.0 * k,
            y: y + 8.0 * k,
            w: 32.0 * k,
            h: 32.0 * k,
        };
        let field = R {
            x: x + 20.0 * k,
            y,
            w: mic.x - x - 26.0 * k,
            h,
        };
        hits.insert(0, (Hit::Send, send));
        hits.insert(0, (Hit::Mic, mic));
        hits.push((Hit::Input, field));
        if let Some(pen) = pen {
            plate(pen, x, y, w, h, h / 2.0, k);
            if b.focused {
                pen.round_rect_line(
                    x - 1.0 * k,
                    y - 1.0 * k,
                    w + 2.0 * k,
                    h + 2.0 * k,
                    h / 2.0 + 1.0 * k,
                    p.canopy.alpha(0.65),
                    1.5 * k,
                );
            }
            let shown = String::from_utf16_lossy(&b.input);
            pen.clip(field.x, y + 4.0 * k, field.w, h - 8.0 * k);
            let caret_top = y + 15.0 * k;
            let caret_bot = y + h - 15.0 * k;
            if shown.is_empty() {
                let ph = paint::text("Tell Echo what to do", 15.0 * k, 400, field.w, false)?;
                pen.text(&ph, field.x, y + (h - ph.height) / 2.0, pen.solid(white.alpha(0.42)));
                if b.focused && b.caret_on {
                    pen.line(
                        paint::v(field.x, caret_top),
                        paint::v(field.x, caret_bot),
                        white,
                        1.2 * k,
                    );
                }
            } else {
                let tx = paint::text(&shown, 15.0 * k, 400, 100_000.0, false)?;
                let cxr = tx.caret_x(b.caret as u32);
                let scroll = (cxr - field.w + 4.0 * k).max(0.0);
                if b.all {
                    pen.round_rect(
                        field.x - scroll,
                        y + 12.0 * k,
                        tx.width,
                        h - 24.0 * k,
                        3.0 * k,
                        pen.solid(p.sky.alpha(0.4)),
                    );
                }
                pen.text(&tx, field.x - scroll, y + (h - tx.height) / 2.0, pen.solid(white));
                if b.focused && b.caret_on {
                    let xx = field.x - scroll + cxr;
                    pen.line(paint::v(xx, caret_top), paint::v(xx, caret_bot), white, 1.2 * k);
                }
            }
            pen.unclip();
            // The mic.
            let (mx, my) = (mic.x + mic.w / 2.0, mic.y + mic.h / 2.0);
            let hot = b.hover == Some(Hit::Mic) || b.recording;
            if hot {
                pen.circle(
                    mx,
                    my,
                    15.0 * k,
                    pen.solid(if b.recording {
                        p.cutaway.alpha(0.92)
                    } else {
                        Rgba::hex(0xFFFFFF, 0.10)
                    }),
                );
            }
            let ink = white.alpha(if hot { 1.0 } else { 0.72 });
            mic_glyph(pen, mx, my, k, ink);
            // Send: a small orb with an arrow, lit once there is text.
            let (sx, sy) = (send.x + send.w / 2.0, send.y + send.h / 2.0);
            let ready = !b.input.is_empty();
            let c = orb_colors(Mood::Idle);
            if ready {
                pen.circle(
                    sx,
                    sy,
                    16.0 * k,
                    pen.radial(
                        paint::v(sx - 5.0 * k, sy - 6.0 * k),
                        22.0 * k,
                        22.0 * k,
                        &[(0.0, c[0]), (0.35, c[1]), (0.75, c[2]), (1.0, c[3])],
                    ),
                );
            } else {
                pen.circle(sx, sy, 16.0 * k, pen.solid(Rgba::hex(0xFFFFFF, 0.12)));
            }
            let ink = white.alpha(if ready { 1.0 } else { 0.5 });
            pen.line(paint::v(sx, sy + 6.5 * k), paint::v(sx, sy - 6.0 * k), ink, 2.0 * k);
            pen.line(
                paint::v(sx - 5.0 * k, sy - 1.0 * k),
                paint::v(sx, sy - 6.5 * k),
                ink,
                2.0 * k,
            );
            pen.line(
                paint::v(sx + 5.0 * k, sy - 1.0 * k),
                paint::v(sx, sy - 6.5 * k),
                ink,
                2.0 * k,
            );
        }
        y += h + 8.0 * k;
    }

    if let (Some(u), Some(tt)) = (&b.upd, &upd_title) {
        y = upd_card(pen, u, tt, upd_pct.as_ref(), cx, y, k, &p)?;
    }

    // Echo's words: stretch open sideways from the middle, then shrink and fade.
    // The window keeps the full size meanwhile, so only the bubble moves.
    if let Some(c) = &caption {
        let full_w = c.width + 28.0 * k;
        let full_h = c.height + 18.0 * k;
        let (open, close) = caption_anim(b).unwrap_or((1.0, 1.0));
        // Ease out with a touch of overshoot, so it lands softly.
        let o = 1.0 - (1.0 - open).powi(3);
        let stretch = (o + 0.06 * (open * std::f32::consts::PI).sin()).min(1.04);
        let shrink = 0.55 + 0.45 * smooth(0.0, 1.0, close);
        let w = (full_h + (full_w - full_h) * stretch).max(full_h) * shrink;
        let h = full_h * (0.82 + 0.18 * smooth(0.0, 0.5, open)) * (0.8 + 0.2 * close);
        let x = cx - w / 2.0;
        let yy = y + (full_h - h) / 2.0;
        let fade = smooth(0.0, 0.6, close) * smooth(0.0, 0.35, open);
        let text_a = smooth(0.65, 1.0, open) * smooth(0.35, 1.0, close);
        if let Some(pen) = pen {
            let rad = (14.0 * k).min(h / 2.0);
            if fade > 0.97 {
                plate(pen, x, yy, w, h, rad, k);
            } else if fade > 0.0 {
                pen.round_rect(x, yy, w, h, rad, pen.solid(Rgba::hex(0x17181E, fade)));
                pen.round_rect_line(x, yy, w, h, rad, Rgba::hex(0xFFFFFF, 0.10 * fade), k);
            }
            if text_a > 0.0 {
                pen.text(c, cx - c.width / 2.0, y + 9.0 * k, pen.solid(white.alpha(0.95 * text_a)));
            }
        }
        y += full_h + 8.0 * k;
    }
    let _ = m;
    Ok((width, y - 8.0 * k + m, hits))
}

/// Lay out, draw and show the bar where it belongs.
/// Ask for a repaint; however many changes arrive first, it paints once.
fn redraw(b: &mut Bar) {
    if !b.paint_pending && !b.hwnd.is_invalid() {
        b.paint_pending = true;
        // A timer: Windows sends WM_TIMER only once nothing else is queued,
        // so a burst of keys or updates becomes one frame.
        // SAFETY: a timer on our own window.
        unsafe {
            SetTimer(Some(b.hwnd), T_PAINT, 1, None);
        }
    }
}

fn paint_now(b: &mut Bar) {
    b.paint_pending = false;
    if !b.visible {
        return;
    }
    let Some(place) = b.place else { return };
    let k = monitor_k(place);
    let Ok((w, h, _)) = compose(b, k, None) else { return };
    let (wi, hi) = (w.ceil() as i32, h.ceil() as i32);
    // Reuse the canvas while the bar keeps its size (making one costs far
    // more than drawing on it).
    let t0 = Instant::now();
    let mut s = match b.surface.take() {
        Some((sw, sh, s)) if (sw, sh) == (wi, hi) => s,
        _ => match Surface::new_software(wi, hi) {
            Ok(s) => s,
            Err(_) => return,
        },
    };
    let mut hits = Vec::new();
    let drawn = s.draw(|pen| {
        let (_, _, hh) = compose(b, k, Some(pen))?;
        hits = hh;
        Ok(())
    });
    if let Err(e) = drawn {
        store::log(&format!("paint failed: {e}"));
        return;
    }
    let ms = t0.elapsed().as_millis();
    if ms > 30 {
        store::log(&format!("slow frame: {ms} ms ({wi}x{hi})"));
    }
    b.hits = hits;
    let x = place.cx - wi / 2;
    let y = place.top - (MARGIN * k) as i32;
    b.win = (x, y, wi, hi);
    let _ = s.present(b.hwnd, x, y, if b.aside { 0.25 } else { 1.0 });
    b.surface = Some((wi, hi, s));
    // Animate only while something happens; idle, no timer at all.
    let want = frame_ms(b).filter(|_| b.visible);
    // SAFETY: timers on our own window.
    unsafe {
        if want != b.anim {
            match want {
                Some(ms) => {
                    SetTimer(Some(b.hwnd), T_ANIM, ms, None);
                }
                None => {
                    let _ = KillTimer(Some(b.hwnd), T_ANIM);
                }
            }
        }
    }
    b.anim = want;
}

fn hit_at(b: &Bar, sx: i32, sy: i32) -> Option<Hit> {
    let (x, y) = ((sx - b.win.0) as f32, (sy - b.win.1) as f32);
    b.hits.iter().find(|(_, r)| r.has(x, y)).map(|(h, _)| *h)
}

// --- actions --------------------------------------------------------------------

fn send(b: &Bar, v: Value) {
    if let Some(l) = &b.link {
        l.send(v);
    }
}

fn set_noactivate(hwnd: HWND, on: bool) {
    // SAFETY: our own window's style.
    unsafe {
        let ex = GetWindowLongPtrW(hwnd, GWL_EXSTYLE);
        let ex = if on {
            ex | WS_EX_NOACTIVATE.0 as isize
        } else {
            ex & !(WS_EX_NOACTIVATE.0 as isize)
        };
        SetWindowLongPtrW(hwnd, GWL_EXSTYLE, ex);
    }
}

fn focus_input(b: &mut Bar) {
    b.expanded = true;
    if b.focused {
        return;
    }
    // SAFETY: the user just clicked the bar or pressed its hotkey, so this
    // process may take the foreground; the previous window gets it back.
    unsafe {
        let front = GetForegroundWindow();
        if front != b.hwnd {
            b.prev_front = front.0 as isize;
        }
        set_noactivate(b.hwnd, false);
        // Windows lets a window take the keyboard from another app only in
        // step with that app's input queue: join it for the switch.
        let me = GetCurrentThreadId();
        let theirs = if front.is_invalid() {
            0
        } else {
            GetWindowThreadProcessId(front, None)
        };
        let joined = theirs != 0 && theirs != me && AttachThreadInput(me, theirs, true).as_bool();
        let _ = BringWindowToTop(b.hwnd);
        let _ = SetForegroundWindow(b.hwnd);
        let _ = SetFocus(Some(b.hwnd));
        if joined {
            let _ = AttachThreadInput(me, theirs, false);
        }
        if GetForegroundWindow() != b.hwnd {
            // Not ours after all: typing would land in the other app, so
            // don't pretend the field has the keyboard.
            set_noactivate(b.hwnd, true);
            note(b, "Click the field to type");
            return;
        }
        SetTimer(Some(b.hwnd), T_CARET, 530, None);
    }
    b.focused = true;
    b.caret_on = true;
}

fn unfocus(b: &mut Bar, give_back: bool) {
    if !b.focused {
        return;
    }
    b.focused = false;
    set_noactivate(b.hwnd, true);
    // SAFETY: our own timer, and the window that was in front before.
    unsafe {
        let _ = KillTimer(Some(b.hwnd), T_CARET);
        let prev = HWND(b.prev_front as *mut _);
        if give_back && !prev.is_invalid() && IsWindow(Some(prev)).as_bool() {
            let _ = SetForegroundWindow(prev);
        }
    }
}

/// Echo's words (or a note) under the orb, for a while.
fn note(b: &mut Bar, text: &str) {
    let secs = (3.0 + text.trim().chars().count() as f32 * 0.06).min(12.0);
    note_for(b, text, secs);
}

fn note_for(b: &mut Bar, text: &str, secs: f32) {
    let text: String = text.trim().chars().take(240).collect();
    if text.is_empty() {
        return;
    }
    // A new caption over an open one swaps its words; otherwise it opens.
    let showing = b.caption.is_some() && b.caption_out.is_none();
    if !showing {
        b.caption_at = Some(Instant::now());
    }
    b.caption_out = None;
    b.caption = Some(text);
    redraw(b);
    // SAFETY: our own timer.
    unsafe {
        SetTimer(Some(b.hwnd), T_CAPTION, (secs * 1000.0) as u32, None);
    }
}

fn flash(b: &mut Bar, text: &str, secs: u32) {
    b.flash = Some(text.chars().take(200).collect());
    // SAFETY: our own timer.
    unsafe {
        SetTimer(Some(b.hwnd), T_FLASH, secs * 1000, None);
    }
}

/// Opens Echo's menu with that provider's key field ready to paste into.
fn ask_key(b: &mut Bar, act: menu::Act) {
    let state = menu_state(b);
    // SAFETY: our own module's instance handle.
    let instance = unsafe { GetModuleHandleW(None) }.map(|h| h.into()).unwrap_or_default();
    menu::open_key(b.hwnd, state, instance, act);
}

/// The key the chosen planner needs.
fn planner_key(b: &Bar) -> menu::Act {
    menu::PLANNERS.iter().find(|p| p.0 == b.model).unwrap_or(&menu::PLANNERS[0]).2
}

fn key_name(env: &str) -> &'static str {
    menu::KEYS.iter().find(|k| k.2 == env).map(|k| k.1).unwrap_or("API")
}

fn open_tour(b: &mut Bar) {
    // SAFETY: the module handle of this exe.
    let instance = unsafe { GetModuleHandleW(None) }.unwrap_or_default();
    tour::open(b.hwnd, instance.into());
    // Seen once: it does not open by itself again.
    let _ = std::fs::write(store::home().join("tour-seen"), b"1");
}

fn open_panel(b: &mut Bar, tab: &str) {
    // SAFETY: the module handle of this exe.
    let instance = unsafe { GetModuleHandleW(None) }.unwrap_or_default();
    panel::open(b.hwnd, instance.into());
    send(b, json!({"type": "panel.get", "tab": tab}));
}

/// A request picked in the tour: sent as if typed.
fn try_example(b: &mut Bar, text: &str) {
    b.input = text.encode_utf16().collect();
    b.caret = b.input.len();
    submit(b);
}

fn submit(b: &mut Bar) {
    let text = String::from_utf16_lossy(&b.input).trim().to_string();
    if text.is_empty() {
        return;
    }
    if b.link_state != LinkState::Up {
        note(b, "Echo is still starting");
        return;
    }
    if b.busy {
        note(b, "Echo is busy: Stop the task first");
        return;
    }
    // Hand the keyboard back first: the task starts on the screen as the
    // user left it, and the switch must not race the agent's first steps.
    unfocus(b, true);
    b.expanded = false;
    let id = format!("pc-{:08x}", rand_u32());
    send(b, json!({"type": "task.start", "id": id, "text": text}));
    b.input.clear();
    b.caret = 0;
    b.all = false;
    b.steps.clear();
    b.result = None;
    b.flash = None;
    b.task_id = Some(id);
    b.busy = true;
    b.label = "Starting".into();
}

fn rand_u32() -> u32 {
    let t = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    (t as u32) ^ ((t >> 32) as u32).rotate_left(13) ^ std::process::id()
}

fn show(b: &mut Bar, on: bool) {
    b.visible = on;
    if let Some(p) = b.place.as_mut() {
        p.visible = on;
        store::save(*p);
    }
    // SAFETY: our own window.
    unsafe {
        let _ = ShowWindow(b.hwnd, if on { SW_SHOWNOACTIVATE } else { SW_SHOWMINNOACTIVE });
    }
    if on {
        redraw(b);
    } else {
        unfocus(b, true);
        // Hidden: no frames at all.
        // SAFETY: our own timer.
        unsafe {
            let _ = KillTimer(Some(b.hwnd), T_ANIM);
        }
        b.anim = None;
    }
}

fn menu(b: &mut Bar) {
    let state = menu_state(b);
    // SAFETY: our own module's instance handle.
    let instance = unsafe { GetModuleHandleW(None) }.map(|h| h.into()).unwrap_or_default();
    menu::open(b.hwnd, state, instance);
}

fn menu_state(b: &Bar) -> menu::State {
    menu::State {
        busy: b.busy,
        live: b.live,
        voice: b.voice,
        model: menu::PLANNERS.iter().position(|p| p.0 == b.model).unwrap_or(0) as u8,
        keys: b.keys,
        autostart: store::autostart(),
        hotkey: b.hotkey,
        update: !b.update.is_empty(),
    }
}

fn menu_choice(b: &mut Bar, act: menu::Act) {
    use menu::Act;
    match act {
        Act::Update => send(b, json!({"type": "app.update"})),
        Act::Stop => send(b, json!({"type": "task.stop"})),
        Act::Live => {
            if b.live {
                send(b, json!({"type": "live.stop"}));
            } else {
                send(b, json!({"type": "live.start", "source": "pc", "speak": false}));
                flash(b, "Starting Live", 4);
            }
        }
        Act::Voice => send(b, json!({"type": "voice.set", "on": !b.voice})),
        Act::Haiku | Act::Luna | Act::Deep => {
            let (model, name, need) = match act {
                Act::Luna => menu::PLANNERS[1],
                Act::Deep => menu::PLANNERS[2],
                _ => menu::PLANNERS[0],
            };
            if model != b.model {
                b.model = model.into();
                send(b, json!({"type": "settings.set", "model": model}));
                let bit = menu::KEYS.iter().position(|k| k.0 == need).map(|i| 1u8 << i).unwrap_or(0);
                let _ = bit;
                note(b, &format!("Planner: {name}"));
            }
        }
        Act::KeySave => {
            if let Some((env, key)) = menu::take_key() {
                send(b, json!({"type": "key.set", "name": env, "key": key}));
                note(b, &format!("Saving the {} key…", key_name(env)));
            }
        }
        Act::KeyAnthropic | Act::KeyOpenai | Act::KeyDeepseek | Act::KeyGemini => {}
        Act::OpenPlanner | Act::OpenKeys => {}
        Act::Autostart => store::set_autostart(!store::autostart()),
        Act::Hide => show(b, false),
        Act::Tour => open_tour(b),
        Act::Activity => open_panel(b, "activity"),
        Act::Jobs => open_panel(b, "jobs"),
        Act::Quit => {
            send(b, json!({"type": "app.quit"}));
            // SAFETY: ends this thread's message loop.
            unsafe { PostQuitMessage(0) };
        }
    }
}

fn click(b: &mut Bar, hit: Hit) {
    match hit {
        Hit::Header => {
            if b.link_state == LinkState::Failed {
                b.link_state = LinkState::Starting;
            }
            b.expanded = !b.expanded;
            if b.expanded {
                focus_input(b);
            } else {
                unfocus(b, true);
            }
        }
        Hit::Input => focus_input(b),
        Hit::Mic => {
            if b.live {
                note(b, "Live is on: just talk");
            } else {
                send(b, json!({"type": "voice.talk"}));
            }
        }
        Hit::Resume => {
            b.paused = false;
            b.paused_detail = None;
            send(b, json!({"type": "task.resume"}));
        }
        Hit::Stop => {
            b.paused = false;
            b.paused_detail = None;
            send(b, json!({"type": "task.stop"}));
        }
        Hit::Send => submit(b),
    }
}

// --- messages from the bridge ---------------------------------------------------

fn take_link(b: &mut Bar) {
    let msgs = b.link.as_ref().map(|l| l.take()).unwrap_or_default();
    for v in msgs {
        on_message(b, &v);
    }
}

fn on_message(b: &mut Bar, v: &Value) {
    let s = |k: &str| v[k].as_str().unwrap_or_default().to_string();
    match v["type"].as_str().unwrap_or_default() {
        "_link" => {
            b.link_state = match v["state"].as_str() {
                Some("up") => LinkState::Up,
                Some("failed") => LinkState::Failed,
                _ => LinkState::Starting,
            };
            if b.link_state != LinkState::Up {
                b.busy = false;
                b.paused = false;
                b.paused_detail = None;
                b.live = false;
                b.auto_live_sent = false;
                b.voice_level = 0.0;
                b.recording = false;
                b.waiting_ok = None;
            }
            if b.link_state == LinkState::Up {
                if !b.auto_live_sent && std::env::var("ECHO_BAR_NO_AUTO_LISTEN").ok().as_deref() != Some("1") {
                    b.auto_live_sent = true;
                    send(b, json!({"type": "live.start", "speak": false, "auto": true}));
                }
            }
        }
        "status" => {
            b.busy = v["busy"].as_bool().unwrap_or(false);
            b.live = v["live"].as_bool().unwrap_or(false);
            b.voice = v["voice"].as_bool().unwrap_or(false);
            b.recording = v["recording"].as_bool().unwrap_or(false);
            if !b.busy {
                b.waiting_ok = None;
            }
        }
        "settings" => {
            b.model = s("model");
            if let Some(u) = v["update"].as_str() {
                b.update = u.to_string();
            }
            if let Some(list) = v["keys"].as_array() {
                b.keys = menu::KEYS
                    .iter()
                    .enumerate()
                    .filter(|(_, k)| list.iter().any(|n| n.as_str() == Some(k.2)))
                    .fold(0u8, |acc, (i, _)| acc | (1 << i));
            }
            let need = planner_key(b);
            let saved = menu::KEYS.iter().position(|k| k.0 == need).is_some_and(|i| b.keys & (1 << i) != 0);
            tour::setup(|t| t.key = saved);
        }
        "panel" => panel::show(v),
        "panel.changed" => {
            if v["tab"].as_str().is_some_and(panel::shows) {
                send(b, json!({"type": "panel.get", "tab": v["tab"]}));
            }
        }
        "setup" => tour::setup(|t| {
            t.known = true;
            t.choose = v["choose"].as_bool().unwrap_or(false);
            t.light = v["quality"] == "light";
            t.light_fits = v["recommended"] == "light";
            t.vram = v["vram"].as_u64().unwrap_or(0) as u32;
            t.pct = v["pct"].as_u64().map(|p| p as u32);
        }),
        "key.needed" => {
            let env = s("name");
            if let Some(k) = menu::KEYS.iter().find(|k| k.2 == env) {
                ask_key(b, k.0);
            }
        }
        "note" => note(b, &s("text")),
        "update.progress" => {
            let phase = match s("phase").as_str() {
                "download" => UpdPhase::Progress,
                "done" | "latest" => UpdPhase::Done,
                "failed" => UpdPhase::Failed,
                _ => UpdPhase::Busy,
            };
            let pct = (v["pct"].as_f64().unwrap_or(0.0) as f32 / 100.0).clamp(0.0, 1.0);
            let now = Instant::now();
            // The card replaces whatever Echo was saying ("A new Echo is out!").
            if b.caption.is_some() && b.caption_out.is_none() {
                b.caption_out = Some(now);
            }
            let reopen = b.upd.as_ref().is_none_or(|u| u.out.is_some());
            if reopen {
                b.upd = Some(UpdCard { phase, title: String::new(), pct: 0.0, shown: 0.0, at: now, phase_at: now, out: None });
            }
            if let Some(u) = b.upd.as_mut() {
                if u.phase != phase {
                    u.phase_at = now;
                    if phase == UpdPhase::Progress && u.phase != UpdPhase::Progress {
                        u.shown = 0.0;
                    }
                }
                u.phase = phase;
                u.pct = if phase == UpdPhase::Done { 1.0 } else { pct };
                u.title = s("text");
            }
            // SAFETY: our own timers.
            unsafe {
                let _ = KillTimer(Some(b.hwnd), T_UPDCARD);
                match phase {
                    UpdPhase::Done => {
                        SetTimer(Some(b.hwnd), T_UPDCARD, 2600, None);
                    }
                    UpdPhase::Failed => {
                        SetTimer(Some(b.hwnd), T_UPDCARD, 6000, None);
                    }
                    _ => {}
                }
            }
            redraw(b);
        }
        "update.available" => {
            let ver = s("version");
            if !ver.is_empty() && ver != b.update {
                // Long enough to notice when Echo starts with the PC.
                note_for(b, &format!("A new Echo ({ver}) is out! Tell me to update myself, or right-click me and install the update :)"), 20.0);
                b.update = ver;
            }
        }
        "task.paused" => {
            b.paused = v["paused"].as_bool().unwrap_or(false);
            b.paused_detail = v["detail"].as_str().map(str::to_string);
            if b.paused {
                b.busy = false;
                b.waiting_ok = None;
            }
        }
        // The first download: it shows under the cloud, but Echo is not busy with a task.
        "task.update" if v["id"] == "setup" => b.getting_ready = Some(s("label")),
        "task.done" if v["id"] == "setup" => {
            b.getting_ready = None;
            if v["ok"] == true {
                note(b, &s("summary"));
            }
        }
        "task.update" => {
            let id = s("id");
            if b.task_id.as_deref() != Some(id.as_str()) {
                b.task_id = Some(id);
                b.steps.clear();
                b.result = None;
            }
            let label = s("label");
            if v["state"] == "running" {
                b.busy = true;
                b.paused = false;
                b.paused_detail = None;
                if !label.is_empty() && b.steps.last() != Some(&label) && !matches!(label.as_str(), "Starting") {
                    b.steps.push(label.clone());
                    if b.steps.len() > 12 {
                        b.steps.remove(0);
                    }
                }
                b.label = label;
            }
        }
        "task.done" => {
            b.thinking_until = None;
            let ok = v["ok"].as_bool().unwrap_or(false);
            let summary = s("summary");
            b.busy = false;
            b.paused = false;
            b.paused_detail = None;
            b.waiting_ok = None;
            b.label.clear();
            b.result = Some((ok, summary));
            // Replies show ONLY in the cursor bubble, never duplicated under the orb.
        }
        "say" => {
            let t = s("text");
            if !t.is_empty() {
                b.steps.push(format!("“{t}”"));
            }
        }
        "confirm.request" => b.waiting_ok = Some(s("summary")),
        "confirm.resolved" => b.waiting_ok = None,
        "voice.level" => {
            let lvl = v["level"].as_f64().unwrap_or(0.0) as f32;
            b.voice_level = lvl.clamp(0.0, 1.0);
        }
        "echo.control" => match v["action"].as_str().unwrap_or_default() {
            "hide_bar" => show(b, false),
            "show_bar" => show(b, true),
            _ => {}
        },
        "live.state" => {
            b.live = v["on"].as_bool().unwrap_or(false);
            if !b.live {
                b.transcript.clear();
                b.voice_level = 0.0;
                b.voice_smooth = 0.0;
            }
            if let Some(e) = v["error"].as_str() {
                flash(b, &format!("Live: {e}"), 10);
            } else if b.live {
                b.flash = None;
            }
        }
        "live.transcript" => {
            let agent = v["role"] == "agent";
            if !agent && !s("text").trim().is_empty() && !b.busy {
                b.thinking_until = Some(Instant::now() + Duration::from_secs(12));
            } else if agent {
                b.thinking_until = None;
            }
            b.transcript.push((agent, s("text")));
            if b.transcript.len() > 8 {
                b.transcript.remove(0);
            }
        }
        "error" => note(b, &s("message")),
        "bar.show" => {
            show(b, true);
            // Open already listening; text box appears only when the user clicks to type.
            b.expanded = false;
        }
        _ => {}
    }
}

// --- keyboard ---------------------------------------------------------------------

fn is_low(u: u16) -> bool {
    (0xDC00..0xE000).contains(&u)
}

fn key(b: &mut Bar, vk: u16) -> bool {
    // SAFETY: a plain key-state read.
    let ctrl = unsafe { GetKeyState(VK_CONTROL.0 as i32) } < 0;
    match vk {
        v if v == VK_RETURN.0 => submit(b),
        v if v == VK_ESCAPE.0 => {
            // Close the field; what was typed stays for next time.
            b.expanded = false;
            unfocus(b, true);
        }
        v if v == VK_BACK.0 => {
            if b.all {
                b.input.clear();
                b.caret = 0;
                b.all = false;
            } else if b.caret > 0 {
                let from = if ctrl {
                    word_start(&b.input, b.caret)
                } else {
                    b.caret - 1 - usize::from(b.caret >= 2 && is_low(b.input[b.caret - 1]))
                };
                b.input.drain(from..b.caret);
                b.caret = from;
            }
        }
        v if v == VK_DELETE.0 => {
            if b.all {
                b.input.clear();
                b.caret = 0;
                b.all = false;
            } else if b.caret < b.input.len() {
                let n = 1 + usize::from(b.caret + 1 < b.input.len() && is_low(b.input[b.caret + 1]));
                b.input.drain(b.caret..b.caret + n);
            }
        }
        v if v == VK_LEFT.0 => {
            b.all = false;
            if b.caret > 0 {
                b.caret -= 1;
                if b.caret > 0 && is_low(b.input[b.caret]) {
                    b.caret -= 1;
                }
            }
        }
        v if v == VK_RIGHT.0 => {
            b.all = false;
            if b.caret < b.input.len() {
                b.caret += 1;
                if b.caret < b.input.len() && is_low(b.input[b.caret]) {
                    b.caret += 1;
                }
            }
        }
        v if v == VK_HOME.0 => {
            b.all = false;
            b.caret = 0;
        }
        v if v == VK_END.0 => {
            b.all = false;
            b.caret = b.input.len();
        }
        0x41 if ctrl => {
            b.all = !b.input.is_empty();
            b.caret = b.input.len();
        }
        0x56 if ctrl => {
            let t = clipboard();
            insert(
                b,
                &t.encode_utf16().filter(|&u| u != 10 && u != 13).collect::<Vec<u16>>(),
            );
        }
        _ => return false,
    }
    b.caret_on = true;
    true
}

fn word_start(s: &[u16], caret: usize) -> usize {
    let mut i = caret;
    while i > 0 && s[i - 1] == b' ' as u16 {
        i -= 1;
    }
    while i > 0 && s[i - 1] != b' ' as u16 {
        i -= 1;
    }
    i
}

fn insert(b: &mut Bar, units: &[u16]) {
    if b.all {
        b.input.clear();
        b.caret = 0;
        b.all = false;
    }
    if b.input.len() + units.len() > 2000 {
        return;
    }
    for (i, &u) in units.iter().enumerate() {
        b.input.insert(b.caret + i, u);
    }
    b.caret += units.len();
}

pub(crate) fn clipboard() -> String {
    const CF_UNICODETEXT: u32 = 13;
    // SAFETY: the clipboard is opened, read as UTF-16 text and closed here.
    unsafe {
        if OpenClipboard(None).is_err() {
            return String::new();
        }
        let mut out = String::new();
        if let Ok(h) = GetClipboardData(CF_UNICODETEXT) {
            let g = windows::Win32::Foundation::HGLOBAL(h.0);
            let p = GlobalLock(g) as *const u16;
            if !p.is_null() {
                let mut n = 0;
                while *p.add(n) != 0 && n < 4000 {
                    n += 1;
                }
                out = String::from_utf16_lossy(std::slice::from_raw_parts(p, n));
                let _ = GlobalUnlock(g);
            }
        }
        let _ = CloseClipboard();
        out
    }
}

// --- the window -------------------------------------------------------------------

fn injected() -> bool {
    // Freefall's own clicks carry its tag: they never press the bar's buttons.
    // SAFETY: reads the extra info of this thread's last input message.
    unsafe { GetMessageExtraInfo() }.0 as i64 == EVENT_TAG
}

fn screen_pt(hwnd: HWND, lparam: LPARAM) -> POINT {
    let _ = hwnd;
    let mut p = POINT::default();
    // SAFETY: a plain read; layered windows here have their client at the
    // window origin, so the cursor position is what we hit-test.
    unsafe {
        let _ = GetCursorPos(&mut p);
    }
    let _ = lparam;
    p
}

unsafe extern "system" fn wndproc(hwnd: HWND, msg: u32, wparam: WPARAM, lparam: LPARAM) -> LRESULT {
    let handled = with(|b| handle(b, hwnd, msg, wparam, lparam)).flatten();
    match handled {
        Some(r) => r,
        // SAFETY: default handling for everything else.
        None => unsafe { DefWindowProcW(hwnd, msg, wparam, lparam) },
    }
}

fn handle(b: &mut Bar, hwnd: HWND, msg: u32, wparam: WPARAM, lparam: LPARAM) -> Option<LRESULT> {
    if b.hwnd != hwnd {
        return None;
    }
    let done = LRESULT(0);
    match msg {
        tour::WM_TOUR => {
            match wparam.0 {
                tour::PICK_BEST => send(b, json!({"type": "setup.quality", "quality": "best"})),
                tour::PICK_LIGHT => send(b, json!({"type": "setup.quality", "quality": "light"})),
                tour::ADD_KEY => ask_key(b, planner_key(b)),
                i => {
                    if let Some(text) = tour::EXAMPLES.get(i) {
                        try_example(b, text);
                        redraw(b);
                    }
                }
            }
            Some(done)
        }
        panel::WM_PANEL => {
            while let Some(msg) = panel::take() {
                send(b, msg);
            }
            Some(done)
        }
        menu::WM_MENU => {
            if let Some(act) = menu::Act::from(wparam.0) {
                menu_choice(b, act);
                redraw(b);
            }
            Some(done)
        }
        WM_LINK => {
            take_link(b);
            redraw(b);
            Some(done)
        }
        WM_SHOW => {
            show(b, true);
            b.expanded = true;
            redraw(b);
            Some(done)
        }
        STEP_ASIDE => {
            // Freefall's pointer will land here: let input through a moment.
            // SAFETY: our own window's style and timer.
            unsafe {
                let ex = GetWindowLongPtrW(hwnd, GWL_EXSTYLE);
                SetWindowLongPtrW(hwnd, GWL_EXSTYLE, ex | WS_EX_TRANSPARENT.0 as isize);
                SetTimer(Some(hwnd), T_ASIDE, (wparam.0 as u32).clamp(200, 10_000), None);
            }
            if !b.aside {
                b.aside = true;
                redraw(b);
            }
            Some(LRESULT(1))
        }
        WM_TIMER => {
            match wparam.0 {
                T_ANIM => {
                    let now = Instant::now();
                    let dt = b
                        .last_anim
                        .map(|p| now.duration_since(p).as_secs_f32())
                        .unwrap_or(0.033)
                        .clamp(0.005, 0.1);
                    b.last_anim = Some(now);
                    // Asymmetric attack (~80 ms) / release (~300 ms) mic smoothing for silk-smooth growth.
                    let tau = if b.voice_level > b.voice_smooth { 0.08 } else { 0.30 };
                    let alpha = 1.0 - (-dt / tau).exp();
                    b.voice_smooth = (b.voice_smooth + (b.voice_level - b.voice_smooth) * alpha).clamp(0.0, 1.0);
                    b.voice_level *= (-dt / 0.25).exp();
                    let morph_speed = match mood(b) {
                        Mood::Idle => TAU / 5.0,
                        Mood::Listening => (TAU / 1.15) + 1.5 * b.voice_smooth,
                        Mood::Thinking => 2.2,
                        Mood::Working => 3.0,
                        Mood::Paused => TAU / 5.5,
                        Mood::Hold => 1.3,
                        Mood::Off => 0.0,
                    };
                    b.orb_phase = (b.orb_phase + morph_speed * dt) % (TAU * 100.0);
                    // Thinking: a slow turn (~9 s a round), eased in and out over ~0.5 s.
                    let target = if mood(b) == Mood::Thinking { TAU / 9.0 } else { 0.0 };
                    b.spin_vel += (target - b.spin_vel) * (1.0 - (-dt / 0.5).exp());
                    b.spin = (b.spin + b.spin_vel * dt) % TAU;
                    if b.caption_out.is_some() && caption_anim(b).is_none_or(|(_, close)| close <= 0.0) {
                        b.caption = None;
                        b.caption_out = None;
                    }
                    if let Some(u) = b.upd.as_mut() {
                        u.shown += (u.pct - u.shown) * (1.0 - (-dt / 0.35).exp());
                        if u.out.is_some_and(|t| t.elapsed().as_secs_f32() >= UPD_CLOSE_S) {
                            b.upd = None;
                        }
                    }
                }
                T_ASIDE => {
                    // SAFETY: our own window's style and timer.
                    unsafe {
                        let _ = KillTimer(Some(hwnd), T_ASIDE);
                        let ex = GetWindowLongPtrW(hwnd, GWL_EXSTYLE);
                        SetWindowLongPtrW(hwnd, GWL_EXSTYLE, ex & !(WS_EX_TRANSPARENT.0 as isize));
                    }
                    b.aside = false;
                }
                T_CARET => b.caret_on = !b.caret_on,
                T_PAINT => {
                    // SAFETY: our own timer.
                    unsafe {
                        let _ = KillTimer(Some(hwnd), T_PAINT);
                    }
                    paint_now(b);
                    return Some(done);
                }
                T_UPDCARD => {
                    // SAFETY: our own timer.
                    unsafe {
                        let _ = KillTimer(Some(hwnd), T_UPDCARD);
                    }
                    if let Some(u) = b.upd.as_mut() {
                        u.out = Some(Instant::now());
                    }
                    redraw(b);
                }
                T_CAPTION => {
                    // SAFETY: our own timer.
                    unsafe {
                        let _ = KillTimer(Some(hwnd), T_CAPTION);
                    }
                    // Closes with its animation (T_ANIM drops it once it's gone).
                    b.caption_out = Some(Instant::now());
                    redraw(b);
                }
                T_FLASH => {
                    // SAFETY: our own timer.
                    unsafe {
                        let _ = KillTimer(Some(hwnd), T_FLASH);
                    }
                    b.flash = None;
                }
                _ => {}
            }
            redraw(b);
            Some(done)
        }
        WM_HOTKEY => {
            // Ctrl+Alt+Space, Echo's one shortcut: with push to talk on (and Live off)
            // it records a command; otherwise it opens the box to type in.
            if b.voice && !b.live {
                send(b, json!({"type": "voice.talk"}));
            } else if !b.visible {
                show(b, true);
                focus_input(b);
            } else if b.focused {
                b.expanded = false;
                unfocus(b, true);
            } else {
                focus_input(b);
            }
            redraw(b);
            Some(done)
        }
        WM_MOUSEMOVE => {
            if !b.tracking {
                let mut t = TRACKMOUSEEVENT {
                    cbSize: size_of::<TRACKMOUSEEVENT>() as u32,
                    dwFlags: TME_LEAVE,
                    hwndTrack: hwnd,
                    dwHoverTime: 0,
                };
                // SAFETY: tracks the pointer leaving our window.
                unsafe {
                    let _ = TrackMouseEvent(&mut t);
                }
                b.tracking = true;
            }
            let p = screen_pt(hwnd, lparam);
            if let Some((start, from, moved)) = b.drag.as_mut() {
                let (dx, dy) = (p.x - start.x, p.y - start.y);
                if *moved || dx.abs() + dy.abs() > 4 {
                    *moved = true;
                    b.place = Some(store::Place {
                        cx: from.cx + dx,
                        top: from.top + dy,
                        ..*from
                    });
                    redraw(b);
                }
                return Some(done);
            }
            let hover = hit_at(b, p.x, p.y);
            if hover != b.hover {
                b.hover = hover;
                redraw(b);
            }
            Some(done)
        }
        WM_MOUSELEAVE => {
            b.tracking = false;
            if b.hover.is_some() {
                b.hover = None;
                redraw(b);
            }
            Some(done)
        }
        WM_LBUTTONDOWN => {
            if injected() {
                return Some(done);
            }
            let p = screen_pt(hwnd, lparam);
            if hit_at(b, p.x, p.y) == Some(Hit::Header)
                && let Some(place) = b.place
            {
                b.drag = Some((p, place, false));
                // SAFETY: capture for the drag, released on button up.
                unsafe {
                    SetCapture(hwnd);
                }
            }
            Some(done)
        }
        WM_LBUTTONUP => {
            if injected() {
                return Some(done);
            }
            let p = screen_pt(hwnd, lparam);
            if let Some((_, _, moved)) = b.drag.take() {
                // SAFETY: ends the drag's capture.
                unsafe {
                    let _ = ReleaseCapture();
                }
                if moved {
                    if let Some(pl) = b.place
                        && on_a_monitor(pl)
                    {
                        store::save(pl);
                    } else {
                        b.place = Some(default_place());
                    }
                    redraw(b);
                    return Some(done);
                }
            }
            if let Some(hit) = hit_at(b, p.x, p.y) {
                click(b, hit);
                redraw(b);
            }
            Some(done)
        }
        WM_RBUTTONUP => {
            if !injected() {
                menu(b);
                redraw(b);
            }
            Some(done)
        }
        WM_SETCURSOR => {
            let p = screen_pt(hwnd, lparam);
            let cursor = match hit_at(b, p.x, p.y) {
                Some(Hit::Input) => IDC_IBEAM,
                Some(Hit::Header) | None => IDC_ARROW,
                _ => IDC_HAND,
            };
            // SAFETY: sets the system cursor shape.
            unsafe {
                let _ = SetCursor(LoadCursorW(None, cursor).ok());
            }
            Some(LRESULT(1))
        }
        WM_KEYDOWN => {
            if b.focused && key(b, wparam.0 as u16) {
                redraw(b);
                return Some(done);
            }
            None
        }
        WM_CHAR => {
            let u = wparam.0 as u16;
            if b.focused && u >= 0x20 && u != 0x7f {
                insert(b, &[u]);
                b.caret_on = true;
                redraw(b);
            }
            Some(done)
        }
        WM_ACTIVATE => {
            if (wparam.0 & 0xffff) as u32 == WA_INACTIVE && b.focused {
                // Another window took the keyboard: stop typing here.
                unfocus(b, false);
                redraw(b);
            }
            None
        }
        WM_SYSCOMMAND => match (wparam.0 & 0xFFF0) as u32 {
            // The taskbar button: minimise hides the bar, restore brings it back.
            SC_MINIMIZE => {
                show(b, false);
                Some(done)
            }
            SC_RESTORE => {
                show(b, true);
                Some(done)
            }
            _ => None,
        },
        WM_CLOSE => {
            // "Close window" on the taskbar button quits Echo, like the menu.
            send(b, json!({"type": "app.quit"}));
            // SAFETY: ends this thread's message loop.
            unsafe { PostQuitMessage(0) };
            Some(done)
        }
        WM_DISPLAYCHANGE => {
            if let Some(pl) = b.place
                && !on_a_monitor(pl)
            {
                b.place = Some(store::Place {
                    visible: pl.visible,
                    ..default_place()
                });
            }
            redraw(b);
            None
        }
        WM_DESTROY => {
            // Echo hides the Windows cursor while it acts; whatever happened, closing
            // Echo always gives the user their own cursor back.
            // SAFETY: reloads the user's cursor scheme; ends the message loop.
            unsafe {
                let _ = SystemParametersInfoW(SPI_SETCURSORS, 0, None, Default::default());
                PostQuitMessage(0)
            };
            Some(done)
        }
        _ => None,
    }
}

pub fn run(at_login: bool) -> Result<(), String> {
    // SAFETY: one window of our own class on this thread, its message loop,
    // and the hotkey bound to it.
    unsafe {
        let instance = GetModuleHandleW(None).map_err(|e| e.to_string())?;
        let class = WNDCLASSW {
            lpfnWndProc: Some(wndproc),
            hInstance: instance.into(),
            hCursor: LoadCursorW(None, IDC_ARROW).unwrap_or_default(),
            // Resource 1: the Echo icon build.rs embeds (taskbar, Alt+Tab).
            hIcon: LoadIconW(Some(instance.into()), PCWSTR(1 as _)).unwrap_or_default(),
            lpszClassName: CLASS,
            ..Default::default()
        };
        if RegisterClassW(&class) == 0 {
            return Err("could not register the bar's window class".into());
        }
        menu::register(instance.into())?;
        tour::register(instance.into())?;
        panel::register(instance.into())?;
        let hwnd = CreateWindowExW(
            // APPWINDOW: a taskbar button (pinnable) while Echo runs.
            WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_APPWINDOW | WS_EX_NOACTIVATE,
            CLASS,
            w!("Echo"),
            WS_POPUP | WS_SYSMENU | WS_MINIMIZEBOX,
            0,
            0,
            0,
            0,
            None,
            None,
            Some(instance.into()),
            None,
        )
        .map_err(|e| e.to_string())?;
        // Never in a screenshot: not the agent's frames, not the phone's view.
        // (ECHO_BAR_IN_CAPTURE=1: visible in screenshots, for looking at it in tests.)
        if std::env::var("ECHO_BAR_IN_CAPTURE").as_deref() != Ok("1") {
            let _ = SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE);
        }
        let hotkey = RegisterHotKey(Some(hwnd), HOTKEY_ID, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, 0x20).is_ok();
        let place = store::load().filter(|p| on_a_monitor(*p)).unwrap_or_else(default_place);
        let link = Link::start(hwnd, WM_LINK);
        with(|b| {
            b.hwnd = hwnd;
            b.link = Some(link);
            b.place = Some(place);
            b.visible = !at_login || place.visible;
            b.hotkey = hotkey;
            b.started = Some(Instant::now());
            b.model = "haiku".into();
            // The first start: the welcome tour, once.
            if b.visible && !store::home().join("tour-seen").exists() && std::env::var_os("ECHO_NO_TOUR").is_none() {
                open_tour(b);
            }
            if b.visible {
                let _ = ShowWindow(hwnd, SW_SHOWNOACTIVATE);
                redraw(b);
            } else {
                // Hidden: just its taskbar button.
                let _ = ShowWindow(hwnd, SW_SHOWMINNOACTIVE);
            }
        });
        let mut msg = MSG::default();
        while GetMessageW(&mut msg, None, 0, 0).as_bool() {
            let _ = TranslateMessage(&msg);
            DispatchMessageW(&msg);
        }
        // Give the link a moment to send a quit.
        std::thread::sleep(Duration::from_millis(250));
        // Release every window and Direct2D surface now, while the process is
        // whole. Left to thread-local teardown at exit, they were released
        // after Windows had begun unloading, and Echo crashed on quit
        // (0xc000000d in ntdll).
        menu::close();
        with(|b| {
            for t in [T_ANIM, T_ASIDE, T_CARET, T_FLASH, T_CAPTION, T_PAINT] {
                let _ = KillTimer(Some(hwnd), t);
            }
            b.surface = None;
            b.link = None;
        });
        if IsWindow(Some(hwnd)).as_bool() {
            let _ = DestroyWindow(hwnd);
        }
    }
    let _ = RECT::default();
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bar_composes_and_renders_offscreen_with_echo_palette() {
        let _ = freefall_windows::win::init();
        let b = Bar {
            expanded: true,
            focused: true,
            caret_on: true,
            link_state: LinkState::Up,
            busy: true,
            label: "Working".into(),
            input: "Open Notepad".encode_utf16().collect(),
            caret: 12,
            ..Default::default()
        };
        let (w, h, hits) = compose(&b, 2.0, None).unwrap();
        assert!(!hits.is_empty());
        let mut s = Surface::new_software(w.ceil() as i32, h.ceil() as i32).unwrap();
        s.draw(|pen| {
            compose(&b, 2.0, Some(pen))?;
            Ok(())
        })
        .unwrap();
        let png = s.encode_png().unwrap();
        assert_eq!(&png[..8], b"\x89PNG\r\n\x1a\n");
    }

    /// What one idle frame costs, whole and by part (run with --release --ignored --nocapture).
    #[test]
    #[ignore = "a measurement, not a check"]
    fn time_the_idle_cloud() {
        let _ = freefall_windows::win::init();
        let b = Bar { link_state: LinkState::Up, ..Default::default() };
        for k in [1.0f32, 1.5] {
            let (w, h, _) = compose(&b, k, None).unwrap();
            let (wi, hi) = (w.ceil() as i32, h.ceil() as i32);
            for soft in [true, false] {
                let made = Instant::now();
                let mut s = if soft { Surface::new_software(wi, hi) } else { Surface::new(wi, hi) }.unwrap();
                let made = made.elapsed();
                let mut time = |name: &str, f: &mut dyn FnMut(&Pen)| {
                    let mut ms: Vec<f64> = (0..60)
                        .map(|_| {
                            let t = Instant::now();
                            s.draw(|pen| {
                                f(pen);
                                Ok(())
                            })
                            .unwrap();
                            t.elapsed().as_secs_f64() * 1000.0
                        })
                        .collect();
                    ms.sort_by(f64::total_cmp);
                    println!("k={k} {wi}x{hi} software={soft} {name}: median {:.2} ms, worst {:.2}", ms[30], ms[59]);
                };
                time("empty", &mut |_| {});
                time("cloud", &mut |pen| orb(pen, w / 2.0, h / 2.0, 27.0 * k, Mood::Idle, 1.0, 1.0, false, 0.0, 0.0));
                time("whole", &mut |pen| {
                    compose(&b, k, Some(pen)).unwrap();
                });
                println!("k={k} software={soft} surface made in {made:?}");
            }
        }
    }

    /// Frames of the update card (ECHO_UPD_PREVIEWS): each phase over time.
    #[test]
    #[ignore]
    fn write_update_previews() {
        let _ = freefall_windows::win::init();
        let dir = std::path::PathBuf::from(std::env::var("ECHO_UPD_PREVIEWS").expect("set ECHO_UPD_PREVIEWS"));
        std::fs::create_dir_all(&dir).unwrap();
        let ago = |s: f32| Instant::now().checked_sub(Duration::from_secs_f32(s)).unwrap();
        // (name, phase, title, shown, since open, since phase, since close)
        let mut cases: Vec<(String, UpdPhase, &str, f32, f32, f32, Option<f32>)> = Vec::new();
        for (i, t) in [0.04f32, 0.10, 0.16, 0.24, 0.32, 0.6, 1.0].iter().enumerate() {
            cases.push((format!("a{i}"), UpdPhase::Busy, "Checking for updates", 0.0, *t, *t, None));
        }
        for (i, (sh, t)) in [(0.04f32, 1.2f32), (0.18, 1.6), (0.37, 2.0), (0.52, 2.4), (0.71, 2.8), (0.88, 3.2), (1.0, 3.6)].iter().enumerate() {
            cases.push((format!("b{i}"), UpdPhase::Progress, "Updating to v1.0.4", *sh, *t, *t - 1.0, None));
        }
        for (i, t) in [0.0f32, 0.3, 0.6, 0.9].iter().enumerate() {
            cases.push((format!("c{i}"), UpdPhase::Busy, "Installing… back in a few seconds", 1.0, 4.0 + t, *t, None));
        }
        for (i, t) in [0.02f32, 0.08, 0.14, 0.2, 0.28, 0.36, 0.46, 0.6, 0.8, 1.2].iter().enumerate() {
            cases.push((format!("d{i}"), UpdPhase::Done, "Updated to v1.0.4!", 1.0, 0.5 + t, *t, None));
        }
        for (i, t) in [0.04f32, 0.1, 0.16, 0.22, 0.28, 0.33].iter().enumerate() {
            cases.push((format!("e{i}"), UpdPhase::Done, "Updated to v1.0.4!", 1.0, 3.0, 2.6, Some(*t)));
        }
        cases.push(("f0".into(), UpdPhase::Failed, "The download stopped. Try again in a bit", 0.4, 2.0, 1.0, None));
        for (name, phase, title, shown, at, ph, out) in cases {
            let b = Bar {
                link_state: LinkState::Up,
                started: Some(ago(at)),
                upd: Some(UpdCard {
                    phase,
                    title: title.into(),
                    pct: shown,
                    shown,
                    at: ago(at),
                    phase_at: ago(ph),
                    out: out.map(ago),
                }),
                ..Default::default()
            };
            let (w, h, _) = compose(&b, 2.0, None).unwrap();
            let (wi, hi) = (w.ceil() as i32 + 40, h.ceil() as i32 + 40);
            let mut s = Surface::new_software(wi, hi).unwrap();
            s.draw(|pen| {
                pen.round_rect(0.0, 0.0, wi as f32, hi as f32, 0.0, pen.solid(Rgba::hex(0x2B2F3A, 1.0)));
                pen.transform(windows_numerics::Matrix3x2::translation(20.0, 20.0));
                compose(&b, 2.0, Some(pen))?;
                Ok(())
            })
            .unwrap();
            paint::save_png(&s, &dir.join(format!("{name}.png"))).unwrap();
        }
    }

    /// Render orb v2 previews (Idle, Listening quiet, Listening loud, Paused)
    /// into `ECHO_ORB_PREVIEWS` so we can visually inspect no-ring, size growth,
    /// and zero top-edge clip.
    #[test]
    #[ignore]
    fn write_orb_previews() {
        let _ = freefall_windows::win::init();
        let dir = std::path::PathBuf::from(std::env::var("ECHO_ORB_PREVIEWS").expect("set ECHO_ORB_PREVIEWS"));
        std::fs::create_dir_all(&dir).unwrap();
        let cases: &[(&str, Mood, f32, f32)] = &[
            ("after-orb-idle.png", Mood::Idle, 0.0, 1.2),
            ("after-orb-listening-quiet.png", Mood::Listening, 0.12, 0.45),
            ("after-orb-listening-loud.png", Mood::Listening, 0.85, 0.72),
            ("after-orb-paused.png", Mood::Paused, 0.0, 0.5),
        ];
        for (name, m, vl, t) in cases {
            let mut s = Surface::new_software(240, 220).unwrap();
            s.draw(|pen| {
                pen.round_rect(0.0, 0.0, 240.0, 220.0, 0.0, pen.solid(Rgba::hex(0x16171E, 1.0)));
                orb(pen, 120.0, 110.0, 54.0, *m, *t, *t * 2.5, false, *vl, 0.0);
                Ok(())
            })
            .unwrap();
            paint::save_png(&s, &dir.join(name)).unwrap();
        }
    }
}
