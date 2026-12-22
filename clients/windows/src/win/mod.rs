//! The real Windows backends. Compiled on Windows only; every decision they
//! make lives in the OS-neutral modules next to this one, tested on any OS.

pub mod ax;
pub mod capture;
pub mod confirm;
pub mod hotkey;
pub mod input;
pub mod jpeg;
pub mod mic;
pub mod monitor;
pub mod open;
pub mod overlay;
pub mod paint;
pub mod probe;
mod speaker;
pub mod watch;

use freefall_client_core::backend::Backends;
use freefall_client_core::privacy::TargetBinding;
use windows::Win32::System::Com::{COINIT_MULTITHREADED, CoInitializeEx};
use windows::Win32::System::Threading::{AttachThreadInput, GetCurrentThreadId};
use windows::Win32::UI::HiDpi::{DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2, SetProcessDpiAwarenessContext};
use windows::Win32::UI::WindowsAndMessaging::{
    BringWindowToTop, GetForegroundWindow, GetWindowThreadProcessId, SW_SHOWNOACTIVATE, SetForegroundWindow, ShowWindow,
};

use crate::winlist;

/// Once per process, on the thread that runs the session: per-monitor DPI
/// awareness (every coordinate is a physical pixel) and a COM apartment.
pub fn init() -> Result<(), String> {
    // SAFETY: process-wide settings, called before any window or COM object.
    unsafe {
        // Fails when already set (by a manifest): fine either way.
        let _ = SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
        let hr = CoInitializeEx(None, COINIT_MULTITHREADED);
        if hr.is_err() {
            return Err(format!("COM: {}", windows::core::Error::from(hr)));
        }
    }
    Ok(())
}

/// The app instance for `--private NAME`: the process of the topmost visible
/// window whose executable is NAME.exe (a Store app's through its frame).
/// When none matches, the error lists the windows that were considered.
pub fn find_target(name: &str) -> Result<TargetBinding, String> {
    let find = || {
        winlist::find_target_in(
            &probe::raw_windows(),
            name,
            &probe::memo_start_time(),
            &probe::image_path,
            &probe::title,
        )
    };
    match find() {
        Ok(t) => Ok(t),
        Err(e) => {
            // Echo: the app is open but minimized. Restore it without
            // activating it (SW_SHOWNOACTIVATE keeps the user's window in
            // front), then bind it as usual.
            let Some(h) = winlist::minimized_match(&probe::raw_windows(), name, &probe::image_path) else {
                return Err(e);
            };
            // SAFETY: a window handle from EnumWindows; a stale one fails harmlessly.
            let _ = unsafe { ShowWindow(probe::hwnd(h), SW_SHOWNOACTIVATE) };
            for _ in 0..20 {
                std::thread::sleep(std::time::Duration::from_millis(50));
                if let Ok(t) = find() {
                    eprintln!("note: {name} was minimized; restored it without switching to it");
                    return Ok(t);
                }
            }
            Err(e)
        }
    }
}

/// Echo: Drive on one app (`--private`) brings it to the front first, as the
/// macOS client's `open` does; the client never clicks or types into a
/// window that is not in front. Verified: the foreground window must belong
/// to the target afterwards.
pub fn bring_to_front(target: TargetBinding, name: &str) -> Result<(), String> {
    let in_front = || {
        // SAFETY: a plain read.
        let f = unsafe { GetForegroundWindow() };
        !f.0.is_null() && probe::pid_of(f) == target.pid && probe::start_time(target.pid) == Some(target.start_time)
    };
    if in_front() {
        return Ok(());
    }
    let Some(h) = winlist::target_main(&probe::windows(), target).map(probe::hwnd) else {
        return Err(format!("no on-screen window of {name} to bring to the front"));
    };
    // SAFETY: Win32 calls on a window handle from EnumWindows (a stale one
    // fails harmlessly) and on thread ids from the system; every result is
    // checked, and the input queues are detached again before returning.
    unsafe {
        if !SetForegroundWindow(h).as_bool() {
            // Windows lets a background process take the foreground only
            // with the foreground thread's input queue attached.
            let fg_thread = GetWindowThreadProcessId(GetForegroundWindow(), None);
            let me = GetCurrentThreadId();
            let attached = fg_thread != 0 && fg_thread != me && AttachThreadInput(me, fg_thread, true).as_bool();
            let _ = BringWindowToTop(h);
            let _ = SetForegroundWindow(h);
            if attached && !AttachThreadInput(me, fg_thread, false).as_bool() {
                eprintln!("note: could not detach from the foreground thread's input");
            }
        }
    }
    for _ in 0..20 {
        if in_front() {
            eprintln!("note: brought {name} to the front for Drive mode");
            return Ok(());
        }
        std::thread::sleep(std::time::Duration::from_millis(50));
    }
    Err(format!(
        "could not bring {name} to the front; click it once and try again"
    ))
}

/// Capture, UI Automation, input and the process probe. `target` is the
/// bound instance in Private mode; None for full screen.
pub fn backends(target: Option<TargetBinding>, background: bool) -> Result<Backends, String> {
    Ok(Backends {
        capture: Box::new(capture::WinCapture::new(target)?),
        ax: Box::new(ax::WinAx::new(background)?),
        input: Box::new(input::WinInput::default()),
        probe: Box::new(probe::WinProbe),
    })
}
