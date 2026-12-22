//! Echo's right-click menu, drawn like the bar: a dark rounded panel with
//! switches for the things you turn on and off, a Haiku / Luna choice for the
//! model, and plain rows for the rest. Kept out of screenshots like the bar.
//!
//! Choices go back to the bar as `WM_APP + 0x57` messages (wparam: an `Act`);
//! switches stay open so several can be flipped, the rest close the menu.

use std::cell::RefCell;

use freefall_windows::win::paint::{self, Palette, Pen, Rgba, Surface};
use windows::Win32::Foundation::{HINSTANCE, HWND, LPARAM, LRESULT, POINT, WPARAM};
use windows::Win32::Graphics::Gdi::{GetMonitorInfoW, MONITOR_DEFAULTTONEAREST, MONITORINFO, MonitorFromPoint};
use windows::Win32::UI::HiDpi::{GetDpiForMonitor, MDT_EFFECTIVE_DPI};
use windows::Win32::UI::Input::KeyboardAndMouse::{
    GetAsyncKeyState, TME_LEAVE, TRACKMOUSEEVENT, TrackMouseEvent, VK_DOWN, VK_ESCAPE, VK_LBUTTON, VK_RBUTTON,
    VK_RETURN, VK_UP,
};
use windows::Win32::UI::WindowsAndMessaging::{
    CreateWindowExW, DefWindowProcW, DestroyWindow, GetCursorPos, GetForegroundWindow, GetMessageExtraInfo, IDC_ARROW,
    IsWindow, KillTimer, LoadCursorW, PostMessageW, RegisterClassW, SW_SHOW, SetForegroundWindow, SetTimer,
    SetWindowDisplayAffinity, ShowWindow, WA_INACTIVE, WDA_EXCLUDEFROMCAPTURE, WM_ACTIVATE, WM_APP, WM_DESTROY,
    WM_CHAR, WM_KEYDOWN, WM_LBUTTONUP, WM_MOUSEMOVE, WM_TIMER, WNDCLASSW, WS_EX_LAYERED, WS_EX_TOOLWINDOW, WS_EX_TOPMOST,
    WS_POPUP,
};
use windows::core::{PCWSTR, w};

pub const CLASS: PCWSTR = w!("EchoMenuWindow");
/// To the bar: the user chose `wparam` (an `Act`).
pub const WM_MENU: u32 = WM_APP + 0x57;
const WM_MOUSELEAVE: u32 = 0x02A3;
const T_WATCH: usize = 1;
const EVENT_TAG: i64 = freefall_client_core::safety::EVENT_TAG;

#[derive(Debug, Clone, Copy, PartialEq)]
pub enum Act {
    Stop = 1,
    Live,
    Voice,
    Haiku,
    Luna,
    Deep,
    Autostart,
    Update,
    Hide,
    Quit,
    OpenPlanner,
    OpenKeys,
    KeyAnthropic,
    KeyOpenai,
    KeyDeepseek,
    KeyGemini,
    /// The key typed in the menu is ready: the bar takes it with `take_key`.
    KeySave,
    Tour,
    Activity,
    Jobs,
}

/// A key typed into the menu, waiting for the bar to send it (env name, key).
static PENDING_KEY: std::sync::Mutex<Option<(&'static str, String)>> = std::sync::Mutex::new(None);

/// The key the user just saved in the menu, once.
pub fn take_key() -> Option<(&'static str, String)> {
    PENDING_KEY.lock().ok()?.take()
}

/// The planner models, in menu order: (id the bridge uses, name shown, key it needs).
pub const PLANNERS: [(&str, &str, Act); 3] = [
    ("haiku", "Claude Haiku 5.5", Act::KeyAnthropic),
    ("luna", "GPT-6 Luna", Act::KeyOpenai),
    ("deepseek", "DeepSeek V4.1 Flash", Act::KeyDeepseek),
];
/// Key rows: (act, provider name, env name). Bit i of `State::keys` = saved.
pub const KEYS: [(Act, &str, &str); 4] = [
    (Act::KeyAnthropic, "Anthropic", "ANTHROPIC_API_KEY"),
    (Act::KeyOpenai, "OpenAI", "OPENAI_API_KEY"),
    (Act::KeyDeepseek, "DeepSeek", "DEEPSEEK_API_KEY"),
    (Act::KeyGemini, "Gemini", "GEMINI_API_KEY"),
];

fn key_bit(a: Act) -> u8 {
    KEYS.iter().position(|k| k.0 == a).map(|i| 1u8 << i).unwrap_or(0)
}

impl Act {
    pub fn from(n: usize) -> Option<Act> {
        use Act::*;
        [
            Stop, Live, Voice, Haiku, Luna, Deep, Autostart, Update, Hide, Quit, OpenPlanner, OpenKeys,
            KeyAnthropic, KeyOpenai, KeyDeepseek, KeyGemini, KeySave, Tour, Activity, Jobs,
        ]
            .into_iter()
            .find(|a| *a as usize == n)
    }
}

/// What the menu shows as on or off when it opens.
#[derive(Clone, Copy, Default)]
pub struct State {
    pub busy: bool,
    pub live: bool,
    pub voice: bool,
    /// Index into PLANNERS.
    pub model: u8,
    /// Saved keys, one bit per KEYS row.
    pub keys: u8,
    pub autostart: bool,
    pub hotkey: bool,
    /// A newer Echo is out (the bridge checks GitHub on start and every few hours).
    pub update: bool,
}

#[derive(Clone, Copy, PartialEq)]
enum Row {
    Plain(Act),
    Switch(Act),
    /// A section that opens in place (Planner, API keys), its value on the right.
    Expand(Act),
    /// An indented choice inside an open section.
    Sub(Act),
    /// The key field under a key row, while the user pastes a key.
    Edit(Act),
    Line,
}

struct Menu {
    hwnd: HWND,
    owner: HWND,
    front: HWND,
    state: State,
    rows: Vec<Row>,
    hover: Option<Hot>,
    k: f32,
    pos: (i32, i32),
    hits: Vec<(Hot, (f32, f32, f32, f32))>,
    surface: Option<(i32, i32, Surface)>,
    tracking: bool,
    open: Option<Act>,
    /// The key row being edited, and what was typed (never drawn as text).
    editing: Option<Act>,
    buf: Vec<u16>,
}

impl Drop for Menu {
    fn drop(&mut self) {
        self.buf.iter_mut().for_each(|u| *u = 0);
    }
}

#[derive(Clone, Copy, PartialEq, Debug)]
enum Hot {
    Row(usize),
}

thread_local! {
    static MENU: RefCell<Option<Menu>> = const { RefCell::new(None) };
}

const W: f32 = 264.0;
const ROW: f32 = 36.0;
const PAD: f32 = 7.0;
const MARGIN: f32 = 16.0;

fn label(a: Act, s: &State) -> (&'static str, Option<&'static str>) {
    match a {
        Act::Stop => ("Stop the task", None),
        Act::Live => ("Live conversation", None),
        Act::Voice => ("Push to talk", Some("Ctrl+Alt+Space")),
        Act::Autostart => ("Start with Windows", None),
        Act::Update => if s.update { ("Install the update", Some("New")) } else { ("Check for updates", None) },
        Act::Hide => ("Hide", None),
        Act::Quit => ("Quit Echo", None),
        Act::Tour => ("How to use Echo", None),
        Act::Activity => ("Activity and cost", None),
        Act::Jobs => ("Saved jobs", None),
        Act::OpenPlanner => ("Planner", Some(PLANNERS[(s.model as usize).min(2)].1)),
        Act::OpenKeys => ("API keys", None),
        Act::KeySave => ("Save", None),
        Act::Haiku => (PLANNERS[0].1, None),
        Act::Luna => (PLANNERS[1].1, None),
        Act::Deep => (PLANNERS[2].1, None),
        Act::KeyAnthropic | Act::KeyOpenai | Act::KeyDeepseek | Act::KeyGemini => {
            let i = KEYS.iter().position(|k| k.0 == a).unwrap_or(0);
            (KEYS[i].1, Some(if s.keys & key_bit(a) != 0 { "Saved · change" } else { "Add key" }))
        }
    }
}

fn is_on(a: Act, s: &State) -> bool {
    match a {
        Act::Live => s.live,
        Act::Voice => s.voice,
        Act::Autostart => s.autostart,
        _ => false,
    }
}

pub fn register(instance: HINSTANCE) -> Result<(), String> {
    // SAFETY: registers our window class.
    unsafe {
        let class = WNDCLASSW {
            lpfnWndProc: Some(wndproc),
            hInstance: instance,
            hCursor: LoadCursorW(None, IDC_ARROW).unwrap_or_default(),
            lpszClassName: CLASS,
            ..Default::default()
        };
        if RegisterClassW(&class) == 0 {
            return Err("could not register the menu's window class".into());
        }
    }
    Ok(())
}

/// Opens the menu at the pointer (closing one already open).
fn build(state: &State, open: Option<Act>, editing: Option<Act>) -> Vec<Row> {
    let mut rows = Vec::new();
    if state.busy {
        rows.push(Row::Plain(Act::Stop));
        rows.push(Row::Line);
    }
    rows.extend([
        Row::Switch(Act::Live),
        Row::Switch(Act::Voice),
        Row::Switch(Act::Autostart),
        Row::Line,
        Row::Expand(Act::OpenPlanner),
    ]);
    if open == Some(Act::OpenPlanner) {
        rows.extend([Row::Sub(Act::Haiku), Row::Sub(Act::Luna), Row::Sub(Act::Deep)]);
    }
    rows.push(Row::Expand(Act::OpenKeys));
    if open == Some(Act::OpenKeys) {
        for k in KEYS.iter() {
            rows.push(Row::Sub(k.0));
            if editing == Some(k.0) {
                rows.push(Row::Edit(k.0));
            }
        }
    }
    rows.extend([Row::Line, Row::Plain(Act::Activity), Row::Plain(Act::Jobs), Row::Line, Row::Plain(Act::Tour), Row::Plain(Act::Update), Row::Plain(Act::Hide), Row::Plain(Act::Quit)]);
    rows
}

/// Opens the menu at the pointer (closing one already open).
pub fn open(owner: HWND, state: State, instance: HINSTANCE) {
    open_at(owner, state, instance, None);
}

/// Opens the menu with the API keys section open and the field for `edit` ready to paste into.
pub fn open_key(owner: HWND, state: State, instance: HINSTANCE, edit: Act) {
    open_at(owner, state, instance, Some(edit));
}

fn open_at(owner: HWND, state: State, instance: HINSTANCE, edit: Option<Act>) {
    close();
    let open = edit.map(|_| Act::OpenKeys);
    let rows = build(&state, open, edit);
    // SAFETY: a popup window of our own class, and plain monitor queries.
    unsafe {
        let mut pt = POINT::default();
        let _ = GetCursorPos(&mut pt);
        let mon = MonitorFromPoint(pt, MONITOR_DEFAULTTONEAREST);
        let (mut dx, mut dy) = (96u32, 96u32);
        let _ = GetDpiForMonitor(mon, MDT_EFFECTIVE_DPI, &mut dx, &mut dy);
        let k = dx.max(96) as f32 / 96.0;
        let mut info = MONITORINFO {
            cbSize: size_of::<MONITORINFO>() as u32,
            ..Default::default()
        };
        let _ = GetMonitorInfoW(mon, &mut info);
        let (w, h) = size(&rows, k);
        let m = (MARGIN * k) as i32;
        // The panel's corner at the pointer, kept on the screen.
        let wa = info.rcWork;
        let mut x = pt.x - m + (4.0 * k) as i32;
        let mut y = pt.y - m + (4.0 * k) as i32;
        if x + w as i32 - m > wa.right {
            x = pt.x - w as i32 + m;
        }
        if y + h as i32 - m > wa.bottom {
            y = pt.y - h as i32 + m;
        }
        x = x.max(wa.left - m);
        y = y.max(wa.top - m);
        let Ok(hwnd) = CreateWindowExW(
            WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_TOOLWINDOW,
            CLASS,
            w!("Echo menu"),
            WS_POPUP,
            x,
            y,
            0,
            0,
            Some(owner),
            None,
            Some(instance),
            None,
        ) else {
            return;
        };
        if std::env::var("ECHO_BAR_IN_CAPTURE").as_deref() != Ok("1") {
            let _ = SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE);
        }
        let front = GetForegroundWindow();
        MENU.with(|c| {
            *c.borrow_mut() = Some(Menu {
                hwnd,
                owner,
                front,
                state,
                rows,
                hover: None,
                k,
                pos: (x, y),
                hits: Vec::new(),
                surface: None,
                tracking: false,
                open,
                editing: edit,
                buf: Vec::new(),
            })
        });
        paint_now();
        let _ = ShowWindow(hwnd, SW_SHOW);
        let _ = SetForegroundWindow(hwnd);
        // Closes on a click anywhere else, even if Windows kept the focus
        // elsewhere.
        SetTimer(Some(hwnd), T_WATCH, 40, None);
    }
}

pub fn close() {
    let m = MENU.with(|c| c.borrow_mut().take());
    if let Some(m) = m {
        // SAFETY: our own window; hand the keyboard back to where it was.
        unsafe {
            let fg = GetForegroundWindow();
            let _ = DestroyWindow(m.hwnd);
            if (fg == m.hwnd || fg == m.owner)
                && !m.front.is_invalid()
                && m.front != m.owner
                && IsWindow(Some(m.front)).as_bool()
            {
                let _ = SetForegroundWindow(m.front);
            }
        }
    }
}

fn size(rows: &[Row], k: f32) -> (f32, f32) {
    let h: f32 = rows
        .iter()
        .map(|r| if *r == Row::Line { 9.0 } else { ROW })
        .sum::<f32>()
        + 2.0 * PAD;
    ((W + 2.0 * MARGIN) * k, (h + 2.0 * MARGIN) * k)
}

fn white(a: f32) -> Rgba {
    Rgba::hex(0xFFFFFF, a)
}

fn accent(pen: &Pen, p: &Palette, x0: f32, x1: f32) -> Option<windows::Win32::Graphics::Direct2D::ID2D1Brush> {
    pen.linear(
        paint::v(x0, 0.0),
        paint::v(x1, 0.0),
        &[(0.0, p.canopy_hi), (0.52, p.canopy), (1.0, p.canopy_deep)],
    )
}

fn draw(m: &Menu, pen: &Pen) -> Result<Vec<(Hot, (f32, f32, f32, f32))>, String> {
    let p = Palette::new(true);
    let k = m.k;
    let mg = MARGIN * k;
    let (w, h) = size(&m.rows, k);
    let (pw, ph) = (w - 2.0 * mg, h - 2.0 * mg);
    let rad = 14.0 * k;
    pen.shadow(mg, mg, pw, ph, rad, k);
    pen.round_rect(mg, mg, pw, ph, rad, pen.solid(Rgba::hex(0x17181E, 1.0)));
    pen.round_rect_line(mg, mg, pw, ph, rad, white(0.10), k);
    let mut hits = Vec::new();
    let mut y = mg + PAD * k;
    let x = mg + PAD * k;
    let rw = pw - 2.0 * PAD * k;
    for (i, row) in m.rows.iter().enumerate() {
        if *row == Row::Line {
            pen.line(
                paint::v(x + 8.0 * k, y + 4.5 * k),
                paint::v(x + rw - 8.0 * k, y + 4.5 * k),
                white(0.08),
                k,
            );
            y += 9.0 * k;
            continue;
        }
        let rh = ROW * k;
        let hot = m.hover == Some(Hot::Row(i));
        if let Row::Edit(a) = row {
            // A dark field with dots for what was pasted, and a Save pill.
            let rh = ROW * k;
            let (fx, fy, fh) = (x + 26.0 * k, y + 4.0 * k, rh - 8.0 * k);
            let sw = 58.0 * k;
            let fw = rw - 26.0 * k - sw - 6.0 * k;
            pen.round_rect(fx, fy, fw, fh, 8.0 * k, pen.solid(Rgba::hex(0x0B0B10, 1.0)));
            pen.round_rect_line(fx, fy, fw, fh, 8.0 * k, p.canopy.alpha(0.7), 1.2 * k);
            let name = KEYS.iter().find(|kk| kk.0 == *a).map(|kk| kk.1).unwrap_or("API");
            let (txt, ink) = if m.buf.is_empty() {
                (format!("Paste your {name} key"), white(0.40))
            } else {
                ("•".repeat(m.buf.len().min(26)), white(0.92))
            };
            let t = paint::text(&txt, 12.5 * k, 500, fw - 16.0 * k, false)?;
            pen.clip(fx + 8.0 * k, fy, fw - 16.0 * k, fh);
            pen.text(&t, fx + 10.0 * k, fy + (fh - t.height) / 2.0, pen.solid(ink));
            pen.unclip();
            let sx = fx + fw + 6.0 * k;
            hits.push((Hot::Row(i), (sx, fy, sw, fh)));
            if m.buf.is_empty() {
                pen.round_rect(sx, fy, sw, fh, fh / 2.0, pen.solid(white(0.10)));
            } else {
                pen.round_rect(sx, fy, sw, fh, fh / 2.0, accent(pen, &p, sx, sx + sw));
            }
            let st = paint::text("Save", 12.5 * k, 600, sw, false)?;
            let a = if m.buf.is_empty() { 0.45 } else { 1.0 };
            pen.text(&st, sx + (sw - st.width) / 2.0, fy + (fh - st.height) / 2.0, pen.solid(white(a)));
            y += rh;
            continue;
        }
        let (act, danger) = match row {
            Row::Plain(a) | Row::Switch(a) | Row::Expand(a) | Row::Sub(a) => (*a, *a == Act::Stop),
            Row::Edit(_) | Row::Line => (Act::Hide, false),
        };
        hits.push((Hot::Row(i), (x, y, rw, rh)));
        if hot {
            let bg = if danger { p.cutaway.alpha(0.22) } else { white(0.07) };
            pen.round_rect(x, y, rw, rh, 9.0 * k, pen.solid(bg));
        }
        let (text, hint) = label(act, &m.state);
        let sub = matches!(row, Row::Sub(_));
        let ink = if danger {
            Rgba::hex(0xFF7B94, 1.0)
        } else if sub {
            white(0.80)
        } else {
            white(0.92)
        };
        let indent = if sub { 30.0 } else { 12.0 } * k;
        let t = paint::text(text, if sub { 13.0 } else { 13.5 } * k, 500, rw, false)?;
        pen.text(&t, x + indent, y + (rh - t.height) / 2.0, pen.solid(ink));
        let right = x + rw - 12.0 * k;
        match row {
            Row::Switch(a) => {
                let on = is_on(*a, &m.state);
                let (sw, sh) = (34.0 * k, 20.0 * k);
                let (sx, sy) = (right - sw, y + (rh - sh) / 2.0);
                if on {
                    pen.round_rect(sx, sy, sw, sh, sh / 2.0, accent(pen, &p, sx, sx + sw));
                } else {
                    pen.round_rect(sx, sy, sw, sh, sh / 2.0, pen.solid(white(0.16)));
                }
                let kx = if on { sx + sw - sh / 2.0 } else { sx + sh / 2.0 };
                pen.circle(kx, sy + sh / 2.0, sh / 2.0 - 2.5 * k, pen.solid(white(1.0)));
                if let Some(hint) = hint {
                    let ht = paint::text(hint, 11.5 * k, 400, rw, false)?;
                    pen.text(
                        &ht,
                        sx - 10.0 * k - ht.width,
                        y + (rh - ht.height) / 2.0,
                        pen.solid(white(0.38)),
                    );
                }
            }
            Row::Plain(_) => {
                if let Some(hint) = hint.filter(|h| !h.is_empty()) {
                    let ht = paint::text(hint, 11.5 * k, 400, rw, false)?;
                    pen.text(
                        &ht,
                        right - ht.width,
                        y + (rh - ht.height) / 2.0,
                        pen.solid(white(0.38)),
                    );
                }
            }
            Row::Expand(a) => {
                // The value, then a chevron that turns when open.
                let open = m.open == Some(*a);
                let cx = right - 4.0 * k;
                let cy = y + rh / 2.0;
                let d = 3.5 * k;
                let (p1, p2, p3) = if open {
                    ((cx - d, cy - d / 2.0), (cx, cy + d / 2.0), (cx + d, cy - d / 2.0))
                } else {
                    ((cx - d / 2.0, cy - d), (cx + d / 2.0, cy), (cx - d / 2.0, cy + d))
                };
                pen.line(paint::v(p1.0, p1.1), paint::v(p2.0, p2.1), white(0.55), 1.4 * k);
                pen.line(paint::v(p2.0, p2.1), paint::v(p3.0, p3.1), white(0.55), 1.4 * k);
                let value: Option<String> = match a {
                    Act::OpenKeys => {
                        let n = m.state.keys.count_ones();
                        Some(if n == 0 { "None yet".into() } else { format!("{n} saved") })
                    }
                    _ => hint.map(str::to_string),
                };
                if let Some(v) = value {
                    let ht = paint::text(&v, 12.0 * k, 500, rw, false)?;
                    pen.text(&ht, right - 16.0 * k - ht.width, y + (rh - ht.height) / 2.0, pen.solid(white(0.50)));
                }
            }
            Row::Sub(a) => {
                let pick = PLANNERS.iter().position(|pl| match a {
                    Act::Haiku => pl.0 == "haiku",
                    Act::Luna => pl.0 == "luna",
                    Act::Deep => pl.0 == "deepseek",
                    _ => false,
                });
                if let Some(j) = pick {
                    if j == m.state.model as usize {
                        // A lit dot for the chosen planner.
                        let (dx, dy) = (x + 16.0 * k, y + rh / 2.0);
                        pen.circle(dx, dy, 4.0 * k, accent(pen, &p, dx - 4.0 * k, dx + 4.0 * k));
                    }
                    if m.state.keys & key_bit(PLANNERS[j].2) == 0 {
                        let ht = paint::text("needs a key", 11.5 * k, 400, rw, false)?;
                        pen.text(&ht, right - ht.width, y + (rh - ht.height) / 2.0, pen.solid(Rgba::hex(0xFFB088, 0.85)));
                    }
                } else if let Some(h) = hint {
                    let saved = m.state.keys & key_bit(*a) != 0;
                    let ht = paint::text(h, 11.5 * k, 500, rw, false)?;
                    let c = if saved { Rgba::hex(0x9FE3B8, 0.9) } else { white(0.45) };
                    pen.text(&ht, right - ht.width, y + (rh - ht.height) / 2.0, pen.solid(c));
                }
            }
            Row::Edit(_) | Row::Line => {}
        }
        y += rh;
    }
    Ok(hits)
}

fn paint_now() {
    MENU.with(|c| {
        let mut g = c.borrow_mut();
        let Some(m) = g.as_mut() else { return };
        let (w, h) = size(&m.rows, m.k);
        let (wi, hi) = (w.ceil() as i32, h.ceil() as i32);
        let mut s = match m.surface.take() {
            Some((sw, sh, s)) if (sw, sh) == (wi, hi) => s,
            _ => match Surface::new_software(wi, hi) {
                Ok(s) => s,
                Err(_) => return,
            },
        };
        let mut hits = Vec::new();
        let drawn = s.draw(|pen| {
            hits = draw(m, pen)?;
            Ok(())
        });
        if drawn.is_ok() {
            m.hits = hits;
            let _ = s.present(m.hwnd, m.pos.0, m.pos.1, 1.0);
        }
        m.surface = Some((wi, hi, s));
    });
}

fn hot_at(m: &Menu, x: f32, y: f32) -> Option<Hot> {
    m.hits
        .iter()
        .find(|(_, (rx, ry, rw, rh))| x >= *rx && x < rx + rw && y >= *ry && y < ry + rh)
        .map(|(h, _)| *h)
}

fn choose(hot: Hot) {
    let picked = MENU.with(|c| {
        let mut g = c.borrow_mut();
        let m = g.as_mut()?;
        let Hot::Row(i) = hot;
        let row = *m.rows.get(i)?;
        let act = match row {
            Row::Plain(a) | Row::Switch(a) | Row::Expand(a) | Row::Sub(a) => a,
            Row::Edit(_) => Act::KeySave,
            Row::Line => return None,
        };
        // Switches flip in place and the menu stays; sections open in place;
        // the rest close it.
        let (stay, post) = match act {
            Act::Live => {
                m.state.live = !m.state.live;
                (true, true)
            }
            Act::Voice => {
                m.state.voice = !m.state.voice;
                (true, true)
            }
            Act::Autostart => {
                m.state.autostart = !m.state.autostart;
                (true, true)
            }
            Act::OpenPlanner | Act::OpenKeys => {
                m.open = if m.open == Some(act) { None } else { Some(act) };
                m.editing = None;
                m.rows = build(&m.state, m.open, None);
                m.hover = None;
                (true, false)
            }
            Act::KeyAnthropic | Act::KeyOpenai | Act::KeyDeepseek | Act::KeyGemini => {
                // The field opens right under the row; typing goes there.
                m.editing = if m.editing == Some(act) { None } else { Some(act) };
                m.buf.iter_mut().for_each(|u| *u = 0);
                m.buf.clear();
                m.rows = build(&m.state, m.open, m.editing);
                m.hover = None;
                (true, false)
            }
            Act::KeySave => {
                let Some(edit) = m.editing else { return None };
                let key: String = String::from_utf16_lossy(&m.buf).trim().to_string();
                if key.is_empty() {
                    return None;
                }
                let env = KEYS.iter().find(|kk| kk.0 == edit).map(|kk| kk.2)?;
                if let Ok(mut p) = PENDING_KEY.lock() {
                    *p = Some((env, key));
                }
                m.buf.iter_mut().for_each(|u| *u = 0);
                m.buf.clear();
                m.state.keys |= key_bit(edit);
                m.editing = None;
                m.rows = build(&m.state, m.open, None);
                m.hover = None;
                (true, true)
            }
            Act::Haiku | Act::Luna | Act::Deep => {
                m.state.model = match act {
                    Act::Luna => 1,
                    Act::Deep => 2,
                    _ => 0,
                };
                // No key for it yet: open its key field right here.
                let need = PLANNERS[m.state.model as usize].2;
                if m.state.keys & key_bit(need) == 0 {
                    m.open = Some(Act::OpenKeys);
                    m.editing = Some(need);
                    m.rows = build(&m.state, m.open, m.editing);
                    m.hover = None;
                }
                (true, true)
            }
            _ => (false, true),
        };
        Some((m.owner, act, stay, post))
    });
    let Some((owner, act, stay, post)) = picked else { return };
    if stay {
        paint_now();
    } else {
        close();
    }
    if post {
        // SAFETY: a message to the bar's window.
        unsafe {
            let _ = PostMessageW(Some(owner), WM_MENU, WPARAM(act as usize), LPARAM(0));
        }
    }
}

fn injected() -> bool {
    // SAFETY: reads the extra info of this thread's last input message.
    unsafe { GetMessageExtraInfo() }.0 as i64 == EVENT_TAG
}

unsafe extern "system" fn wndproc(hwnd: HWND, msg: u32, wparam: WPARAM, lparam: LPARAM) -> LRESULT {
    let xy = || {
        (
            (lparam.0 & 0xffff) as i16 as f32,
            ((lparam.0 >> 16) & 0xffff) as i16 as f32,
        )
    };
    match msg {
        WM_MOUSEMOVE => {
            let (x, y) = xy();
            let changed = MENU.with(|c| {
                let mut g = c.borrow_mut();
                let m = g.as_mut()?;
                if !m.tracking {
                    let mut t = TRACKMOUSEEVENT {
                        cbSize: size_of::<TRACKMOUSEEVENT>() as u32,
                        dwFlags: TME_LEAVE,
                        hwndTrack: hwnd,
                        dwHoverTime: 0,
                    };
                    // SAFETY: asks for WM_MOUSELEAVE on our window.
                    let _ = unsafe { TrackMouseEvent(&mut t) };
                    m.tracking = true;
                }
                let h = hot_at(m, x, y);
                (h != m.hover).then(|| m.hover = h)
            });
            if changed.is_some() {
                paint_now();
            }
            LRESULT(0)
        }
        WM_MOUSELEAVE => {
            MENU.with(|c| {
                if let Some(m) = c.borrow_mut().as_mut() {
                    m.hover = None;
                    m.tracking = false;
                }
            });
            paint_now();
            LRESULT(0)
        }
        WM_LBUTTONUP => {
            if !injected() {
                let (x, y) = xy();
                let hot = MENU.with(|c| c.borrow().as_ref().and_then(|m| hot_at(m, x, y)));
                match hot {
                    Some(h) => choose(h),
                    None => {
                        // The shadow around the panel: a click outside.
                        let inside = MENU.with(|c| {
                            c.borrow().as_ref().is_some_and(|m| {
                                let (w, h) = size(&m.rows, m.k);
                                let mg = MARGIN * m.k;
                                x >= mg && y >= mg && x < w - mg && y < h - mg
                            })
                        });
                        if !inside {
                            close();
                        }
                    }
                }
            }
            LRESULT(0)
        }
        WM_CHAR => {
            let ch = wparam.0 as u16;
            let typed = MENU.with(|c| {
                let mut g = c.borrow_mut();
                let m = g.as_mut()?;
                m.editing?;
                if ch == 0x16 {
                    // Ctrl+V
                    let clip: Vec<u16> = super::bar::clipboard().trim().encode_utf16().collect();
                    m.buf.extend(clip.into_iter().filter(|u| *u > 0x20 && *u < 0x7F));
                } else if ch == 0x08 {
                    m.buf.pop();
                } else if ch > 0x20 && ch < 0x7F && m.buf.len() < 300 {
                    m.buf.push(ch);
                }
                Some(())
            });
            if typed.is_some() {
                paint_now();
            }
            LRESULT(0)
        }
        WM_KEYDOWN => {
            let vk = wparam.0 as u16;
            let editing = MENU.with(|c| c.borrow().as_ref().and_then(|m| m.editing));
            if let Some(edit) = editing {
                if vk == VK_ESCAPE.0 {
                    MENU.with(|c| {
                        if let Some(m) = c.borrow_mut().as_mut() {
                            m.buf.iter_mut().for_each(|u| *u = 0);
                            m.buf.clear();
                            m.editing = None;
                            m.rows = build(&m.state, m.open, None);
                        }
                    });
                    paint_now();
                } else if vk == VK_RETURN.0 {
                    let at = MENU.with(|c| {
                        c.borrow().as_ref().and_then(|m| m.rows.iter().position(|r| *r == Row::Edit(edit)))
                    });
                    if let Some(i) = at {
                        choose(Hot::Row(i));
                    }
                }
                return LRESULT(0);
            }
            if vk == VK_ESCAPE.0 {
                close();
            } else if vk == VK_UP.0 || vk == VK_DOWN.0 {
                MENU.with(|c| {
                    if let Some(m) = c.borrow_mut().as_mut() {
                        let rows: Vec<usize> = (0..m.rows.len())
                            .filter(|i| matches!(m.rows[*i], Row::Plain(_) | Row::Switch(_)))
                            .collect();
                        let cur = match m.hover {
                            Some(Hot::Row(i)) => rows.iter().position(|r| *r == i),
                            _ => None,
                        };
                        let next = match (cur, vk == VK_DOWN.0) {
                            (None, true) => 0,
                            (None, false) => rows.len() - 1,
                            (Some(p), true) => (p + 1) % rows.len(),
                            (Some(p), false) => (p + rows.len() - 1) % rows.len(),
                        };
                        m.hover = Some(Hot::Row(rows[next]));
                    }
                });
                paint_now();
            } else if vk == VK_RETURN.0 {
                let hot = MENU.with(|c| c.borrow().as_ref().and_then(|m| m.hover));
                if let Some(h) = hot {
                    choose(h);
                }
            }
            LRESULT(0)
        }
        WM_ACTIVATE => {
            if (wparam.0 & 0xffff) as u32 == WA_INACTIVE {
                close();
            }
            LRESULT(0)
        }
        WM_TIMER => {
            // A press anywhere outside the panel closes it.
            // SAFETY: reads the pointer and the mouse buttons.
            let outside_press = unsafe {
                let down = GetAsyncKeyState(VK_LBUTTON.0 as i32) < 0 || GetAsyncKeyState(VK_RBUTTON.0 as i32) < 0;
                let mut pt = POINT::default();
                let _ = GetCursorPos(&mut pt);
                down && MENU.with(|c| {
                    c.borrow().as_ref().is_some_and(|m| {
                        let (w, h) = size(&m.rows, m.k);
                        let mg = (MARGIN * m.k) as i32;
                        let (x, y) = (pt.x - m.pos.0, pt.y - m.pos.1);
                        !(x >= mg && y >= mg && x < w as i32 - mg && y < h as i32 - mg)
                    })
                })
            };
            if outside_press {
                close();
            }
            LRESULT(0)
        }
        WM_DESTROY => {
            // SAFETY: our own timer.
            unsafe {
                let _ = KillTimer(Some(hwnd), T_WATCH);
            }
            LRESULT(0)
        }
        // SAFETY: default handling for everything else.
        _ => unsafe { DefWindowProcW(hwnd, msg, wparam, lparam) },
    }
}
