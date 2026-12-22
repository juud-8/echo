//! Echo's welcome tour: a short card with a looping scene for each step
//! (talk, type, watch it work, stop, the vision model and the API key while
//! they are still to do, the menu), drawn with the bar's own
//! cloud and pills, so it always looks like the Echo the user has. Shown once
//! after the first start and again from the menu ("How to use Echo").
//!
//! The last step offers a few requests to try; choosing one goes back to the
//! bar as `WM_TOUR` (wparam: index into `EXAMPLES`), like the menu's choices.

use std::cell::RefCell;
use std::time::Instant;

use freefall_windows::win::paint::{self, Palette, Pen, Rgba, Surface};
use windows::Win32::Foundation::{HINSTANCE, HWND, LPARAM, LRESULT, POINT, WPARAM};
use windows::Win32::Graphics::Gdi::{GetMonitorInfoW, MONITOR_DEFAULTTONEAREST, MONITORINFO, MonitorFromPoint};
use windows::Win32::UI::HiDpi::{GetDpiForMonitor, MDT_EFFECTIVE_DPI};
use windows::Win32::UI::Input::KeyboardAndMouse::{VK_ESCAPE, VK_LEFT, VK_RETURN, VK_RIGHT};
use windows::Win32::UI::WindowsAndMessaging::{
    CreateWindowExW, DefWindowProcW, DestroyWindow, GetCursorPos, IDC_ARROW, KillTimer, LoadCursorW, PostMessageW,
    RegisterClassW, SW_SHOW, SetForegroundWindow, SetTimer, SetWindowDisplayAffinity, ShowWindow,
    WDA_EXCLUDEFROMCAPTURE, WM_APP, WM_DESTROY, WM_KEYDOWN, WM_LBUTTONUP, WM_MOUSEMOVE, WM_TIMER, WNDCLASSW,
    WS_EX_LAYERED, WS_EX_TOOLWINDOW, WS_EX_TOPMOST, WS_POPUP,
};
use windows::core::{PCWSTR, w};

use crate::bar::{Mood, orb};

pub const CLASS: PCWSTR = w!("EchoTourWindow");
/// To the bar: try `EXAMPLES[wparam]`.
pub const WM_TOUR: u32 = WM_APP + 0x58;
const T_FRAME: usize = 1;

/// To the bar, as wparam: use this vision model, or open the key field.
pub const PICK_BEST: usize = 10;
pub const PICK_LIGHT: usize = 11;
pub const ADD_KEY: usize = 20;

/// Requests the last step offers to try: harmless, quick, and they show off
/// different things (an app, the web, Settings).
pub const EXAMPLES: [&str; 3] = [
    "Open Notepad and write a short poem about clouds",
    "What's the weather in Madrid right now?",
    "Show me where to change my display scale",
];
/// What the tour's buttons say for them.
const EXAMPLE_LABELS: [&str; 3] = ["Write a poem", "Weather in Madrid", "Find display scale"];

struct Step {
    title: &'static str,
    body: &'static str,
}

const STEPS: [Step; 4] = [
    Step {
        title: "Say it or type it",
        body: "Tell Echo what you want done, in your own words. Or click the cloud and type it.",
    },
    Step {
        title: "Pick Echo's vision model",
        body: "It runs on this PC and finds what to click. It downloads while you look around.",
    },
    Step {
        title: "Add an API key, now or later",
        body: "Echo plans with it. Skip it for now, and Echo asks when it needs one.",
    },
    Step {
        title: "Everything else is a right-click away",
        body: "Live, the model, API keys, updates and more. Or try one of these now.",
    },
];

const MODEL: usize = 1;
const KEY: usize = 2;
const MENU: usize = 3;

/// What the setup steps show, from the bridge ("setup" and "settings").
#[derive(Clone, Default)]
pub struct Setup {
    /// The bridge has said how the setup stands.
    pub known: bool,
    /// A vision model is still to download, so there is a choice.
    pub choose: bool,
    pub light: bool,
    pub light_fits: bool,
    pub vram: u32,
    /// The download, while it runs.
    pub pct: Option<u32>,
    pub key: bool,
}

pub fn setup(change: impl FnOnce(&mut Setup)) {
    SETUP.with(|s| change(&mut s.borrow_mut()));
}

/// The steps to show: the model and the key only while they are still to do.
fn pages(s: &Setup, now: usize) -> Vec<usize> {
    (0..STEPS.len())
        .filter(|&i| i == now || !((i == MODEL && s.known && !s.choose) || (i == KEY && s.key)))
        .collect()
}

#[derive(Clone, Copy, PartialEq, Debug)]
enum Hot {
    Back,
    Next,
    Close,
    Dot(usize),
    Example(usize),
    Pick(bool),
    AddKey,
}

struct Tour {
    hwnd: HWND,
    owner: HWND,
    k: f32,
    pos: (i32, i32),
    step: usize,
    since: Instant,
    hover: Option<Hot>,
    hits: Vec<(Hot, (f32, f32, f32, f32))>,
    surface: Option<Surface>,
}

thread_local! {
    static TOUR: RefCell<Option<Tour>> = const { RefCell::new(None) };
    static SETUP: RefCell<Setup> = RefCell::new(Setup::default());
}

const W: f32 = 560.0;
const SCENE_H: f32 = 340.0;
const H: f32 = 500.0;
const MARGIN: f32 = 24.0;

fn white(a: f32) -> Rgba {
    Rgba::hex(0xFFFFFF, a)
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
            return Err("could not register the tour's window class".into());
        }
    }
    Ok(())
}

/// Opens the tour in the middle of the screen the pointer is on.
pub fn open(owner: HWND, instance: HINSTANCE) {
    close();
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
        let wa = info.rcWork;
        let (w, h) = ((W + 2.0 * MARGIN) * k, (H + 2.0 * MARGIN) * k);
        let x = wa.left + ((wa.right - wa.left) - w as i32) / 2;
        let y = wa.top + ((wa.bottom - wa.top) - h as i32) / 2;
        let Ok(hwnd) = CreateWindowExW(
            WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_TOOLWINDOW,
            CLASS,
            w!("Welcome to Echo"),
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
        TOUR.with(|c| {
            *c.borrow_mut() = Some(Tour {
                hwnd,
                owner,
                k,
                pos: (x, y),
                step: 0,
                since: Instant::now(),
                hover: None,
                hits: Vec::new(),
                surface: None,
            })
        });
        paint_now();
        let _ = ShowWindow(hwnd, SW_SHOW);
        let _ = SetForegroundWindow(hwnd);
        // About 30 frames a second while the card is open.
        SetTimer(Some(hwnd), T_FRAME, 33, None);
    }
}

pub fn close() {
    let t = TOUR.with(|c| c.borrow_mut().take());
    if let Some(t) = t {
        // SAFETY: our own window.
        unsafe {
            let _ = DestroyWindow(t.hwnd);
        }
    }
}

// --- the scenes ---------------------------------------------------------------

/// 0..1 over [a, b], eased.
fn ease(t: f32, a: f32, b: f32) -> f32 {
    let x = ((t - a) / (b - a)).clamp(0.0, 1.0);
    x * x * (3.0 - 2.0 * x)
}

fn lerp(a: f32, b: f32, x: f32) -> f32 {
    a + (b - a) * x
}

/// How long each step's scene runs before it starts again.
const LOOP: [f32; 4] = [TALK_S + 5.6, 6.0, 5.6, 5.0];

fn pointer(pen: &Pen, x: f32, y: f32, k: f32, tint: Option<Rgba>) {
    let s = 1.15 * k;
    let pts = [
        (0.0, 0.0),
        (0.0, 16.0),
        (4.2, 12.3),
        (7.0, 18.4),
        (9.6, 17.3),
        (6.9, 11.3),
        (12.0, 11.3),
    ];
    let outline: Vec<(f32, f32)> = pts.iter().map(|(a, b)| (x + a * s, y + b * s)).collect();
    if let Some(g) = paint::polygon(pen, &outline) {
        pen.fill(&g, pen.solid(tint.unwrap_or(white(1.0))));
        pen.stroke(&g, pen.solid(Rgba::hex(0x101014, 0.9)), 1.3 * k);
    }
}

fn ripple(pen: &Pen, x: f32, y: f32, p: f32, k: f32) {
    if p > 0.0 && p < 1.0 {
        pen.ring(x, y, (6.0 + 18.0 * p) * k, white(0.55 * (1.0 - p)), 2.0 * k);
    }
}

/// A dark pill like the bar's label, centred on `cx`; returns the stop button's centre.
fn pill(pen: &Pen, cx: f32, y: f32, text: &str, stop: bool, stop_hot: bool, k: f32) -> Result<(f32, f32), String> {
    let p = Palette::new(true);
    let t = paint::text(text, 12.5 * k, 600, 400.0 * k, false)?;
    let h = 26.0 * k;
    let w = t.width + if stop { 46.0 } else { 24.0 } * k;
    let x = cx - w / 2.0;
    pen.shadow(x, y, w, h, h / 2.0, k);
    pen.round_rect(x, y, w, h, h / 2.0, pen.solid(Rgba::hex(0x17181E, 1.0)));
    pen.round_rect_line(x, y, w, h, h / 2.0, white(0.10), k);
    pen.text(&t, x + 12.0 * k, y + (h - t.height) / 2.0, pen.solid(white(0.95)));
    let (sx, sy) = (x + w - 14.0 * k, y + h / 2.0);
    if stop {
        pen.circle(sx, sy, 9.0 * k, pen.solid(if stop_hot { p.cutaway } else { white(0.16) }));
        pen.round_rect(sx - 3.2 * k, sy - 3.2 * k, 6.4 * k, 6.4 * k, 1.2 * k, pen.solid(white(1.0)));
    }
    Ok((sx, sy))
}

fn bubble(pen: &Pen, cx: f32, y: f32, text: &str, k: f32) -> Result<(), String> {
    if text.is_empty() {
        return Ok(());
    }
    let t = paint::text(text, 13.5 * k, 500, 380.0 * k, true)?;
    let (w, h) = (t.width + 26.0 * k, t.height + 16.0 * k);
    let x = cx - w / 2.0;
    pen.shadow(x, y, w, h, 12.0 * k, k);
    pen.round_rect(x, y, w, h, 12.0 * k, pen.solid(Rgba::hex(0x17181E, 1.0)));
    pen.round_rect_line(x, y, w, h, 12.0 * k, white(0.10), k);
    pen.text(&t, x + 13.0 * k, y + 8.0 * k, pen.solid(white(0.95)));
    Ok(())
}

/// The first `n` characters of `s` (typing).
fn typed(s: &str, frac: f32) -> String {
    let n = (s.chars().count() as f32 * frac.clamp(0.0, 1.0)).round() as usize;
    s.chars().take(n).collect()
}

/// The first step shows talking, then typing.
const TALK_S: f32 = 4.6;

fn scene(pen: &Pen, step: usize, t: f32, x0: f32, y0: f32, w: f32, h: f32, k: f32) -> Result<(), String> {
    let p = Palette::new(true);
    // The sky: our own dusk gradient, Echo's colours at the horizon.
    pen.clip(x0, y0, w, h);
    pen.round_rect(
        x0,
        y0,
        w,
        h,
        14.0 * k,
        pen.linear(
            paint::v(0.0, y0),
            paint::v(0.0, y0 + h),
            &[
                (0.0, Rgba::hex(0x15173A, 1.0)),
                (0.55, Rgba::hex(0x3A2E6B, 1.0)),
                (1.0, p.canopy_hi.mix(p.canopy, 0.5).alpha(0.85)),
            ],
        ),
    );
    // Everything in the scene a size up: it is the tour's picture.
    let kk = k;
    let k = k * 1.3;
    let cx = x0 + w / 2.0;
    let r = 30.0 * k;
    let oy = y0 + if step == MENU || step == MODEL { 52.0 * k } else { 0.34 * h };
    let _ = kk;
    match step {
        0 if t < TALK_S => {
            // Listening, the voice level moving with the words, the words appearing.
            let talking = ease(t, 0.5, 0.8) * (1.0 - ease(t, 3.4, 3.7));
            let level = talking * (0.45 + 0.35 * (t * 9.0).sin().abs());
            orb(pen, cx, oy, r, Mood::Listening, t, 0.0, false, level, 0.0);
            pill(pen, cx, oy + r + 8.0 * k, "Listening", false, false, k)?;
            let said = typed("“Write milk, eggs and bread in Notepad”", ease(t, 0.6, 3.3));
            bubble(pen, cx, oy + r + 48.0 * k, &said, k)?;
        }
        0 => {
            let t = t - TALK_S;
            // The pointer clicks the cloud, the field opens, the request is typed.
            let click_at = 1.2;
            let (px, py) = (
                lerp(x0 + w - 70.0 * k, cx + 6.0 * k, ease(t, 0.2, click_at)),
                lerp(y0 + h - 40.0 * k, oy + 6.0 * k, ease(t, 0.2, click_at)),
            );
            orb(pen, cx, oy, r, Mood::Idle, t, 0.0, t > 0.9 && t < 1.6, 0.0, 0.0);
            if t > click_at + 0.1 {
                let fw = 380.0 * k;
                let fh = 44.0 * k;
                let fx = cx - fw / 2.0;
                let fy = oy + r + 14.0 * k;
                let open = ease(t, click_at + 0.1, click_at + 0.4);
                pen.shadow(fx, fy, fw, fh, fh / 2.0, k);
                pen.round_rect(fx, fy, fw, fh, fh / 2.0, pen.solid(Rgba::hex(0x17181E, open)));
                pen.round_rect_line(fx, fy, fw, fh, fh / 2.0, p.canopy.alpha(0.6 * open), 1.2 * k);
                let words = typed("Find cheap flights to Rome in March", ease(t, 1.8, 4.0));
                let (txt, ink) = if words.is_empty() {
                    ("Tell Echo what to do".to_string(), white(0.40))
                } else {
                    (words, white(0.95))
                };
                let tx = paint::text(&txt, 14.0 * k, 400, fw - 40.0 * k, false)?;
                pen.text(&tx, fx + 20.0 * k, fy + (fh - tx.height) / 2.0, pen.solid(ink));
                if (t * 2.0).fract() < 0.6 {
                    let cxr = fx + 20.0 * k + if txt.starts_with("Tell") { 0.0 } else { tx.width + 2.0 * k };
                    pen.line(paint::v(cxr, fy + 12.0 * k), paint::v(cxr, fy + fh - 12.0 * k), white(0.9), 1.2 * k);
                }
                // The send arrow lights up when Enter goes.
                let sx = fx + fw - 24.0 * k;
                let sy = fy + fh / 2.0;
                let sent = t > 4.3;
                pen.circle(sx, sy, 14.0 * k, pen.solid(if sent { p.canopy } else { white(0.12) }));
                pen.line(paint::v(sx, sy + 6.0 * k), paint::v(sx, sy - 6.0 * k), white(1.0), 2.0 * k);
                pen.line(paint::v(sx - 5.0 * k, sy - 1.0 * k), paint::v(sx, sy - 6.5 * k), white(1.0), 2.0 * k);
                pen.line(paint::v(sx + 5.0 * k, sy - 1.0 * k), paint::v(sx, sy - 6.5 * k), white(1.0), 2.0 * k);
            }
            // The shortcut, as a key cap.
            let kt = paint::text("Ctrl + Alt + Space", 12.0 * k, 600, 200.0 * k, false)?;
            let (kw, kh) = (kt.width + 20.0 * k, 26.0 * k);
            let (kx, ky) = (x0 + w - kw - 14.0 * k, y0 + h - kh - 12.0 * k);
            pen.round_rect(kx, ky, kw, kh, 7.0 * k, pen.solid(white(0.10)));
            pen.round_rect_line(kx, ky, kw, kh, 7.0 * k, white(0.25), k);
            pen.text(&kt, kx + 10.0 * k, ky + (kh - kt.height) / 2.0, pen.solid(white(0.85)));
            if t < click_at + 0.6 {
                ripple(pen, cx + 6.0 * k, oy + 6.0 * k, (t - click_at) / 0.5, k);
                pointer(pen, px, py, k, None);
            }
        }
        MODEL => orb(pen, cx, oy, r, Mood::Idle, t, 0.0, false, 0.0, 0.0),
        KEY => {
            // A key goes into the field, and it is saved.
            orb(pen, cx, oy, r, Mood::Idle, t, 0.0, false, 0.0, 0.0);
            let (fw, fh) = (330.0 * k, 44.0 * k);
            let (fx, fy) = (cx - fw / 2.0, oy + r + 14.0 * k);
            let saved = ease(t, 3.4, 3.7);
            pen.shadow(fx, fy, fw, fh, fh / 2.0, k);
            pen.round_rect(fx, fy, fw, fh, fh / 2.0, pen.solid(Rgba::hex(0x17181E, 1.0)));
            pen.round_rect_line(fx, fy, fw, fh, fh / 2.0, p.canopy.alpha(0.6), 1.2 * k);
            let words = typed("sk-ant-••••••••••••••••", ease(t, 0.8, 2.6));
            let ink = white(if words.is_empty() { 0.40 } else { 0.95 });
            let shown = if words.is_empty() { "Paste your key".to_string() } else { words };
            let tx = paint::text(&shown, 14.0 * k, 400, fw - 40.0 * k, false)?;
            pen.text(&tx, fx + 20.0 * k, fy + (fh - tx.height) / 2.0, pen.solid(ink));
            let (sx, sy) = (fx + fw - 24.0 * k, fy + fh / 2.0);
            pen.circle(sx, sy, 14.0 * k, pen.solid(white(0.12)));
            pen.circle(sx, sy, 14.0 * k, pen.solid(p.canopy.alpha(saved)));
            pen.line(paint::v(sx - 5.0 * k, sy + 0.5 * k), paint::v(sx - 1.5 * k, sy + 4.0 * k), white(1.0), 2.0 * k);
            pen.line(paint::v(sx - 1.5 * k, sy + 4.0 * k), paint::v(sx + 5.5 * k, sy - 4.0 * k), white(1.0), 2.0 * k);
            pill(pen, cx, fy + fh + 14.0 * k, "Kept encrypted on this PC", false, false, k)?;
        }
        _ => {
            // A right-click on the cloud opens the menu.
            let click_at = 1.2;
            let (px, py) = (
                lerp(x0 + 70.0 * k, cx + 4.0 * k, ease(t, 0.2, click_at)),
                lerp(y0 + h - 30.0 * k, oy + 4.0 * k, ease(t, 0.2, click_at)),
            );
            orb(pen, cx, oy, r, Mood::Listening, t, 0.0, false, 0.0, 0.0);
            if t > click_at {
                let rows = ["Live conversation", "Planner", "How to use Echo", "Check for updates", "Quit Echo"];
                let (mx, my, mw) = (cx + 8.0 * k, oy + 8.0 * k, 190.0 * k);
                let rh = 26.0 * k;
                let mh = rh * rows.len() as f32 + 10.0 * k;
                let open = ease(t, click_at, click_at + 0.2);
                pen.shadow(mx, my, mw, mh, 10.0 * k, k);
                pen.round_rect(mx, my, mw, mh, 10.0 * k, pen.solid(Rgba::hex(0x17181E, open)));
                pen.round_rect_line(mx, my, mw, mh, 10.0 * k, white(0.10 * open), k);
                let hot = ((t - click_at - 0.6) / 0.7).floor();
                for (i, row) in rows.iter().enumerate() {
                    let ry = my + 5.0 * k + i as f32 * rh;
                    if hot >= 0.0 && hot as usize == i {
                        pen.round_rect(mx + 5.0 * k, ry, mw - 10.0 * k, rh, 7.0 * k, pen.solid(white(0.07)));
                    }
                    let rt = paint::text(row, 12.0 * k, 500, mw, false)?;
                    pen.text(&rt, mx + 14.0 * k, ry + (rh - rt.height) / 2.0, pen.solid(white(0.9 * open)));
                    if i == 0 {
                        // Live's switch, on.
                        let (tx, ty) = (mx + mw - 40.0 * k, ry + rh / 2.0);
                        pen.round_rect(tx, ty - 7.0 * k, 26.0 * k, 14.0 * k, 7.0 * k, pen.solid(p.canopy.alpha(open)));
                        pen.circle(tx + 19.0 * k, ty, 5.0 * k, pen.solid(white(open)));
                    }
                }
                let hy = my + 5.0 * k + hot.clamp(0.0, rows.len() as f32 - 1.0) * rh + rh / 2.0;
                pointer(pen, mx + 60.0 * k, if hot >= 0.0 { hy } else { py }, k, None);
            } else {
                pointer(pen, px, py, k, None);
            }
            ripple(pen, cx + 4.0 * k, oy + 4.0 * k, (t - click_at) / 0.5, k);
        }
    }
    pen.unclip();
    Ok(())
}

// --- the card -------------------------------------------------------------------

fn button(pen: &Pen, x: f32, y: f32, text: &str, primary: bool, hot: bool, k: f32) -> Result<f32, String> {
    let p = Palette::new(true);
    let t = paint::text(text, 13.0 * k, 600, 300.0 * k, false)?;
    let (w, h) = (t.width + 32.0 * k, 34.0 * k);
    if primary {
        let g = pen.linear(
            paint::v(x, 0.0),
            paint::v(x + w, 0.0),
            &[(0.0, p.canopy_hi), (0.52, p.canopy), (1.0, p.canopy_deep)],
        );
        pen.round_rect(x, y, w, h, h / 2.0, g);
        if hot {
            pen.round_rect(x, y, w, h, h / 2.0, pen.solid(white(0.12)));
        }
    } else {
        pen.round_rect(x, y, w, h, h / 2.0, pen.solid(white(if hot { 0.14 } else { 0.07 })));
    }
    pen.text(&t, x + 16.0 * k, y + (h - t.height) / 2.0, pen.solid(white(0.97)));
    Ok(w)
}

fn button_w(text: &str, k: f32) -> Result<f32, String> {
    Ok(paint::text(text, 13.0 * k, 600, 300.0 * k, false)?.width + 32.0 * k)
}

type Hits = Vec<(Hot, (f32, f32, f32, f32))>;

/// The two vision models as cards in the scene, and the download under them.
fn choices(pen: &Pen, s: &Setup, hover: Option<Hot>, x0: f32, y0: f32, w: f32, k: f32, hits: &mut Hits) -> Result<(), String> {
    let p = Palette::new(true);
    let (pad, gap) = (24.0 * k, 12.0 * k);
    let (cw, ch) = ((w - 2.0 * pad - gap) / 2.0, 104.0 * k);
    let y = y0 + 142.0 * k;
    let cards = [
        (false, "Best", "Most accurate clicks", "About 10 GB of video memory"),
        (true, "Light", "For smaller graphics cards", "About 7 GB of video memory"),
    ];
    for (i, (light, name, what, memory)) in cards.iter().enumerate() {
        let x = x0 + pad + i as f32 * (cw + gap);
        let on = s.light == *light;
        let hot = hover == Some(Hot::Pick(*light));
        pen.shadow(x, y, cw, ch, 14.0 * k, k);
        pen.round_rect(x, y, cw, ch, 14.0 * k, pen.solid(Rgba::hex(0x17181E, if on { 0.94 } else if hot { 0.74 } else { 0.62 })));
        let line = if on { p.canopy } else { white(0.18) };
        pen.round_rect_line(x, y, cw, ch, 14.0 * k, line, if on { 2.0 } else { 1.0 } * k);
        let (tx, tw) = (x + 16.0 * k, cw - 32.0 * k);
        let nt = paint::text(name, 16.0 * k, 650, tw, false)?;
        pen.text(&nt, tx, y + 13.0 * k, pen.solid(white(0.97)));
        let (rx, ry) = (x + cw - 24.0 * k, y + 24.0 * k);
        pen.ring(rx, ry, 7.5 * k, if on { p.canopy } else { white(0.40) }, 1.6 * k);
        if on {
            pen.circle(rx, ry, 4.0 * k, pen.solid(p.canopy));
        }
        let mut ty = y + 13.0 * k + nt.height + 5.0 * k;
        for text in [what, memory] {
            let t = paint::text(text, 12.5 * k, 400, tw, false)?;
            pen.text(&t, tx, ty, pen.solid(white(0.72)));
            ty += t.height + 1.0 * k;
        }
        if s.light_fits == *light {
            let fits = if s.vram > 0 { format!("Recommended for your {} GB card", s.vram) } else { "Recommended".into() };
            let t = paint::text(&fits, 11.5 * k, 600, tw, false)?;
            pen.text(&t, tx, y + ch - t.height - 10.0 * k, pen.solid(p.canopy_hi));
        }
        hits.push((Hot::Pick(*light), (x, y, cw, ch)));
    }
    if let Some(pct) = s.pct {
        let (bx, bw, by) = (x0 + pad, w - 2.0 * pad, y + ch + 44.0 * k);
        let t = paint::text(&format!("Downloading · {pct}%"), 12.5 * k, 600, bw, false)?;
        pen.text(&t, bx, by - t.height - 7.0 * k, pen.solid(white(0.95)));
        pen.round_rect(bx, by, bw, 6.0 * k, 3.0 * k, pen.solid(Rgba::hex(0x17181E, 0.45)));
        let done = (bw * pct as f32 / 100.0).max(6.0 * k);
        pen.round_rect(bx, by, done, 6.0 * k, 3.0 * k, pen.solid(white(0.95)));
    }
    Ok(())
}

fn draw(step: usize, s: &Setup, t: f32, hover: Option<Hot>, k: f32, pen: &Pen) -> Result<Hits, String> {
    let setup = s;
    let mg = MARGIN * k;
    let (pw, ph) = (W * k, H * k);
    let rad = 18.0 * k;
    pen.shadow(mg, mg, pw, ph, rad, k);
    pen.round_rect(mg, mg, pw, ph, rad, pen.solid(Rgba::hex(0x17181E, 1.0)));
    pen.round_rect_line(mg, mg, pw, ph, rad, white(0.10), k);
    let mut hits = Vec::new();
    let pad = 14.0 * k;
    scene(pen, step, t, mg + pad, mg + pad, pw - 2.0 * pad, SCENE_H * k, k)?;
    if step == MODEL {
        choices(pen, setup, hover, mg + pad, mg + pad, pw - 2.0 * pad, k, &mut hits)?;
    }
    let key_saved = step == KEY && setup.key;
    let no_key = step == MENU && (!setup.key || setup.pct.is_some());

    // Close.
    let (cxx, cyy) = (mg + pw - 28.0 * k, mg + 28.0 * k);
    let hot = hover == Some(Hot::Close);
    pen.circle(cxx, cyy, 12.0 * k, pen.solid(Rgba::hex(0x000000, if hot { 0.55 } else { 0.30 })));
    let d = 4.0 * k;
    pen.line(paint::v(cxx - d, cyy - d), paint::v(cxx + d, cyy + d), white(0.9), 1.6 * k);
    pen.line(paint::v(cxx + d, cyy - d), paint::v(cxx - d, cyy + d), white(0.9), 1.6 * k);
    hits.push((Hot::Close, (cxx - 14.0 * k, cyy - 14.0 * k, 28.0 * k, 28.0 * k)));

    let s = &STEPS[step];
    let tx = mg + 28.0 * k;
    let tw = pw - 56.0 * k;
    let mut y = mg + pad + SCENE_H * k + 20.0 * k;
    let title = paint::text(if key_saved { "Your key is saved" } else { s.title }, 20.0 * k, 650, tw, false)?;
    pen.text(&title, tx, y, pen.solid(white(0.97)));
    y += title.height + 6.0 * k;
    let body = if key_saved {
        "That's all Echo needs. You can change it any time in the menu."
    } else if no_key {
        "Live, the model, API keys, updates and more."
    } else {
        s.body
    };
    let body = paint::text(body, 13.5 * k, 400, tw, true)?;
    pen.text(&body, tx, y, pen.solid(white(0.68)));

    if step == MENU {
        // Requests to try: glass pills along the bottom of the scene.
        let sx0 = mg + pad;
        let sw = pw - 2.0 * pad;
        let gap = 10.0 * k;
        // They need the planner: without a key, the way to add one takes their place.
        // While the vision model is on its way there is nothing to click.
        let ready = setup.pct.is_none();
        let words: Vec<String> = if setup.key && !ready {
            vec!["You can try Echo when the download is done".into()]
        } else if setup.key {
            EXAMPLE_LABELS.iter().map(|l| format!("Try: {l}")).collect()
        } else {
            vec!["Add your API key to try Echo".into()]
        };
        let labels: Vec<_> =
            words.iter().map(|l| paint::text(l, 13.0 * k, 600, sw, false)).collect::<Result<_, _>>()?;
        let total: f32 = labels.iter().map(|t| t.width + 30.0 * k).sum::<f32>() + gap * (labels.len() as f32 - 1.0);
        let mut cx = sx0 + (sw - total) / 2.0;
        let eh = 36.0 * k;
        let cy = mg + pad + SCENE_H * k - eh - 18.0 * k;
        for (i, et) in labels.iter().enumerate() {
            let ew = et.width + 30.0 * k;
            let what = if setup.key { Hot::Example(i) } else { Hot::AddKey };
            let hot = hover == Some(what);
            pen.shadow(cx, cy, ew, eh, eh / 2.0, k);
            pen.round_rect(cx, cy, ew, eh, eh / 2.0, pen.solid(Rgba::hex(0xFFFFFF, if hot { 0.30 } else { 0.18 })));
            pen.round_rect_line(cx, cy, ew, eh, eh / 2.0, white(0.35), k);
            pen.text(et, cx + 15.0 * k, cy + (eh - et.height) / 2.0, pen.solid(white(1.0)));
            if ready || !setup.key {
                hits.push((what, (cx, cy, ew, eh)));
            }
            cx += ew + gap;
        }
    }

    // Footer: dots, Back, Next / Start.
    let fy = mg + ph - 52.0 * k;
    let pages = pages(setup, step);
    for (n, &i) in pages.iter().enumerate() {
        let dx = tx + n as f32 * 16.0 * k + 4.0 * k;
        let on = i == step;
        pen.circle(dx, fy + 17.0 * k, if on { 4.0 } else { 3.0 } * k, pen.solid(white(if on { 0.95 } else { 0.30 })));
        hits.push((Hot::Dot(i), (dx - 7.0 * k, fy + 9.0 * k, 14.0 * k, 16.0 * k)));
    }
    if let Some(pct) = setup.pct.filter(|_| step != MODEL) {
        let t = paint::text(&format!("Getting ready · {pct}%"), 12.0 * k, 400, 160.0 * k, false)?;
        pen.text(&t, tx + (pages.len() as f32 * 16.0 + 8.0) * k, fy + 17.0 * k - t.height / 2.0, pen.solid(white(0.55)));
    }
    let ask_key = step == KEY && !setup.key;
    let next_text = if step == MENU { "Start using Echo" } else if ask_key { "Add later" } else { "Next" };
    let mut nx = mg + pw - 28.0 * k;
    if ask_key {
        let aw = button_w("Add key", k)?;
        nx -= aw;
        button(pen, nx, fy, "Add key", true, hover == Some(Hot::AddKey), k)?;
        hits.push((Hot::AddKey, (nx, fy, aw, 34.0 * k)));
        nx -= 8.0 * k;
    }
    let nw = button_w(next_text, k)?;
    nx -= nw;
    button(pen, nx, fy, next_text, !ask_key, hover == Some(Hot::Next), k)?;
    hits.push((Hot::Next, (nx, fy, nw, 34.0 * k)));
    if step > 0 {
        let bw = button_w("Back", k)?;
        let bx = nx - 8.0 * k - bw;
        button(pen, bx, fy, "Back", false, hover == Some(Hot::Back), k)?;
        hits.push((Hot::Back, (bx, fy, bw, 34.0 * k)));
    }
    Ok(hits)
}

fn paint_now() {
    TOUR.with(|c| {
        let mut g = c.borrow_mut();
        let Some(m) = g.as_mut() else { return };
        let (wi, hi) = (((W + 2.0 * MARGIN) * m.k).ceil() as i32, ((H + 2.0 * MARGIN) * m.k).ceil() as i32);
        let mut s = match m.surface.take() {
            Some(s) if (s.w, s.h) == (wi, hi) => s,
            _ => match Surface::new_software(wi, hi) {
                Ok(s) => s,
                Err(_) => return,
            },
        };
        let t = m.since.elapsed().as_secs_f32() % LOOP[m.step];
        let (step, hover, k) = (m.step, m.hover, m.k);
        let mut hits = Vec::new();
        if s.draw(|pen| {
            hits = SETUP.with(|st| draw(step, &st.borrow(), t, hover, k, pen))?;
            Ok(())
        })
        .is_ok()
        {
            m.hits = hits;
            let _ = s.present(m.hwnd, m.pos.0, m.pos.1, 1.0);
        }
        m.surface = Some(s);
    });
}

/// Draws each step to `dir/tour-N.png` at a telling moment (pictures for the
/// README and for checking the drawing without showing a window).
pub fn preview(dir: &std::path::Path) -> Result<(), String> {
    // SAFETY: COM for this thread (PNG encoding goes through WIC).
    let _ = unsafe {
        windows::Win32::System::Com::CoInitializeEx(None, windows::Win32::System::Com::COINIT_APARTMENTTHREADED)
    };
    let k = 1.5;
    let at = [2.6, 2.6, 3.9, 2.6];
    let sample = Setup { known: true, choose: true, vram: 16, pct: Some(40), ..Default::default() };
    for (i, t) in at.iter().enumerate().chain([(0, &7.6), (MENU, &2.7)]) {
        let sample = Setup { key: i == MENU && *t < 2.65, pct: sample.pct.filter(|_| i != MENU), ..sample.clone() };
        let mut s = Surface::new_software(((W + 2.0 * MARGIN) * k) as i32, ((H + 2.0 * MARGIN) * k) as i32)?;
        s.draw(|pen| draw(i, &sample, *t, None, k, pen).map(|_| ()))?;
        paint::save_png(&s, &dir.join(format!("tour-{}-{t}.png", i + 1)))?;
    }
    Ok(())
}

fn go(to: usize) {
    TOUR.with(|c| {
        if let Some(m) = c.borrow_mut().as_mut() {
            m.step = to.min(STEPS.len() - 1);
            m.since = Instant::now();
        }
    });
    paint_now();
}

fn choose(hot: Hot) {
    let (step, owner) = TOUR.with(|c| c.borrow().as_ref().map(|m| (m.step, m.owner))).unwrap_or((0, HWND::default()));
    // SAFETY: a message to the bar, our own window.
    let tell = |what: usize| unsafe {
        let _ = PostMessageW(Some(owner), WM_TOUR, WPARAM(what), LPARAM(0));
    };
    let steps = SETUP.with(|s| pages(&s.borrow(), step));
    match hot {
        Hot::Close => close(),
        Hot::Back => go(steps.iter().rev().copied().find(|&i| i < step).unwrap_or(step)),
        Hot::Dot(i) => go(i),
        Hot::Next => match steps.iter().copied().find(|&i| i > step) {
            Some(i) => go(i),
            None => close(),
        },
        Hot::Pick(light) => {
            setup(|s| s.light = light);
            paint_now();
            tell(if light { PICK_LIGHT } else { PICK_BEST });
        }
        Hot::AddKey => tell(ADD_KEY),
        Hot::Example(i) => {
            close();
            tell(i);
        }
    }
}

fn hot_at(x: f32, y: f32) -> Option<Hot> {
    TOUR.with(|c| {
        c.borrow().as_ref().and_then(|m| {
            m.hits
                .iter()
                .find(|(_, (rx, ry, rw, rh))| x >= *rx && x < rx + rw && y >= *ry && y < ry + rh)
                .map(|(h, _)| *h)
        })
    })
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
            let h = hot_at(x, y);
            TOUR.with(|c| {
                if let Some(m) = c.borrow_mut().as_mut() {
                    m.hover = h;
                }
            });
            LRESULT(0)
        }
        WM_LBUTTONUP => {
            let (x, y) = xy();
            if let Some(h) = hot_at(x, y) {
                choose(h);
            }
            LRESULT(0)
        }
        WM_KEYDOWN => {
            let vk = wparam.0 as u16;
            if vk == VK_ESCAPE.0 {
                close();
            } else if vk == VK_RIGHT.0 || vk == VK_RETURN.0 {
                choose(Hot::Next);
            } else if vk == VK_LEFT.0 {
                choose(Hot::Back);
            }
            LRESULT(0)
        }
        WM_TIMER => {
            paint_now();
            LRESULT(0)
        }
        WM_DESTROY => {
            // SAFETY: our own timer.
            unsafe {
                let _ = KillTimer(Some(hwnd), T_FRAME);
            }
            LRESULT(0)
        }
        // SAFETY: default handling for everything else.
        _ => unsafe { DefWindowProcW(hwnd, msg, wparam, lparam) },
    }
}
