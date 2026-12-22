//! Echo.exe: the Echo bar, Echo's visible app on Windows.
//!
//! A pill at the top of the screen (always on top, hidden from screen
//! capture, never taking focus unless the user types in it) that shows what
//! Echo is doing and takes tasks, voice, Live and Stop. One launch gets
//! everything: the bar starts the Echo bridge (which runs the Freefall brain
//! and client) when it is not running, and talks to it over its loopback-only
//! port with the same messages as the phone.

#![cfg_attr(not(test), windows_subsystem = "windows")]

#[cfg(windows)]
mod bar;
#[cfg(windows)]
mod link;
mod menu;
#[cfg(windows)]
mod panel;
#[cfg(windows)]
mod store;
#[cfg(windows)]
mod tour;

#[cfg(windows)]
fn main() {
    use windows::Win32::Foundation::{ERROR_ALREADY_EXISTS, GetLastError, LPARAM, WPARAM};
    use windows::Win32::System::Threading::CreateMutexW;
    use windows::Win32::UI::HiDpi::{DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2, SetProcessDpiAwarenessContext};
    use windows::Win32::UI::WindowsAndMessaging::{FindWindowW, PostMessageW};
    use windows::core::w;

    // `Echo.exe --tour-preview DIR`: draw the welcome tour's steps to PNGs and exit.
    let args: Vec<String> = std::env::args().collect();
    if let Some(i) = args.iter().position(|a| a == "--tour-preview") {
        let dir = std::path::PathBuf::from(args.get(i + 1).cloned().unwrap_or_else(|| ".".into()));
        if let Err(e) = tour::preview(&dir) {
            store::log(&format!("tour preview: {e}"));
        }
        return;
    }
    // `Echo.exe --panel-preview FILE.json OUT.png [SCROLL] [SCALE]`: draw a panel message to a PNG and exit.
    if let Some(i) = args.iter().position(|a| a == "--panel-preview") {
        let num = |n: usize, or: f32| args.get(i + n).and_then(|v| v.parse().ok()).unwrap_or(or);
        let data = args.get(i + 1).and_then(|p| std::fs::read_to_string(p).ok()).and_then(|t| serde_json::from_str(&t).ok());
        let out = std::path::PathBuf::from(args.get(i + 2).cloned().unwrap_or_else(|| "panel.png".into()));
        if let Err(e) = panel::preview(&data.unwrap_or_default(), num(3, 0.0), num(4, 1.5), &out) {
            store::log(&format!("panel preview: {e}"));
        }
        return;
    }
    // Started with Windows: the bar keeps the place and visibility it had.
    // Started by the user (shortcut, Start menu): it shows.
    let at_login = std::env::args().any(|a| a == "--autostart");
    // SAFETY: process-wide setup calls before any window exists.
    unsafe {
        let _ = SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
        // One bar: a second launch shows the first one.
        let _mutex = CreateMutexW(None, false, w!("Local\\EchoBar"));
        if GetLastError() == ERROR_ALREADY_EXISTS {
            if let Ok(h) = FindWindowW(bar::CLASS, None) {
                let _ = PostMessageW(Some(h), bar::WM_SHOW, WPARAM(0), LPARAM(0));
            }
            return;
        }
        std::mem::forget(_mutex);
    }
    if let Err(e) = bar::run(at_login) {
        store::log(&format!("Echo bar stopped: {e}"));
    }
}

#[cfg(not(windows))]
fn main() {
    eprintln!("The Echo bar runs on Windows.");
}
