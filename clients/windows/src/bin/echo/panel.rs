//! Echo's panel: activity and cost, and the tabs that join it. The bridge says
//! what is in it (bridge/panel.py: rows, chips and buttons, each with the message
//! it sends), so the same data also fills the phone page. Drawn like the menu:
//! dark glass, the cloud, and the bar's colours. Kept out of screenshots.
//!
//! A click goes to the bar as `WM_PANEL`; the bar takes the message with `take`.

use std::cell::RefCell;
use std::collections::VecDeque;
use std::sync::Mutex;

use freefall_windows::win::paint::{self, Palette, Pen, Rgba, Surface};
use serde_json::{Value, json};
use windows::Win32::Foundation::{HINSTANCE, HWND, LPARAM, LRESULT, POINT, WPARAM};
use windows::Win32::Graphics::Direct2D::ID2D1Brush;
use windows::Win32::Graphics::Gdi::{GetMonitorInfoW, MONITOR_DEFAULTTONEAREST, MONITORINFO, MonitorFromPoint};
use windows::Win32::UI::HiDpi::{GetDpiForMonitor, MDT_EFFECTIVE_DPI};
use windows::Win32::UI::Input::KeyboardAndMouse::{
    ReleaseCapture, SetCapture, VK_DOWN, VK_END, VK_ESCAPE, VK_HOME, VK_LEFT, VK_NEXT, VK_PRIOR, VK_RIGHT, VK_UP,
};
use windows::Win32::UI::WindowsAndMessaging::{
    CreateWindowExW, DefWindowProcW, DestroyWindow, GWL_EXSTYLE, GetCursorPos, GetMessageExtraInfo, GetWindowLongPtrW,
    IDC_ARROW, KillTimer, LoadCursorW, PostMessageW, RegisterClassW, SW_SHOW, SetForegroundWindow, SetTimer,
    SetWindowDisplayAffinity, SetWindowLongPtrW, ShowWindow, WDA_EXCLUDEFROMCAPTURE, WM_APP, WM_KEYDOWN, WM_LBUTTONDOWN,
    WM_LBUTTONUP, WM_MOUSEMOVE, WM_MOUSEWHEEL, WM_TIMER, WNDCLASSW, WS_EX_LAYERED, WS_EX_TOOLWINDOW, WS_EX_TOPMOST,
    WS_EX_TRANSPARENT, WS_POPUP,
};
use windows::core::{PCWSTR, w};

use crate::bar::{Mood, orb};

pub const CLASS: PCWSTR = freefall_windows::win::input::ECHO_PANEL_CLASS;
/// To the bar: a message for the bridge is waiting in `take`.
pub const WM_PANEL: u32 = WM_APP + 0x59;
const STEP_ASIDE: u32 = freefall_windows::win::input::ECHO_BAR_STEP_ASIDE;
const T_ASIDE: usize = 1;
const EVENT_TAG: i64 = freefall_client_core::safety::EVENT_TAG;

static OUT: Mutex<VecDeque<Value>> = Mutex::new(VecDeque::new());

pub fn take() -> Option<Value> {
    OUT.lock().ok()?.pop_front()
}

#[derive(Clone, Copy, PartialEq, Debug)]
enum Hot {
    Close,
    Tab(usize),
    Chip(usize),
    /// A button of a row: (row, button).
    Row(usize, usize),
    Button(usize),
}

type Hits = Vec<(Hot, (f32, f32, f32, f32))>;

struct Panel {
    hwnd: HWND,
    owner: HWND,
    k: f32,
    h: f32,
    pos: (i32, i32),
    data: Value,
    scroll: f32,
    /// How far the list can scroll, from the last drawing.
    most: f32,
    hover: Option<Hot>,
    /// A button that asks once more before it acts.
    sure: Option<Hot>,
    /// Where the header was grabbed.
    drag: Option<(i32, i32)>,
    hits: Hits,
    surface: Option<Surface>,
}

thread_local! {
    static PANEL: RefCell<Option<Panel>> = const { RefCell::new(None) };
}

const W: f32 = 460.0;
const H: f32 = 600.0;
const MARGIN: f32 = 24.0;
const HEAD: f32 = 58.0;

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
            return Err("could not register the panel's window class".into());
        }
    }
    Ok(())
}

/// Opens the panel on the screen the pointer is on; `show` fills it when the bridge answers.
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
        let mut info = MONITORINFO { cbSize: size_of::<MONITORINFO>() as u32, ..Default::default() };
        let _ = GetMonitorInfoW(mon, &mut info);
        let wa = info.rcWork;
        let h = H.min((wa.bottom - wa.top) as f32 / k - 24.0);
        let (ww, wh) = (((W + 2.0 * MARGIN) * k) as i32, ((h + 2.0 * MARGIN) * k) as i32);
        let x = wa.left + ((wa.right - wa.left) - ww) / 2;
        let y = wa.top + ((wa.bottom - wa.top) - wh) / 2;
        let Ok(hwnd) = CreateWindowExW(
            WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_TOOLWINDOW,
            CLASS,
            w!("Echo activity"),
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
        PANEL.with(|c| {
            *c.borrow_mut() = Some(Panel {
                hwnd,
                owner,
                k,
                h,
                pos: (x, y),
                data: Value::Null,
                scroll: 0.0,
                most: 0.0,
                hover: None,
                sure: None,
                drag: None,
                hits: Vec::new(),
                surface: None,
            })
        });
        paint_now();
        let _ = ShowWindow(hwnd, SW_SHOW);
        let _ = SetForegroundWindow(hwnd);
    }
}

pub fn close() {
    if let Some(p) = PANEL.with(|c| c.borrow_mut().take()) {
        // SAFETY: our own window.
        unsafe {
            let _ = DestroyWindow(p.hwnd);
        }
    }
}

/// What the bridge sent for the open tab.
pub fn show(data: &Value) {
    PANEL.with(|c| {
        if let Some(p) = c.borrow_mut().as_mut() {
            if p.data["tab"] != data["tab"] {
                p.scroll = 0.0;
            }
            p.data = data.clone();
            p.sure = None;
        }
    });
    paint_now();
}

/// Something in this tab changed: true when it is the one on screen.
pub fn shows(tab: &str) -> bool {
    PANEL.with(|c| c.borrow().as_ref().is_some_and(|p| p.data["tab"] == tab))
}

// --- drawing --------------------------------------------------------------------

fn accent(pen: &Pen, p: &Palette, x0: f32, x1: f32) -> Option<ID2D1Brush> {
    pen.linear(paint::v(x0, 0.0), paint::v(x1, 0.0), &[(0.0, p.canopy_hi), (0.52, p.canopy), (1.0, p.canopy_deep)])
}

fn list(v: &Value) -> &[Value] {
    v.as_array().map(Vec::as_slice).unwrap_or_default()
}

fn str_of<'a>(v: &'a Value, key: &str) -> &'a str {
    v[key].as_str().unwrap_or_default()
}

/// A pill with a label; returns its width.
#[allow(clippy::too_many_arguments)]
fn pill(pen: &Pen, x: f32, y: f32, h: f32, text: &str, on: bool, danger: bool, hot: bool, k: f32) -> Result<f32, String> {
    let p = Palette::new(true);
    let t = paint::text(text, 12.5 * k, 600, 320.0 * k, false)?;
    let w = t.width + 24.0 * k;
    let ink = if on {
        pen.round_rect(x, y, w, h, h / 2.0, accent(pen, &p, x, x + w));
        Rgba::hex(0x24101C, 1.0)
    } else {
        let bg = if danger { p.cutaway.alpha(if hot { 0.34 } else { 0.20 }) } else { white(if hot { 0.16 } else { 0.08 }) };
        pen.round_rect(x, y, w, h, h / 2.0, pen.solid(bg));
        if danger { Rgba::hex(0xFF9DB0, 1.0) } else { white(0.92) }
    };
    pen.text(&t, x + 12.0 * k, y + (h - t.height) / 2.0, pen.solid(ink));
    Ok(w)
}

fn pill_w(text: &str, k: f32) -> Result<f32, String> {
    Ok(paint::text(text, 12.5 * k, 600, 320.0 * k, false)?.width + 24.0 * k)
}

/// The panel's picture. Returns what can be clicked, and how far the list can scroll.
fn draw(data: &Value, h: f32, scroll: f32, hover: Option<Hot>, sure: Option<Hot>, k: f32, pen: &Pen) -> Result<(Hits, f32), String> {
    let p = Palette::new(true);
    let mg = MARGIN * k;
    let (pw, ph, rad) = (W * k, h * k, 18.0 * k);
    pen.shadow(mg, mg, pw, ph, rad, k);
    pen.round_rect(mg, mg, pw, ph, rad, pen.solid(Rgba::hex(0x17181E, 1.0)));
    pen.round_rect_line(mg, mg, pw, ph, rad, white(0.10), k);
    let mut hits: Hits = Vec::new();
    let (x0, x1) = (mg + 22.0 * k, mg + pw - 22.0 * k);
    let tw = x1 - x0;

    // The header: the cloud, the tabs (or the only tab's name), close.
    orb(pen, x0 + 13.0 * k, mg + 30.0 * k, 12.0 * k, Mood::Idle, 0.0, 0.0, false, 0.0, 0.0);
    let tabs = list(&data["tabs"]);
    let (mut x, mut down) = (x0 + 36.0 * k, 0.0);
    if tabs.len() < 2 {
        let t = paint::text(tabs.first().map_or("Activity", |t| str_of(t, "label")), 17.0 * k, 650, tw, false)?;
        pen.text(&t, x, mg + 30.0 * k - t.height / 2.0, pen.solid(white(0.97)));
    }
    for (i, tab) in tabs.iter().enumerate().filter(|_| tabs.len() > 1) {
        let on = tab["id"] == data["tab"];
        let hot = hover == Some(Hot::Tab(i));
        let t = paint::text(str_of(tab, "label"), 14.0 * k, if on { 650 } else { 500 }, tw, false)?;
        // As wide as when it is the open one: the rows stay the same whichever is open.
        let w = paint::text(str_of(tab, "label"), 14.0 * k, 650, tw, false)?.width.max(t.width) + 20.0 * k;
        if x + w > if down == 0.0 { x1 - 26.0 * k } else { x1 } {
            (x, down) = (x0 + 36.0 * k, down + 36.0 * k); // the next row; the first one ends before the cross
        }
        if on || hot {
            pen.round_rect(x, mg + 15.0 * k + down, w, 30.0 * k, 15.0 * k, pen.solid(white(if on { 0.13 } else { 0.06 })));
        }
        pen.text(&t, x + (w - t.width) / 2.0, mg + 30.0 * k + down - t.height / 2.0, pen.solid(white(if on { 0.97 } else { 0.62 })));
        hits.push((Hot::Tab(i), (x, mg + 13.0 * k + down, w, 34.0 * k)));
        x += w + 4.0 * k;
    }
    let (cx, cy, d) = (x1 - 6.0 * k, mg + 30.0 * k, 4.5 * k);
    if hover == Some(Hot::Close) {
        pen.circle(cx, cy, 14.0 * k, pen.solid(white(0.12)));
    }
    pen.line(paint::v(cx - d, cy - d), paint::v(cx + d, cy + d), white(0.75), 1.6 * k);
    pen.line(paint::v(cx + d, cy - d), paint::v(cx - d, cy + d), white(0.75), 1.6 * k);
    hits.push((Hot::Close, (cx - 16.0 * k, cy - 16.0 * k, 32.0 * k, 32.0 * k)));

    let mut y = mg + HEAD * k + down;
    if data.is_null() {
        let t = paint::text("One moment…", 13.5 * k, 500, tw, false)?;
        pen.text(&t, x0, y, pen.solid(white(0.55)));
        return Ok((hits, 0.0));
    }
    // What matters most, in one line, and a word about it.
    let alert = data["alert"] == true;
    if !str_of(data, "head").is_empty() {
        let t = paint::text(str_of(data, "head"), 16.0 * k, 600, tw, true)?;
        pen.text(&t, x0, y, pen.solid(if alert { p.hold } else { white(0.95) }));
        y += t.height + 4.0 * k;
    }
    if !str_of(data, "note").is_empty() {
        let t = paint::text(str_of(data, "note"), 12.0 * k, 400, tw, true)?;
        pen.text(&t, x0, y, pen.solid(white(0.55)));
        y += t.height + 12.0 * k;
    }
    let options = list(&data["chips"]["options"]);
    if !options.is_empty() {
        let t = paint::text(str_of(&data["chips"], "label"), 12.5 * k, 500, tw, false)?;
        pen.text(&t, x0, y + (28.0 * k - t.height) / 2.0, pen.solid(white(0.70)));
        let left = if t.width > 0.0 { x0 + t.width + 12.0 * k } else { x0 };
        let mut x = left;
        for (i, c) in options.iter().enumerate() {
            let w = pill_w(str_of(c, "label"), k)?;
            if x + w > x1 {
                (x, y) = (left, y + 34.0 * k);
            }
            pill(pen, x, y, 28.0 * k, str_of(c, "label"), c["on"] == true, false, hover == Some(Hot::Chip(i)), k)?;
            hits.push((Hot::Chip(i), (x, y, w, 28.0 * k)));
            x += w + 6.0 * k;
        }
        y += 40.0 * k;
    }
    let buttons = list(&data["buttons"]);
    let foot = if buttons.is_empty() { 14.0 } else { 58.0 } * k;
    let (top, bottom) = (y + 4.0 * k, mg + ph - foot);
    pen.line(paint::v(x0, y), paint::v(x1, y), white(0.08), k);

    // The rows, inside their own window.
    let rows = list(&data["rows"]);
    if rows.is_empty() {
        let t = paint::text(str_of(data, "empty"), 13.5 * k, 400, tw - 60.0 * k, true)?;
        pen.text(&t, x0 + 4.0 * k, top + 26.0 * k, pen.solid(white(0.55)));
    }
    pen.clip(mg, top, pw, bottom - top);
    let mut y = top + 10.0 * k - scroll * k;
    for (r, row) in rows.iter().enumerate() {
        let own = list(&row["buttons"]);
        let bw: f32 = own.iter().try_fold(0.0, |sum, b| Ok::<f32, String>(sum + pill_w(str_of(b, "label"), k)? + 6.0 * k))?;
        let left = x0 + 18.0 * k;
        let text = paint::text(str_of(row, "text"), 13.5 * k, 550, x1 - left - bw, true)?;
        let sub = paint::text(str_of(row, "sub"), 12.5 * k, 400, x1 - left, true)?;
        let about = paint::text(str_of(row, "about"), 11.5 * k, 400, x1 - left, false)?;
        let has = |key: &str| !str_of(row, key).is_empty();
        // The first line leaves room for the buttons beside it.
        let first = if own.is_empty() { text.height } else { text.height.max(25.0 * k) };
        let rh = first
            + if has("sub") { sub.height + 2.0 * k } else { 0.0 }
            + if has("about") { about.height + 3.0 * k } else { 0.0 };
        if y + rh > top && y < bottom {
            let dot = match str_of(row, "tone") {
                "ok" => p.landed,
                "bad" => p.cutaway,
                "wait" => p.hold,
                _ => white(0.30),
            };
            pen.circle(x0 + 5.0 * k, y + 9.0 * k, 3.5 * k, pen.solid(dot));
            pen.text(&text, left, y, pen.solid(white(0.94)));
            let mut ty = y + first;
            if has("sub") {
                pen.text(&sub, left, ty + 2.0 * k, pen.solid(white(0.68)));
                ty += sub.height + 2.0 * k;
            }
            if has("about") {
                pen.text(&about, left, ty + 3.0 * k, pen.solid(white(0.45)));
            }
            let mut x = x1 - bw + 6.0 * k;
            for (i, b) in own.iter().enumerate() {
                let hot = Hot::Row(r, i);
                let label = if sure == Some(hot) { str_of(b, "sure") } else { str_of(b, "label") };
                let w = pill_w(str_of(b, "label"), k)?;
                pill(pen, x, y - 3.0 * k, 26.0 * k, label, b["on"] == true, sure == Some(hot), hover == Some(hot), k)?;
                let (t, b) = ((y - 3.0 * k).max(top), (y + 23.0 * k).min(bottom));
                if b > t {
                    hits.push((hot, (x, t, w, b - t)));
                }
                x += w + 6.0 * k;
            }
        }
        y += rh + 16.0 * k;
    }
    pen.unclip();
    let long = (y + scroll * k - (top + 10.0 * k)) / k;
    let view = (bottom - top) / k - 10.0;
    let most = (long - view).max(0.0);
    if most > 0.0 {
        // A thin bar for where the list is.
        let track = bottom - top - 12.0 * k;
        let size = (track * view / long).max(24.0 * k);
        let at = top + 6.0 * k + (track - size) * (scroll / most).clamp(0.0, 1.0);
        pen.round_rect(mg + pw - 9.0 * k, at, 3.5 * k, size, 2.0 * k, pen.solid(white(0.22)));
    }

    // The buttons for the whole tab.
    let mut x = x1;
    for (i, b) in buttons.iter().enumerate().rev() {
        let hot = Hot::Button(i);
        let label = if sure == Some(hot) { str_of(b, "sure") } else { str_of(b, "label") };
        let w = pill_w(label, k)?;
        x -= w;
        let y = mg + ph - 45.0 * k;
        pill(pen, x, y, 32.0 * k, label, b["on"] == true, sure == Some(hot), hover == Some(hot), k)?;
        hits.push((hot, (x, y, w, 32.0 * k)));
        x -= 8.0 * k;
    }
    Ok((hits, most))
}

fn paint_now() {
    PANEL.with(|c| {
        let mut g = c.borrow_mut();
        let Some(m) = g.as_mut() else { return };
        let (wi, hi) = (((W + 2.0 * MARGIN) * m.k).ceil() as i32, ((m.h + 2.0 * MARGIN) * m.k).ceil() as i32);
        let mut s = match m.surface.take() {
            Some(s) if (s.w, s.h) == (wi, hi) => s,
            _ => match Surface::new_software(wi, hi) {
                Ok(s) => s,
                Err(_) => return,
            },
        };
        // A shorter list than before (cleared): draw again from where it ends.
        for _ in 0..2 {
            let mut out = (Vec::new(), 0.0);
            let drawn = s.draw(|pen| {
                out = draw(&m.data, m.h, m.scroll, m.hover, m.sure, m.k, pen)?;
                Ok(())
            });
            if drawn.is_err() {
                break;
            }
            (m.hits, m.most) = out;
            if m.scroll <= m.most {
                let _ = s.present(m.hwnd, m.pos.0, m.pos.1, 1.0);
                break;
            }
            m.scroll = m.most;
        }
        m.surface = Some(s);
    });
}

/// Draws `data` (a "panel" message) to a PNG: for checking the look without showing a window.
pub fn preview(data: &Value, scroll: f32, k: f32, to: &std::path::Path) -> Result<(), String> {
    // SAFETY: COM for this thread (PNG encoding goes through WIC).
    let _ = unsafe {
        windows::Win32::System::Com::CoInitializeEx(None, windows::Win32::System::Com::COINIT_APARTMENTTHREADED)
    };
    let mut s = Surface::new_software(((W + 2.0 * MARGIN) * k) as i32, ((H + 2.0 * MARGIN) * k) as i32)?;
    s.draw(|pen| draw(data, H, scroll, None, None, k, pen).map(|_| ()))?;
    paint::save_png(&s, to)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn drawn(data: &Value, scroll: f32, sure: Option<Hot>) -> (Hits, f32) {
        let mut s = Surface::new_software((W + 2.0 * MARGIN) as i32, (H + 2.0 * MARGIN) as i32).unwrap();
        let mut out = (Vec::new(), 0.0);
        s.draw(|pen| {
            out = draw(data, H, scroll, None, sure, 1.0, pen)?;
            Ok(())
        })
        .unwrap();
        out
    }

    fn sample(rows: usize) -> Value {
        let row = json!({"text": "Open my mail", "sub": "Done.", "about": "08:00 · 4 s", "tone": "ok",
                         "buttons": [{"label": "Run now", "send": {}}, {"label": "Remove", "sure": "Remove it?", "send": {}}]});
        json!({"tab": "a", "tabs": [{"id": "a", "label": "Activity"}, {"id": "b", "label": "Saved jobs"}],
               "head": "Today: about $0.01", "note": "Estimates.", "rows": vec![row; rows],
               "chips": {"label": "Daily limit", "options": [{"label": "Off", "on": true, "send": {}}, {"label": "$1", "send": {}}]},
               "buttons": [{"label": "Clear the list", "sure": "Clear it all?", "send": {}}]})
    }

    #[test]
    fn everything_that_can_be_clicked_is_inside_the_panel_and_apart() {
        let (hits, _) = drawn(&sample(2), 0.0, Some(Hot::Button(0)));
        for want in [Hot::Close, Hot::Tab(1), Hot::Chip(1), Hot::Row(1, 0), Hot::Row(1, 1), Hot::Button(0)] {
            assert!(hits.iter().any(|h| h.0 == want), "{want:?}");
        }
        for (i, (a, r)) in hits.iter().enumerate() {
            assert!(r.0 >= MARGIN && r.1 >= MARGIN && r.0 + r.2 <= MARGIN + W && r.1 + r.3 <= MARGIN + H, "{a:?}");
            for (b, o) in &hits[i + 1..] {
                assert!(r.0 + r.2 <= o.0 || o.0 + o.2 <= r.0 || r.1 + r.3 <= o.1 || o.1 + o.3 <= r.1, "{a:?} {b:?}");
            }
        }
    }

    /// 2026-12-23: with seven tabs in one row "Memory" and "Agents" were outside the panel, and "Modes" lay on the cross.
    #[test]
    fn every_tab_of_the_bridge_can_be_clicked() {
        let mut data = sample(40);
        let names = ["Activity", "Saved jobs", "Projects", "Skills", "Tools", "Modes", "Memory", "Agents"];
        data["tabs"] = names.iter().map(|n| json!({"id": n, "label": n})).collect();
        for on in names {
            data["tab"] = json!(on);
            let (hits, _) = drawn(&data, 0.0, None);
            assert_eq!(hits.iter().filter(|h| matches!(h.0, Hot::Tab(_))).count(), names.len());
            for (i, (a, r)) in hits.iter().enumerate() {
                assert!(r.0 >= MARGIN && r.0 + r.2 <= MARGIN + W, "{a:?} {r:?}");
                for (b, o) in &hits[i + 1..] {
                    assert!(r.0 + r.2 <= o.0 || o.0 + o.2 <= r.0 || r.1 + r.3 <= o.1 || o.1 + o.3 <= r.1, "{a:?} {b:?}");
                }
            }
        }
    }

    #[test]
    fn a_long_list_scrolls_and_what_is_scrolled_away_cannot_be_clicked() {
        assert_eq!(drawn(&sample(1), 0.0, None).1, 0.0);
        let (top, most) = drawn(&sample(40), 0.0, None);
        assert!(most > 500.0);
        assert!(top.iter().any(|h| h.0 == Hot::Row(0, 0)) && !top.iter().any(|h| h.0 == Hot::Row(39, 0)));
        let (end, _) = drawn(&sample(40), most, None);
        assert!(end.iter().any(|h| h.0 == Hot::Row(39, 0)) && !end.iter().any(|h| h.0 == Hot::Row(0, 0)));
    }

    #[test]
    fn nothing_from_the_bridge_yet_can_only_be_closed() {
        assert_eq!(drawn(&Value::Null, 0.0, None).0.iter().map(|h| h.0).collect::<Vec<_>>(), [Hot::Close]);
    }
}

// --- the window -----------------------------------------------------------------

fn tell(owner: HWND, msg: Value) {
    if let Ok(mut q) = OUT.lock() {
        q.push_back(msg);
    }
    // SAFETY: a message to the bar's window.
    unsafe {
        let _ = PostMessageW(Some(owner), WM_PANEL, WPARAM(0), LPARAM(0));
    }
}

fn choose(hot: Hot) {
    if hot == Hot::Close {
        return close();
    }
    let out = PANEL.with(|c| {
        let mut g = c.borrow_mut();
        let m = g.as_mut()?;
        let what = match hot {
            Hot::Tab(i) => json!({"send": {"type": "panel.get", "tab": m.data["tabs"][i]["id"]}}),
            Hot::Chip(i) => m.data["chips"]["options"][i].clone(),
            Hot::Row(r, i) => m.data["rows"][r]["buttons"][i].clone(),
            Hot::Button(i) => m.data["buttons"][i].clone(),
            Hot::Close => return None,
        };
        if what["sure"].is_string() && m.sure != Some(hot) {
            m.sure = Some(hot);
            return None;
        }
        m.sure = None;
        what["send"].is_object().then(|| (m.owner, what["send"].clone()))
    });
    paint_now();
    if let Some((owner, msg)) = out {
        tell(owner, msg);
    }
}

fn hot_at(x: f32, y: f32) -> Option<Hot> {
    PANEL.with(|c| {
        c.borrow().as_ref().and_then(|m| {
            m.hits
                .iter()
                .find(|(_, (rx, ry, rw, rh))| x >= *rx && x < rx + rw && y >= *ry && y < ry + rh)
                .map(|(h, _)| *h)
        })
    })
}

fn scroll_by(d: f32) {
    PANEL.with(|c| {
        if let Some(m) = c.borrow_mut().as_mut() {
            m.scroll = (m.scroll + d).clamp(0.0, m.most);
            m.hover = None;
        }
    });
    paint_now();
}

/// The next or the previous tab.
fn turn(by: isize) {
    let to = PANEL.with(|c| {
        let g = c.borrow();
        let tabs = list(&g.as_ref()?.data["tabs"]);
        let now = tabs.iter().position(|t| t["id"] == g.as_ref().map_or(Value::Null, |m| m.data["tab"].clone()))?;
        let to = now.checked_add_signed(by)?;
        (to < tabs.len()).then_some(to)
    });
    if let Some(i) = to {
        choose(Hot::Tab(i));
    }
}

unsafe extern "system" fn wndproc(hwnd: HWND, msg: u32, wparam: WPARAM, lparam: LPARAM) -> LRESULT {
    let (x, y) = ((lparam.0 & 0xffff) as i16 as f32, ((lparam.0 >> 16) & 0xffff) as i16 as f32);
    // Echo's own clicks and keys do nothing here: the limit and the list are the user's.
    // SAFETY: reads the extra info of this thread's last input message.
    let injected = unsafe { GetMessageExtraInfo() }.0 as i64 == EVENT_TAG;
    match msg {
        WM_MOUSEMOVE => {
            let h = hot_at(x, y);
            let changed = PANEL.with(|c| {
                let mut g = c.borrow_mut();
                let Some(m) = g.as_mut() else { return false };
                if let Some((gx, gy)) = m.drag {
                    m.pos = (m.pos.0 + x as i32 - gx, m.pos.1 + y as i32 - gy);
                    return true;
                }
                std::mem::replace(&mut m.hover, h) != h
            });
            if changed {
                paint_now();
            }
            LRESULT(0)
        }
        WM_LBUTTONDOWN if !injected => {
            PANEL.with(|c| {
                if let Some(m) = c.borrow_mut().as_mut() {
                    if y < (MARGIN + HEAD) * m.k && !m.hits.iter().any(|(_, r)| x >= r.0 && x < r.0 + r.2 && y >= r.1 && y < r.1 + r.3) {
                        m.drag = Some((x as i32, y as i32));
                        // SAFETY: our own window follows the pointer until the button is up.
                        unsafe { SetCapture(hwnd) };
                    }
                }
            });
            LRESULT(0)
        }
        WM_LBUTTONUP if !injected => {
            let dragged = PANEL.with(|c| c.borrow_mut().as_mut().and_then(|m| m.drag.take())).is_some();
            if dragged {
                // SAFETY: releases what WM_LBUTTONDOWN took.
                let _ = unsafe { ReleaseCapture() };
            } else if let Some(h) = hot_at(x, y) {
                choose(h);
            }
            LRESULT(0)
        }
        STEP_ASIDE => {
            // Echo's pointer will land here: let it through to the app below for a moment.
            // SAFETY: our own window's style and timer.
            unsafe {
                let ex = GetWindowLongPtrW(hwnd, GWL_EXSTYLE);
                SetWindowLongPtrW(hwnd, GWL_EXSTYLE, ex | WS_EX_TRANSPARENT.0 as isize);
                SetTimer(Some(hwnd), T_ASIDE, (wparam.0 as u32).clamp(200, 10_000), None);
            }
            LRESULT(1)
        }
        WM_TIMER => {
            // SAFETY: as above, put back.
            unsafe {
                let _ = KillTimer(Some(hwnd), T_ASIDE);
                let ex = GetWindowLongPtrW(hwnd, GWL_EXSTYLE);
                SetWindowLongPtrW(hwnd, GWL_EXSTYLE, ex & !(WS_EX_TRANSPARENT.0 as isize));
            }
            LRESULT(0)
        }
        WM_MOUSEWHEEL => {
            scroll_by(-(((wparam.0 >> 16) & 0xffff) as i16 as f32) / 120.0 * 66.0);
            LRESULT(0)
        }
        WM_KEYDOWN if !injected => {
            match windows::Win32::UI::Input::KeyboardAndMouse::VIRTUAL_KEY(wparam.0 as u16) {
                VK_ESCAPE => close(),
                VK_DOWN => scroll_by(44.0),
                VK_UP => scroll_by(-44.0),
                VK_NEXT => scroll_by(320.0),
                VK_PRIOR => scroll_by(-320.0),
                VK_HOME => scroll_by(-1e6),
                VK_END => scroll_by(1e6),
                VK_RIGHT => turn(1),
                VK_LEFT => turn(-1),
                _ => {}
            }
            LRESULT(0)
        }
        // SAFETY: default handling for everything else.
        _ => unsafe { DefWindowProcW(hwnd, msg, wparam, lparam) },
    }
}
