//! Input. Background mode: window messages posted to the bound target only
//! (the window under the point, or the target's focused window), checked
//! against the target's pid and start time; the pointer never moves.
//! Drive mode: SendInput records tagged with EVENT_TAG in dwExtraInfo,
//! refused while the user holds a modifier (keys the agent holds aside), kept
//! on the target's window in Private mode; what the agent holds is tracked
//! and released (`keys::drive`, `Input::release_all`).

use std::time::Duration;

use freefall_client_core::backend::Input;
use freefall_client_core::plan::{Held, PlannedEvent};
use freefall_client_core::privacy::TargetBinding;
use freefall_client_core::protocol::Mode;
use windows::Win32::Foundation::{HWND, LPARAM, POINT, WPARAM};
use windows::Win32::Graphics::Gdi::ScreenToClient;
use windows::Win32::UI::Input::KeyboardAndMouse::{
    GetAsyncKeyState, GetKeyboardLayout, HKL, INPUT, INPUT_0, INPUT_KEYBOARD, INPUT_MOUSE, KEYBD_EVENT_FLAGS,
    KEYBDINPUT, MAPVK_VK_TO_VSC, MOUSE_EVENT_FLAGS, MOUSEINPUT, MapVirtualKeyW, SendInput, VIRTUAL_KEY, VkKeyScanExW,
};
use windows::Win32::UI::WindowsAndMessaging::{
    CWP_SKIPINVISIBLE, CWP_SKIPTRANSPARENT, ChildWindowFromPointEx, GUITHREADINFO, GetCursorPos, GetForegroundWindow,
    GetGUIThreadInfo, GetSystemMetrics, GetWindowThreadProcessId, PostMessageW, SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN,
    SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN, WindowFromPoint,
};

use super::{monitor, probe};
use crate::background::{self, Msg};
use crate::keys::{self, EXTRA_INFO, Record};
use crate::winlist;

/// Echo: the Echo bar's window class and the message that asks it to let
/// input through for `wparam` milliseconds (it is hidden from capture, so
/// the model never sees it and may aim at what lies under it).
pub const ECHO_BAR_CLASS: windows::core::PCWSTR = windows::core::w!("EchoBarWindow");
/// Echo's panel (activity, saved jobs) lies over the apps in the same way.
pub const ECHO_PANEL_CLASS: windows::core::PCWSTR = windows::core::w!("EchoPanelWindow");
pub const ECHO_BAR_STEP_ASIDE: u32 = windows::Win32::UI::WindowsAndMessaging::WM_APP + 0x51;

/// Echo: before pointer input, the Echo bar and its panel step aside if the
/// pointer will be on them (a move into one, or a press or scroll where the pointer is).
fn echo_bar_step_aside(events: &[PlannedEvent]) {
    for class in [ECHO_BAR_CLASS, ECHO_PANEL_CLASS] {
        echo_window_step_aside(class, events);
    }
}

fn echo_window_step_aside(class: windows::core::PCWSTR, events: &[PlannedEvent]) {
    use windows::Win32::Foundation::RECT;
    use windows::Win32::UI::WindowsAndMessaging::{
        FindWindowW, GetWindowRect, IsWindowVisible, SMTO_ABORTIFHUNG, SendMessageTimeoutW,
    };
    let pointer = events.iter().any(|e| {
        matches!(
            e,
            PlannedEvent::MouseMove { .. }
                | PlannedEvent::MouseDown { .. }
                | PlannedEvent::MouseUp { .. }
                | PlannedEvent::Scroll { .. }
        )
    });
    if !pointer {
        return;
    }
    // SAFETY: plain window queries and one bounded message to the bar.
    unsafe {
        let Ok(bar) = FindWindowW(class, None) else {
            return;
        };
        if bar.is_invalid() || !IsWindowVisible(bar).as_bool() {
            return;
        }
        let mut r = RECT::default();
        if GetWindowRect(bar, &mut r).is_err() {
            return;
        }
        let inside =
            |x: f64, y: f64| x >= r.left as f64 && x < r.right as f64 && y >= r.top as f64 && y < r.bottom as f64;
        let mut cursor = POINT::default();
        let _ = GetCursorPos(&mut cursor);
        let hit = inside(cursor.x as f64, cursor.y as f64)
            || events
                .iter()
                .any(|e| matches!(e, PlannedEvent::MouseMove { x, y } if inside(*x, *y)));
        if hit {
            let mut answer = 0usize;
            let _ = SendMessageTimeoutW(
                bar,
                ECHO_BAR_STEP_ASIDE,
                WPARAM(2500),
                LPARAM(0),
                SMTO_ABORTIFHUNG,
                200,
                Some(&mut answer),
            );
        }
    }
}

/// Holds what the agent holds down in drive mode, so the modifier guard
/// skips it and `release_all` lets go of it.
#[derive(Default)]
pub struct WinInput {
    held: Held,
    /// The layout the keys in `held` went down with (public #1561).
    held_layout: keys::HeldLayout<HKL>,
}

fn err(what: &'static str) -> impl Fn(windows::core::Error) -> String {
    move |e| format!("input: {what}: {e}")
}

/// The window is the bound instance's (same pid, same start time).
fn owned_by(h: HWND, target: TargetBinding) -> bool {
    !h.0.is_null() && probe::pid_of(h) == target.pid && probe::start_time(target.pid) == Some(target.start_time)
}

/// The target's control that takes keys: the thread's focus window; when
/// that is null (the app is in the background, so Windows reports no
/// focus), the caret's window, then the thread's active window, then the
/// topmost window. Each candidate must belong to the target.
pub(crate) fn focus_window(target: TargetBinding) -> Result<HWND, String> {
    let windows = probe::windows();
    let top = winlist::paint_order(&windows, target)
        .last()
        .map(|(h, _)| probe::hwnd(*h))
        .ok_or("off_target_window")?;
    // A Store app's input thread is its CoreWindow's, not the frame host's.
    let top = probe::hwnd(probe::owner_of(top).1);
    // SAFETY: plain queries on a window of the target.
    unsafe {
        let thread = GetWindowThreadProcessId(top, None);
        let mut gui = GUITHREADINFO {
            cbSize: size_of::<GUITHREADINFO>() as u32,
            ..Default::default()
        };
        let candidates = if GetGUIThreadInfo(thread, &mut gui).is_ok() {
            [gui.hwndFocus, gui.hwndCaret, gui.hwndActive].map(|h| h.0 as isize)
        } else {
            [0; 3]
        };
        let h = probe::hwnd(winlist::first_window(&candidates, top.0 as isize));
        if !owned_by(h, target) {
            return Err("off_target_window".into());
        }
        Ok(h)
    }
}

/// The target's window under a screen point for a background message. The
/// topmost window there, when it is the target's (unchanged behaviour);
/// otherwise (Echo) another app's window covers the target at that point,
/// and since background input is posted straight to the target, the
/// target's own deepest visible child window at that point is used. Either
/// way the window must belong to the bound instance.
fn window_at(screen: POINT, target: TargetBinding) -> Result<HWND, String> {
    // SAFETY: plain queries; the result is checked before use.
    let h = unsafe { WindowFromPoint(screen) };
    if owned_by(h, target) {
        return Ok(h);
    }
    let top = winlist::target_top_at(&probe::windows(), target, screen.x as f64, screen.y as f64)
        .ok_or("off_target_window")?;
    // A Store app's input window is its CoreWindow, not the frame host's frame.
    let mut h = probe::hwnd(probe::owner_of(probe::hwnd(top)).1);
    // Descend to the deepest visible child that holds the point (bounded:
    // window trees are shallow; a cycle cannot happen, but never loop forever).
    for _ in 0..32 {
        let mut client = screen;
        // SAFETY: valid window and out pointer; failure leaves `client` unused below.
        if !unsafe { ScreenToClient(h, &mut client) }.as_bool() {
            break;
        }
        // SAFETY: plain query on a window of the target.
        let child = unsafe { ChildWindowFromPointEx(h, client, CWP_SKIPINVISIBLE | CWP_SKIPTRANSPARENT) };
        if child.0.is_null() || child == h {
            break;
        }
        h = child;
    }
    if !owned_by(h, target) {
        return Err("off_target_window".into());
    }
    Ok(h)
}

fn post(h: HWND, msg: u32, wparam: usize, lparam: isize) -> Result<(), String> {
    // SAFETY: PostMessageW copies the values; the window was checked to be the target's.
    unsafe { PostMessageW(Some(h), msg, WPARAM(wparam), LPARAM(lparam)) }.map_err(err("post"))
}

fn background(events: &[PlannedEvent], target: TargetBinding) -> Result<&'static str, String> {
    let msgs = background::messages(events)?;
    let mut focus: Option<HWND> = None;
    for m in msgs {
        match m {
            Msg::Mouse { msg, x, y, wparam } => {
                let screen = POINT {
                    x: x.floor() as i32,
                    y: y.floor() as i32,
                };
                let h = window_at(screen, target)?;
                let mut client = screen;
                // SAFETY: valid window and out pointer.
                unsafe {
                    let _ = ScreenToClient(h, &mut client);
                }
                post(h, msg, wparam, background::point_lparam(client.x, client.y))?;
            }
            Msg::Wheel { msg, x, y, delta } => {
                let screen = POINT {
                    x: x.floor() as i32,
                    y: y.floor() as i32,
                };
                let h = window_at(screen, target)?;
                post(
                    h,
                    msg,
                    ((delta as u16) as usize) << 16,
                    background::point_lparam(screen.x, screen.y),
                )?;
            }
            Msg::Key { msg, vk } => {
                let h = match focus {
                    Some(h) => h,
                    None => *focus.insert(focus_window(target)?),
                };
                // SAFETY: a pure mapping call.
                let scan = unsafe { MapVirtualKeyW(vk as u32, MAPVK_VK_TO_VSC) };
                let extended = keys::EXTENDED_VKS.contains(&vk);
                post(h, msg, vk as usize, background::key_lparam(msg, scan, extended))?;
            }
            Msg::Char { unit } => {
                let h = match focus {
                    Some(h) => h,
                    None => *focus.insert(focus_window(target)?),
                };
                post(h, background::WM_CHAR, unit as usize, 1)?;
            }
            Msg::Sleep { ms } => std::thread::sleep(Duration::from_millis(ms)),
        }
    }
    Ok("pid-events")
}

fn input(r: &Record) -> Option<INPUT> {
    Some(match *r {
        Record::Mouse { dx, dy, data, flags } => INPUT {
            r#type: INPUT_MOUSE,
            Anonymous: INPUT_0 {
                mi: MOUSEINPUT {
                    dx,
                    dy,
                    mouseData: data as u32,
                    dwFlags: MOUSE_EVENT_FLAGS(flags),
                    time: 0,
                    dwExtraInfo: EXTRA_INFO,
                },
            },
        },
        Record::Key { vk, scan, flags } => INPUT {
            r#type: INPUT_KEYBOARD,
            // Echo: a real key carries its hardware scan code. Chromium (Edge,
            // Chrome) derives the DOM `key`/`code` from it: arrows sent with
            // scan 0 reached play2048.co as nothing, the same arrows with the
            // scan code moved the board (measured). Unicode units keep theirs.
            Anonymous: INPUT_0 {
                ki: KEYBDINPUT {
                    wVk: VIRTUAL_KEY(vk),
                    wScan: key_scan(vk, scan, flags),
                    dwFlags: KEYBD_EVENT_FLAGS(flags),
                    time: 0,
                    dwExtraInfo: EXTRA_INFO,
                },
            },
        },
        Record::Sleep { .. } => return None,
    })
}

/// The scan code for a key record: its own when set or when it is a
/// Unicode unit, else the layout's scan code for the virtual key.
fn key_scan(vk: u16, scan: u16, flags: u32) -> u16 {
    if scan != 0 || vk == 0 || flags & keys::KEYEVENTF_UNICODE != 0 {
        return scan;
    }
    // SAFETY: a pure mapping call.
    unsafe { MapVirtualKeyW(vk as u32, MAPVK_VK_TO_VSC) as u16 }
}

/// One SendInput call; returns how many records Windows accepted.
fn send(records: &[Record]) -> usize {
    let inputs: Vec<INPUT> = records.iter().filter_map(input).collect();
    if inputs.is_empty() {
        return records.len();
    }
    // SAFETY: a slice of fully initialized INPUT records.
    unsafe { SendInput(&inputs, size_of::<INPUT>() as i32) as usize }
}

/// The virtual screen and the foreground thread's keyboard layout.
fn screen_and_layout() -> (keys::VirtualScreen, HKL) {
    // SAFETY: system metrics and the foreground thread's layout are plain reads.
    unsafe {
        let screen = [
            GetSystemMetrics(SM_XVIRTUALSCREEN),
            GetSystemMetrics(SM_YVIRTUALSCREEN),
            GetSystemMetrics(SM_CXVIRTUALSCREEN),
            GetSystemMetrics(SM_CYVIRTUALSCREEN),
        ];
        let thread = GetWindowThreadProcessId(GetForegroundWindow(), None);
        (screen, GetKeyboardLayout(thread))
    }
}

fn layout_fn(layout: HKL) -> impl Fn(char) -> Option<i16> {
    move |c| {
        let mut units = [0u16; 2];
        // SAFETY: VkKeyScanExW is a pure lookup in the layout.
        (c.encode_utf16(&mut units).len() == 1).then(|| unsafe { VkKeyScanExW(units[0], layout) })
    }
}

const FAST_PASTE_MIN_CHARS: usize = 24;

/// Safe GUI programs where clipboard Ctrl+V reliably inserts long plain text
/// (~55 ms vs ~4,000 ms for 200 chars at 15 ms/char) without terminal quirks.
pub(crate) fn fast_paste_eligible(text: &str, prog_stem: &str) -> bool {
    if text.chars().count() < FAST_PASTE_MIN_CHARS {
        return false;
    }
    if text.chars().any(|c| c.is_control()) {
        return false;
    }
    matches!(
        prog_stem.to_ascii_lowercase().as_str(),
        "msedge"
            | "chrome"
            | "firefox"
            | "brave"
            | "notepad"
            | "code"
            | "winword"
            | "powerpnt"
            | "excel"
            | "mspaint"
            | "photoshop"
            | "adobe premiere pro"
            | "afterfx"
            | "obs64"
            | "explorer"
    )
}

/// Fast clipboard-backed paste for a single long Unicode typing event:
/// saves and restores any existing plain-text clipboard, and bails out cleanly
/// (returning None -> normal SendInput typing) if the clipboard holds non-text
/// data (images/files) or cannot be opened.
fn try_fast_paste(events: &[PlannedEvent]) -> Option<Result<&'static str, String>> {
    use windows::Win32::Foundation::HGLOBAL;
    use windows::Win32::System::DataExchange::{
        CloseClipboard, CountClipboardFormats, EmptyClipboard, GetClipboardData, IsClipboardFormatAvailable,
        OpenClipboard, SetClipboardData,
    };
    use windows::Win32::System::Memory::{GMEM_MOVEABLE, GlobalAlloc, GlobalLock, GlobalUnlock};
    use windows::Win32::UI::Input::KeyboardAndMouse::{KEYEVENTF_KEYUP, VK_CONTROL, VK_V};

    if std::env::var("ECHO_FAST_PASTE").ok().as_deref() == Some("0") {
        return None;
    }
    let text = match events {
        [PlannedEvent::Unicode { text }] => text.as_str(),
        _ => return None,
    };
    // Identify foreground process stem cleanly.
    let fg = unsafe { GetForegroundWindow() };
    let pid = probe::pid_of(fg);
    let exe = probe::image_path(pid).unwrap_or_default();
    let stem = std::path::Path::new(&exe)
        .file_stem()
        .and_then(|s| s.to_str())
        .unwrap_or("");
    if !fast_paste_eligible(text, stem) {
        return None;
    }

    const CF_UNICODETEXT: u32 = 13;
    let write_wide = |wide: &[u16]| -> bool {
        // SAFETY: allocates moveable UTF-16 buffer owned by Windows once SetClipboardData succeeds.
        unsafe {
            let bytes = wide.len() * size_of::<u16>();
            let Ok(hmem) = GlobalAlloc(GMEM_MOVEABLE, bytes) else {
                return false;
            };
            let ptr = GlobalLock(hmem) as *mut u16;
            if ptr.is_null() {
                return false;
            }
            std::ptr::copy_nonoverlapping(wide.as_ptr(), ptr, wide.len());
            let _ = GlobalUnlock(hmem);
            SetClipboardData(CF_UNICODETEXT, Some(windows::Win32::Foundation::HANDLE(hmem.0))).is_ok()
        }
    };

    // SAFETY: Win32 clipboard API guarded by OpenClipboard / CloseClipboard.
    let saved_prev: Option<Vec<u16>> = unsafe {
        if OpenClipboard(None).is_err() {
            return None;
        }
        let has_text = IsClipboardFormatAvailable(CF_UNICODETEXT).is_ok();
        let fmt_count = CountClipboardFormats();
        if !has_text && fmt_count > 0 {
            // Clipboard holds non-text data (image/file): never overwrite user's data!
            let _ = CloseClipboard();
            return None;
        }
        let prev = if has_text {
            GetClipboardData(CF_UNICODETEXT).ok().and_then(|h| {
                let ptr = GlobalLock(HGLOBAL(h.0)) as *const u16;
                if ptr.is_null() {
                    return None;
                }
                let mut len = 0usize;
                while len < 1_000_000 && *ptr.add(len) != 0 {
                    len += 1;
                }
                let copy = std::slice::from_raw_parts(ptr, len + 1).to_vec();
                let _ = GlobalUnlock(HGLOBAL(h.0));
                Some(copy)
            })
        } else {
            None
        };
        let _ = EmptyClipboard();
        let mut wide: Vec<u16> = text.encode_utf16().collect();
        wide.push(0);
        let ok = write_wide(&wide);
        let _ = CloseClipboard();
        if !ok {
            return None;
        }
        prev
    };

    // Send Ctrl+V via tagged SendInput.
    let paste_records = [
        Record::Key { vk: VK_CONTROL.0, scan: 0, flags: 0 },
        Record::Key { vk: VK_V.0, scan: 0, flags: 0 },
        Record::Key { vk: VK_V.0, scan: 0, flags: KEYEVENTF_KEYUP.0 },
        Record::Key { vk: VK_CONTROL.0, scan: 0, flags: KEYEVENTF_KEYUP.0 },
    ];
    let sent = send(&paste_records);
    std::thread::sleep(Duration::from_millis(45));

    // Restore original plain-text clipboard (or leave empty if it was empty).
    unsafe {
        if OpenClipboard(None).is_ok() {
            let _ = EmptyClipboard();
            if let Some(prev) = saved_prev {
                let _ = write_wide(&prev);
            }
            let _ = CloseClipboard();
        }
    }

    if sent < paste_records.len() {
        return Some(Err("input: Windows blocked fast paste".into()));
    }
    Some(Ok("hid-events"))
}

impl WinInput {
    fn drive(&mut self, events: &[PlannedEvent], target: Option<TargetBinding>) -> Result<&'static str, String> {
        // SAFETY: GetAsyncKeyState only reads key state.
        keys::modifier_guard(
            &|vk| unsafe { GetAsyncKeyState(vk as i32) } < 0,
            &keys::held_vks(&self.held),
        )?;
        if let Some(target) = target {
            // Private mode: the pointer and the keys stay on the bound app,
            // as in background mode. Checked before anything is sent.
            let mut cursor = POINT::default();
            // SAFETY: plain reads; results are checked before use.
            let (cursor, front) = unsafe {
                let _ = GetCursorPos(&mut cursor);
                (cursor, GetForegroundWindow())
            };
            let on_target = |x: f64, y: f64| {
                // SAFETY: a plain query; the window is checked against the target.
                owned_by(
                    unsafe {
                        WindowFromPoint(POINT {
                            x: x.floor() as i32,
                            y: y.floor() as i32,
                        })
                    },
                    target,
                )
            };
            keys::require_on_target(
                events,
                (cursor.x as f64, cursor.y as f64),
                &on_target,
                owned_by(front, target),
            )?;
        }
        echo_bar_step_aside(events);
        if self.held.is_empty()
            && let Some(res) = try_fast_paste(events)
        {
            return res;
        }
        let (screen, front_layout) = screen_and_layout();
        let layout = self.held_layout.for_batch(front_layout);
        // Checked again before each typed character after the first (#939
        // review): Esc, a takeover, a held modifier or another window in
        // front stops the line within one pause.
        let user_input = monitor::user_input_count;
        // SAFETY: GetAsyncKeyState only reads key state.
        let modifiers =
            |held: &Held| keys::modifier_guard(&|vk| unsafe { GetAsyncKeyState(vk as i32) } < 0, &keys::held_vks(held));
        // SAFETY: a plain read.
        let front = || unsafe { GetForegroundWindow() }.0 as isize;
        let on_target = |w: isize| target.is_none_or(|t| owned_by(HWND(w as *mut _), t));
        let mut watch = keys::TypingWatch::new(&user_input, &modifiers, &front, &on_target);
        let driven = keys::drive(
            events,
            screen,
            &layout_fn(layout),
            &mut self.held,
            &mut send,
            &mut |ms| std::thread::sleep(Duration::from_millis(ms)),
            &mut |ms, held| {
                std::thread::sleep(Duration::from_millis(ms));
                watch.check(held)
            },
        );
        self.held_layout.after_batch(&self.held, layout);
        driven?;
        Ok("hid-events")
    }
}

impl Input for WinInput {
    fn name(&self) -> &'static str {
        "win32"
    }

    /// Echo: `open "Name"` (win::open).
    fn open(
        &mut self,
        req: &freefall_client_core::open::OpenRequest,
    ) -> Result<freefall_client_core::open::OpenResult, String> {
        super::open::open(req)
    }

    fn can_open(&self) -> bool {
        true
    }

    /// Echo: `window.front` (win::open).
    fn front(&mut self, app: &str) -> bool {
        super::open::front(app)
    }

    fn can_front(&self) -> bool {
        true
    }

    /// Echo: the system pointer, for client.state.
    fn pointer(&self) -> Option<(f64, f64)> {
        let mut p = POINT::default();
        // SAFETY: valid out pointer.
        unsafe { GetCursorPos(&mut p) }.ok()?;
        Some((p.x as f64, p.y as f64))
    }

    fn post(
        &mut self,
        events: &[PlannedEvent],
        mode: Mode,
        target: Option<TargetBinding>,
    ) -> Result<&'static str, String> {
        match mode {
            Mode::Background => background(events, target.ok_or("no_target_app")?),
            Mode::Drive => self.drive(events, target),
            Mode::DryRun | Mode::Guide => Err("bad_command: nothing is posted in this mode".into()),
        }
    }

    fn held(&self) -> Vec<String> {
        self.held.names()
    }

    fn release_all(&mut self) -> Result<Vec<String>, String> {
        self.release_with(keys::release_records)
    }

    fn let_go(&mut self) -> Result<Vec<String>, String> {
        self.release_with(keys::let_go_records)
    }
}

type Records = fn(&Held, keys::VirtualScreen, &dyn Fn(char) -> Option<i16>) -> Vec<keys::Record>;

impl WinInput {
    fn release_with(&mut self, records_for: Records) -> Result<Vec<String>, String> {
        if self.held.is_empty() {
            return Ok(Vec::new());
        }
        let names = self.held.names();
        let (screen, front_layout) = screen_and_layout();
        let layout = self.held_layout.for_release(front_layout);
        let records = records_for(&self.held, screen, &layout_fn(layout));
        // Forget them either way: retrying a blocked release would only repeat.
        self.held.clear();
        if send(&records) < records.len() {
            return Err(format!("input: Windows blocked releasing {}", names.join(", ")));
        }
        Ok(names)
    }
}

#[cfg(test)]
mod fast_paste_tests {
    use super::fast_paste_eligible;

    #[test]
    fn eligible_for_long_plain_text_in_gui_apps_only() {
        let long = "Testing Georgia font in Echo email body";
        assert!(fast_paste_eligible(long, "msedge"));
        assert!(fast_paste_eligible(long, "notepad"));
        assert!(fast_paste_eligible(long, "code"));
        assert!(!fast_paste_eligible("short text", "msedge"));
        assert!(!fast_paste_eligible("line one\nline two long text here", "msedge"));
        assert!(!fast_paste_eligible(long, "windowsterminal"));
        assert!(!fast_paste_eligible(long, "powershell"));
        assert!(!fast_paste_eligible(long, "calculatorapp"));
    }
}
