//! Echo: what the user does while Echo guides them ("show me how to ...") or
//! watches them ("watch me ..."): the control they click, by its name in UI
//! Automation, and shortcuts. Typing is told as "something was typed" with the
//! name of the field, never the text; a password field has no name. Nothing is
//! read while it is off, and Echo's own windows are left out.
//!
//! The hook thread only passes the event on. The names are read here, on a
//! thread of its own. A click can change the control's name before it is read
//! ("Save draft" becomes "Saved"), so what is under a resting pointer is read
//! before the click; without that, right after the button went down.

use std::sync::mpsc::{Receiver, RecvTimeoutError, Sender, channel};
use std::time::{Duration, Instant};

use freefall_client_core::backend::Watcher;
use freefall_client_core::protocol::UserDid;
use windows::Win32::Foundation::POINT;
use windows::Win32::System::Com::{CLSCTX_INPROC_SERVER, COINIT_MULTITHREADED, CoCreateInstance, CoInitializeEx};
use windows::Win32::UI::Accessibility::{
    CUIAutomation, IUIAutomation, IUIAutomationElement, IUIAutomationTreeWalker, IUIAutomationValuePattern,
    UIA_ValuePatternId,
};
use windows::Win32::UI::Input::KeyboardAndMouse::GetDoubleClickTime;
use windows::Win32::Foundation::HWND;
use windows::Win32::UI::WindowsAndMessaging::{
    GA_ROOT, GetAncestor, GetCursorPos, GetForegroundWindow, WindowFromPoint,
};

use super::{monitor, probe};
use crate::hooks::Did;
use crate::uia::{self, UiaElement};

/// Typing is told again at most this often: the brain wants to know when it stops.
const TYPED_EVERY: Duration = Duration::from_millis(500);
/// How far a click's element may be inside the control it belongs to (the text in a button).
const CLIMB: usize = 5;
/// How often to see whether the pointer rests on something new.
const LOOK_EVERY: Duration = Duration::from_millis(25);
/// What is under a resting pointer is read again after this: the page may have changed.
const LOOK_AGAIN: Duration = Duration::from_millis(400);
/// How often to ask again, LOOK_EVERY apart, when all it said was "the page".
const ROUGH_TIMES: u32 = 8;
/// Two clicks this close together (pixels) can be a double click.
const SAME_PLACE: i32 = 4;

#[derive(Default)]
pub struct WinWatcher {
    rx: Option<Receiver<UserDid>>,
}

impl Watcher for WinWatcher {
    fn set(&mut self, on: bool) {
        // Dropping the hook's sender ends the reading thread.
        monitor::watch(None);
        self.rx = None;
        if !on {
            return;
        }
        let (raw, events) = channel();
        let (tx, rx) = channel();
        if std::thread::Builder::new()
            .name("echo-watch".into())
            .spawn(move || name_events(&events, &tx))
            .is_ok()
        {
            monitor::watch(Some(raw));
            self.rx = Some(rx);
        }
    }

    fn drain(&mut self) -> Vec<UserDid> {
        self.rx.as_ref().map(|rx| rx.try_iter().collect()).unwrap_or_default()
    }
}

impl Drop for WinWatcher {
    fn drop(&mut self) {
        monitor::watch(None);
    }
}

fn name_events(events: &Receiver<Did>, tx: &Sender<UserDid>) {
    // SAFETY: this thread's own COM apartment and UI Automation client.
    let reader = unsafe {
        let _ = CoInitializeEx(None, COINIT_MULTITHREADED);
        CoCreateInstance::<_, IUIAutomation>(&CUIAutomation, None, CLSCTX_INPROC_SERVER)
            .and_then(|u| u.ControlViewWalker().map(|w| (u, w)))
    };
    let Ok((uia, walker)) = reader else {
        eprintln!("watch: UI Automation is not available");
        return;
    };
    let mut last_click: Option<((i32, i32), u32)> = None;
    let mut last_typed: Option<Instant> = None;
    // SAFETY: queries for a point on the screen.
    let under = |at: (i32, i32)| unsafe {
        let pt = POINT { x: at.0, y: at.1 };
        told(uia.ElementFromPoint(pt).ok().map(|e| control(&walker, e)), WindowFromPoint(pt), "click")
    };
    let near = |a: (i32, i32), b: (i32, i32)| (a.0 - b.0).abs() <= SAME_PLACE && (a.1 - b.1).abs() <= SAME_PLACE;
    let mut before: Option<((i32, i32), Instant, Option<UserDid>)> = None; // under the pointer, since the last thing done
    let mut was: Option<(i32, i32)> = None;
    let mut rough = 0; // how often the answer was only "the page"
    loop {
        let did = match events.recv_timeout(LOOK_EVERY) {
            Ok(did) => did,
            Err(RecvTimeoutError::Disconnected) => return,
            Err(RecvTimeoutError::Timeout) => {
                let mut p = POINT::default();
                // SAFETY: valid out pointer.
                if unsafe { GetCursorPos(&mut p) }.is_ok() {
                    let now = (p.x, p.y);
                    let rests = was.is_some_and(|w| near(now, w));
                    was = Some(now);
                    let known = before.as_ref().is_some_and(|(at, t, d)| {
                        // A browser answers the first question about a place with the whole page, and with
                        // the control only after that (Edge, 2026-12-22): ask such a place a few times.
                        let page = d.as_ref().is_some_and(|d| d.role.as_deref() == Some("document"));
                        near(*at, now) && t.elapsed() < LOOK_AGAIN && !(page && rough < ROUGH_TIMES)
                    });
                    if rests && !known {
                        let same = before.as_ref().is_some_and(|(at, ..)| near(*at, now));
                        rough = if same { rough + 1 } else { 0 };
                        before = Some((now, Instant::now(), under(now)));
                    }
                }
                continue;
            }
        };
        let seen = before.take(); // what the user does now can change what is there
        let out = match did {
            Did::Click { at, right, ms } => {
                last_typed = None;
                // SAFETY: a plain read.
                let within = unsafe { GetDoubleClickTime() };
                let double = !right
                    && last_click.is_some_and(|(p, t)| ms.wrapping_sub(t) <= within && near(p, at));
                last_click = (!right && !double).then_some((at, ms));
                let known = seen.filter(|(p, t, _)| near(*p, at) && t.elapsed() < LOOK_AGAIN * 2).and_then(|(_, _, d)| d);
                known.or_else(|| under(at)).map(|d| UserDid { right, double, ..d })
            }
            Did::Typed => {
                if last_typed.is_some_and(|t| t.elapsed() < TYPED_EVERY) {
                    continue;
                }
                last_typed = Some(Instant::now());
                // SAFETY: queries for the element and window with the keyboard focus.
                let (e, h) = unsafe { (uia.GetFocusedElement().ok(), GetForegroundWindow()) };
                told(e, h, "typed")
            }
            Did::Keys(keys) => {
                last_typed = None;
                // SAFETY: a plain query; a null window has no program.
                let (pid, program) = place(unsafe { GetForegroundWindow() });
                (!ours(pid, program.as_deref())).then(|| UserDid {
                    did: "keys".into(),
                    keys: Some(keys),
                    program,
                    ..Default::default()
                })
            }
        };
        if let Some(d) = out
            && tx.send(d).is_err()
        {
            return;
        }
    }
}

fn program(pid: u32) -> Option<String> {
    let exe = probe::image_path(pid)?;
    let stem = std::path::Path::new(&exe).file_stem()?.to_string_lossy().to_lowercase();
    (!stem.is_empty()).then_some(stem)
}

/// Whose window this is. The taskbar and the desktop are Explorer's too, but what the
/// user does there is not in File Explorer: they get names of their own.
fn place(h: HWND) -> (u32, Option<String>) {
    // SAFETY: a plain query; a null or stale window gives a null one.
    let root = unsafe { GetAncestor(h, GA_ROOT) };
    let root = if root.is_invalid() { h } else { root };
    let pid = probe::owner_of(root).0;
    let own = match probe::class_name(root).as_str() {
        "Shell_TrayWnd" | "Shell_SecondaryTrayWnd" | "TopLevelWindowForOverflowXamlIsland" | "NotifyIconOverflowWindow" => {
            Some("taskbar".to_string())
        }
        "Progman" | "WorkerW" => Some("desktop".to_string()),
        _ => None,
    };
    (pid, own.or_else(|| program(pid)))
}

/// Echo's own bar, menu and notes: what the user does there is not part of the task.
fn ours(pid: u32, program: Option<&str>) -> bool {
    pid == std::process::id() || matches!(program, Some("echo" | "freefall-windows"))
}

/// The control an element belongs to: itself, or the nearest one around it that a
/// person would name ("the Save button", not the text inside it).
fn control(walker: &IUIAutomationTreeWalker, e: IUIAutomationElement) -> IUIAutomationElement {
    let mut at = e.clone();
    for _ in 0..CLIMB {
        // SAFETY: current property reads and a parent query on a live element.
        unsafe {
            let kind = at.CurrentControlType().map(|c| c.0).unwrap_or(0);
            let named = at.CurrentName().is_ok_and(|n| !n.to_string().trim().is_empty());
            let secret = at.CurrentIsPassword().map(|b| b.as_bool()).unwrap_or(true);
            if uia::is_control(kind) && (named || secret) {
                return at;
            }
            match walker.GetParentElement(&at) {
                Ok(parent) => at = parent,
                Err(_) => break,
            }
        }
    }
    e
}

/// Role and name of an element, and the program of window `h` it is in (a Store app or
/// a web view has its element in another process). None for Echo's own windows.
fn told(e: Option<IUIAutomationElement>, h: HWND, did: &str) -> Option<UserDid> {
    let (pid, program) = place(h);
    if ours(pid, program.as_deref()) {
        return None;
    }
    let Some(e) = e else {
        return Some(UserDid {
            did: did.into(),
            program,
            ..Default::default()
        });
    };
    // SAFETY: current property reads on a live element; a failed one means "unknown".
    let el = unsafe {
        let kind = e.CurrentControlType().map(|c| c.0).unwrap_or(0);
        let is_password = e.CurrentIsPassword().map(|b| b.as_bool()).unwrap_or(true); // unknown: treat as secret
        let editable = kind == uia::control::DOCUMENT
            && !is_password
            && e.GetCurrentPatternAs::<IUIAutomationValuePattern>(UIA_ValuePatternId)
                .and_then(|p| p.CurrentIsReadOnly())
                .is_ok_and(|b| !b.as_bool());
        UiaElement {
            control_type: kind,
            is_password,
            editable,
            name: if is_password {
                String::new()
            } else {
                e.CurrentName().map(|s| s.to_string()).unwrap_or_default()
            },
            ..Default::default()
        }
    };
    let info = uia::focus_info(&el);
    Some(UserDid {
        did: did.into(),
        role: Some(info.role),
        title: (!info.title.is_empty()).then_some(info.title),
        secure: el.is_password,
        program,
        ..Default::default()
    })
}
