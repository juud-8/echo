//! Echo: `open "Name"` on Windows (core::open has the rules, as the macOS
//! client's OpenTarget.swift). Apps come from the shell's Apps folder (what
//! the Start menu lists, Store apps included) and start through
//! `shell:AppsFolder\<id>`; links open in the default browser (in Private
//! mode only in the bound app, when it is a browser); folders open in File
//! Explorer. Nothing here sends input events.

use std::sync::{Mutex, OnceLock};
use std::time::{Duration, Instant};

use freefall_client_core::open::{self, OpenRequest, OpenResult};
use windows::Win32::Foundation::HWND;
use windows::Win32::System::Com::CoTaskMemFree;
use windows::Win32::System::Threading::{AttachThreadInput, GetCurrentThreadId};
use windows::Win32::UI::Shell::{
    BHID_EnumItems, FOLDERID_AppsFolder, FOLDERID_Desktop, FOLDERID_PublicDesktop, FOLDERID_Documents, FOLDERID_Downloads, FOLDERID_Music,
    FOLDERID_Pictures, FOLDERID_Profile, FOLDERID_Videos, IEnumShellItems, IShellItem, KF_FLAG_DEFAULT,
    SHGetKnownFolderItem, SHGetKnownFolderPath, SIGDN, SIGDN_NORMALDISPLAY, SIGDN_PARENTRELATIVEPARSING, ShellExecuteW,
};
use windows::Win32::UI::WindowsAndMessaging::{
    ASFW_ANY, AllowSetForegroundWindow, BringWindowToTop, GetForegroundWindow, GetWindowTextW,
    GetWindowThreadProcessId, IsIconic, SHOW_WINDOW_CMD, SW_RESTORE, SW_SHOWNOACTIVATE, SW_SHOWNORMAL,
    SetForegroundWindow, ShowWindow,
};
use windows::core::{GUID, HSTRING, PCWSTR, PWSTR, w};

use super::probe;

/// One entry of the Apps folder: its display name and its parsing name
/// (an AppUserModelID or a path the shell launches).
#[derive(Debug, Clone)]
pub struct AppEntry {
    pub name: String,
    pub id: String,
}

fn take(p: PWSTR) -> String {
    // SAFETY: a string the shell allocated with CoTaskMemAlloc; read once, then freed.
    unsafe {
        let s = p.to_string().unwrap_or_default();
        CoTaskMemFree(Some(p.0 as *const _));
        s
    }
}

fn display_name(item: &IShellItem, kind: SIGDN) -> Option<String> {
    // SAFETY: a COM call on a live item; the returned string is freed by `take`.
    unsafe { item.GetDisplayName(kind) }.ok().map(take)
}

/// Every app the Start menu lists. COM is already initialized (win::init).
pub fn apps() -> Result<Vec<AppEntry>, String> {
    // SAFETY: COM calls with checked results; every interface is released on drop.
    unsafe {
        let folder: IShellItem = SHGetKnownFolderItem(&FOLDERID_AppsFolder, KF_FLAG_DEFAULT, None)
            .map_err(|e| format!("open: the Apps list is unavailable ({e})"))?;
        let items: IEnumShellItems = folder
            .BindToHandler(None, &BHID_EnumItems)
            .map_err(|e| format!("open: the Apps list cannot be read ({e})"))?;
        let mut out = Vec::new();
        loop {
            let mut batch: [Option<IShellItem>; 1] = [None];
            let mut fetched = 0u32;
            if items.Next(&mut batch, Some(&mut fetched)).is_err() || fetched == 0 {
                break;
            }
            let Some(item) = batch[0].take() else { break };
            if let (Some(name), Some(id)) = (
                display_name(&item, SIGDN_NORMALDISPLAY),
                display_name(&item, SIGDN_PARENTRELATIVEPARSING),
            ) && !name.is_empty()
                && !id.is_empty()
            {
                out.push(AppEntry { name, id });
            }
            if out.len() > 5000 {
                break; // a sane bound on a broken enumerator
            }
        }
        Ok(out)
    }
}

/// Echo: programs registered under App Paths (HKLM and HKCU), as
/// (name, exe path). Adobe's 2026 apps register here but put nothing in
/// the Start menu, so `open "Photoshop"` found nothing. Only existing .exe
/// files; read-only.
fn app_paths() -> Vec<(String, String)> {
    use windows::Win32::Foundation::ERROR_SUCCESS;
    use windows::Win32::System::Registry::{
        HKEY, HKEY_CURRENT_USER, HKEY_LOCAL_MACHINE, KEY_READ, RRF_RT_REG_EXPAND_SZ, RRF_RT_REG_SZ, RegCloseKey,
        RegEnumKeyExW, RegGetValueW, RegOpenKeyExW,
    };
    let mut out = Vec::new();
    for root in [HKEY_LOCAL_MACHINE, HKEY_CURRENT_USER] {
        let mut key = HKEY::default();
        // SAFETY: registry reads with checked results; the key is closed below.
        unsafe {
            if RegOpenKeyExW(root, w!("SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\App Paths"), None, KEY_READ, &mut key)
                != ERROR_SUCCESS
            {
                continue;
            }
            for i in 0..2000u32 {
                let mut name = [0u16; 260];
                let mut len = name.len() as u32;
                if RegEnumKeyExW(key, i, Some(PWSTR(name.as_mut_ptr())), &mut len, None, None, None, None)
                    != ERROR_SUCCESS
                {
                    break;
                }
                let sub = HSTRING::from_wide(&name[..len as usize]);
                let mut data = [0u16; 1024];
                let mut size = (data.len() * 2) as u32;
                if RegGetValueW(
                    key,
                    &sub,
                    PCWSTR::null(),
                    RRF_RT_REG_SZ | RRF_RT_REG_EXPAND_SZ,
                    None,
                    Some(data.as_mut_ptr().cast()),
                    Some(&mut size),
                ) != ERROR_SUCCESS
                {
                    continue;
                }
                let n = (size as usize / 2).saturating_sub(1).min(data.len());
                let path = String::from_utf16_lossy(&data[..n]).trim().trim_matches('"').to_string();
                if path.to_lowercase().ends_with(".exe") && std::fs::metadata(&path).is_ok_and(|m| m.is_file()) {
                    for alias in open::app_path_names(&path) {
                        out.push((alias, path.clone()));
                    }
                }
            }
            let _ = RegCloseKey(key);
        }
    }
    out
}

const APPS_CACHE_TTL: Duration = Duration::from_secs(60);

fn cached_apps(force_refresh: bool) -> Result<Vec<AppEntry>, String> {
    static CACHE: OnceLock<Mutex<Option<(Instant, Vec<AppEntry>)>>> = OnceLock::new();
    let lock = CACHE.get_or_init(|| Mutex::new(None));
    if !force_refresh
        && let Ok(guard) = lock.lock()
        && let Some((at, entries)) = guard.as_ref()
        && at.elapsed() < APPS_CACHE_TTL
    {
        return Ok(entries.clone());
    }
    let fresh = apps()?;
    if let Ok(mut guard) = lock.lock() {
        *guard = Some((Instant::now(), fresh.clone()));
    }
    Ok(fresh)
}

fn cached_app_paths(force_refresh: bool) -> Vec<(String, String)> {
    static CACHE: OnceLock<Mutex<Option<(Instant, Vec<(String, String)>)>>> = OnceLock::new();
    let lock = CACHE.get_or_init(|| Mutex::new(None));
    if !force_refresh
        && let Ok(guard) = lock.lock()
        && let Some((at, entries)) = guard.as_ref()
        && at.elapsed() < APPS_CACHE_TTL
    {
        return entries.clone();
    }
    let fresh = app_paths();
    if let Ok(mut guard) = lock.lock() {
        *guard = Some((Instant::now(), fresh.clone()));
    }
    fresh
}

fn match_cached_app(want: &str) -> Result<Option<AppEntry>, String> {
    let entries = cached_apps(false)?;
    let names: Vec<String> = entries.iter().map(|a| a.name.clone()).collect();
    if let Some(i) = open::match_app(want, &names) {
        return Ok(Some(entries[i].clone()));
    }
    let fresh = cached_apps(true)?;
    let names: Vec<String> = fresh.iter().map(|a| a.name.clone()).collect();
    Ok(open::match_app(want, &names).map(|i| fresh[i].clone()))
}

fn match_cached_app_path(want: &str) -> Option<String> {
    let entries = cached_app_paths(false);
    let names: Vec<String> = entries.iter().map(|(n, _)| n.clone()).collect();
    if let Some(i) = open::match_app(want, &names) {
        return Some(entries[i].1.clone());
    }
    let fresh = cached_app_paths(true);
    let names: Vec<String> = fresh.iter().map(|(n, _)| n.clone()).collect();
    open::match_app(want, &names).map(|i| fresh[i].1.clone())
}

fn known_path(id: &GUID) -> Option<String> {
    // SAFETY: the returned string is freed by `take`.
    unsafe { SHGetKnownFolderPath(id, KF_FLAG_DEFAULT, None) }
        .ok()
        .map(take)
}

fn known_folder_path(key: &str) -> Option<String> {
    let id = match key {
        "" => FOLDERID_Profile,
        "Desktop" => FOLDERID_Desktop,
        "Documents" => FOLDERID_Documents,
        "Downloads" => FOLDERID_Downloads,
        "Pictures" => FOLDERID_Pictures,
        "Music" => FOLDERID_Music,
        "Videos" => FOLDERID_Videos,
        _ => return None,
    };
    known_path(&id)
}

/// ShellExecute "open" of `file` (with `params`), checked.
fn shell_open(file: &str, params: Option<&str>, activate: bool) -> Result<(), String> {
    let show: SHOW_WINDOW_CMD = if activate { SW_SHOWNORMAL } else { SW_SHOWNOACTIVATE };
    let file = HSTRING::from(file);
    let params = params.map(HSTRING::from);
    // SAFETY: valid, NUL-terminated strings that outlive the call.
    let r = unsafe {
        ShellExecuteW(
            None,
            w!("open"),
            &file,
            params.as_ref().map_or(PCWSTR::null(), |p| PCWSTR(p.as_ptr())),
            PCWSTR::null(),
            show,
        )
    };
    // ShellExecute returns a value above 32 on success.
    if r.0 as isize > 32 {
        Ok(())
    } else {
        Err(format!(
            "open_failed: Windows could not open it (code {})",
            r.0 as isize
        ))
    }
}

/// Drive: give the opened window a moment to come forward, as NSWorkspace
/// waits for the launch on macOS. Never fails: the next frame shows it.
///
/// Echo: with `app`, wait for that app itself to be in front, not just for
/// any change, and bring its window forward ourselves: Windows keeps a
/// program launched from the background (this client) behind the window in
/// front, so without this the next `type` lands in whatever that window is.
fn settle(before: HWND, app: Option<&str>) {
    settle_for(before, app, Duration::from_secs(5))
}

/// Echo: `settle` with a longer wait for big apps (Photoshop, Premiere Pro
/// and After Effects take 10-20 s to show a window on a first start; with
/// 5 s Live acted on the window still in front and opened them again).
fn settle_for(before: HWND, app: Option<&str>, limit: Duration) {
    let start = Instant::now();
    let mut last_push: Option<Instant> = None;
    while start.elapsed() < limit {
        // SAFETY: a plain read.
        let front = unsafe { GetForegroundWindow() };
        let arrived = match app {
            Some(name) => !front.0.is_null() && shows_app(front, name),
            None => front != before && !front.0.is_null(),
        };
        if arrived {
            std::thread::sleep(Duration::from_millis(120)); // let it paint (brain waits for settled frame)
            return;
        }
        if let Some(name) = app
            && last_push.is_none_or(|t| t.elapsed() > Duration::from_millis(250))
            && let Some(h) = app_window(name)
        {
            force_front(h);
            last_push = Some(Instant::now());
        }
        std::thread::sleep(Duration::from_millis(40));
    }
    if let Some(name) = app {
        eprintln!("note: {name} did not come to the front");
    }
}

/// Every window there is now, to tell a new one by.
fn window_ids() -> Vec<isize> {
    probe::raw_windows().iter().map(|w| probe::hwnd(w.hwnd).0 as isize).collect()
}

fn squash(s: &str) -> String {
    s.to_lowercase().chars().filter(|c| c.is_alphanumeric()).collect()
}

fn title_of(h: HWND) -> String {
    let mut buf = [0u16; 512];
    // SAFETY: reads the window's title into our buffer.
    let n = unsafe { GetWindowTextW(h, &mut buf) }.max(0) as usize;
    String::from_utf16_lossy(&buf[..n])
}

/// Echo: a file or folder opened in its own app: bring the window that shows it forward, known by
/// its title ("island.png - Photos") or by being new. Waiting for any change left it behind the
/// browser (2026-12-22: a picture opened behind Edge, and three steps went on finding it).
fn settle_file(old: &[isize], path: &str) {
    let p = std::path::Path::new(path);
    let want = squash(&p.file_stem().map(|s| s.to_string_lossy().into_owned()).unwrap_or_default());
    let big = p.extension().is_some_and(|x| {
        ["blend", "psd", "aep", "prproj", "ai"].iter().any(|b| x.eq_ignore_ascii_case(b))
    });
    let limit = Duration::from_secs(if big { 25 } else { 8 });
    let shows = |h: HWND| !want.is_empty() && squash(&title_of(h)).contains(&want);
    let start = Instant::now();
    let mut last_push: Option<Instant> = None;
    while start.elapsed() < limit {
        // SAFETY: a plain read.
        let front = unsafe { GetForegroundWindow() };
        // An app may not put the name in its title: a new window in front will do after a moment.
        let new_front = !front.0.is_null() && !old.contains(&(front.0 as isize));
        if !front.0.is_null() && (shows(front) || (!big && new_front && start.elapsed() > Duration::from_millis(1500))) {
            std::thread::sleep(Duration::from_millis(150));
            return;
        }
        if last_push.is_none_or(|t| t.elapsed() > Duration::from_millis(250))
            && let Some(h) = pick_best_window(shows).or_else(|| pick_best_window(|h| !old.contains(&(h.0 as isize))))
        {
            force_front(h);
            last_push = Some(Instant::now());
        }
        std::thread::sleep(Duration::from_millis(40));
    }
    eprintln!("note: the opened file did not come to the front");
}

/// Choose the best main window among visible matching windows: ignore tiny
/// Chromium/Electron helper windows (< 100x100 px when not minimized) and
/// prefer the largest non-minimized window over a minimized fallback.
fn pick_best_window(pred: impl Fn(HWND) -> bool) -> Option<HWND> {
    let mut best: Option<(bool, i64, HWND)> = None;
    for w in probe::raw_windows() {
        if !w.visible || w.cloaked || w.tool {
            continue;
        }
        let width = (w.bounds[2] - w.bounds[0]).max(0) as i64;
        let height = (w.bounds[3] - w.bounds[1]).max(0) as i64;
        if !w.iconic && (width < 100 || height < 100) {
            continue;
        }
        let h = probe::hwnd(w.hwnd);
        if !pred(h) {
            continue;
        }
        let key = (!w.iconic, width * height);
        if best.is_none_or(|(b_vis, b_area, _)| key > (b_vis, b_area)) {
            best = Some((key.0, key.1, h));
        }
    }
    best.map(|(_, _, h)| h)
}

/// Topmost visible browser window on screen (for bringing a browser forward
/// after ShellExecuteW opens a URL from a non-browser foreground).
fn browser_window() -> Option<HWND> {
    pick_best_window(|h| {
        probe::image_path(probe::owner_of(h).0).is_some_and(|exe| open::is_browser(&exe))
    })
}

/// Wait for a web link opened from a non-browser foreground to bring the
/// browser forward, proactively calling `force_front` so Windows foreground
/// lock does not trap the browser behind File Explorer.
fn settle_web(before: HWND) {
    let start = Instant::now();
    let limit = Duration::from_secs(5);
    let mut last_push: Option<Instant> = None;
    while start.elapsed() < limit {
        // SAFETY: a plain read.
        let front = unsafe { GetForegroundWindow() };
        if !front.0.is_null()
            && front != before
            && probe::image_path(probe::owner_of(front).0).is_some_and(|exe| open::is_browser(&exe))
        {
            // When we proactively pushed an already-open background browser to the front,
            // give ShellExecute's new tab slightly longer to open and start painting.
            let paint_ms = if last_push.is_some() { 250 } else { 120 };
            std::thread::sleep(Duration::from_millis(paint_ms));
            return;
        }
        if last_push.is_none_or(|t| t.elapsed() > Duration::from_millis(200))
            && let Some(h) = browser_window()
        {
            force_front(h);
            last_push = Some(Instant::now());
        }
        std::thread::sleep(Duration::from_millis(40));
    }
}

fn is_settings(h: HWND) -> bool {
    probe::image_path(probe::owner_of(h).0).is_some_and(|exe| exe.to_lowercase().ends_with("systemsettings.exe"))
}

/// Echo: bring Windows Settings to the front after opening a page of it. It is a Store app, and its
/// title is in the user's language, so it is known by its program (2026-12-21: "show me where to
/// change my display scale" opened the right page behind the browser).
fn settle_settings() {
    let start = Instant::now();
    let mut last_push: Option<Instant> = None;
    while start.elapsed() < Duration::from_secs(5) {
        // SAFETY: a plain read.
        let front = unsafe { GetForegroundWindow() };
        if !front.0.is_null() && is_settings(front) {
            std::thread::sleep(Duration::from_millis(250)); // the page paints after the window
            return;
        }
        if last_push.is_none_or(|t| t.elapsed() > Duration::from_millis(200))
            && let Some(h) = pick_best_window(is_settings)
        {
            force_front(h);
            last_push = Some(Instant::now());
        }
        std::thread::sleep(Duration::from_millis(40));
    }
}

/// The app's main visible on-screen window, if it has one yet.
fn app_window(name: &str) -> Option<HWND> {
    pick_best_window(|h| shows_app(h, name))
}

/// Echo: `window.front`: the running app's window comes forward, the one used last when it
/// has more. Nothing is started, so a task the user showed goes on in their own document.
pub fn front(name: &str) -> bool {
    // The windows come from top to bottom. Explorer also owns the desktop and the taskbar.
    let of_app = |w: &&crate::winlist::RawWindow| {
        let h = probe::hwnd(w.hwnd);
        w.visible
            && !w.cloaked
            && !w.tool
            && (w.iconic || w.bounds[2] - w.bounds[0] >= 100 && w.bounds[3] - w.bounds[1] >= 100)
            && !matches!(probe::class_name(h).as_str(), "Progman" | "WorkerW" | "Shell_TrayWnd" | "Shell_SecondaryTrayWnd")
            && shows_app(h, name)
    };
    let all = probe::raw_windows();
    let Some(w) = all.iter().filter(of_app).min_by_key(|w| w.iconic) else { return false };
    force_front(probe::hwnd(w.hwnd));
    true
}

/// Bring `h` to the front from a background process: restore it if
/// minimised, unlock foreground transition, attach both the current
/// foreground thread and the target thread, then switch and detach.
fn force_front(h: HWND) {
    // SAFETY: Win32 calls on a window handle from EnumWindows (a stale one
    // fails harmlessly); attached input queues are always detached before returning.
    unsafe {
        if IsIconic(h).as_bool() {
            let _ = ShowWindow(h, SW_RESTORE);
        }
        let _ = AllowSetForegroundWindow(ASFW_ANY);
        if SetForegroundWindow(h).as_bool() && GetForegroundWindow() == h {
            return;
        }
        let fg_thread = GetWindowThreadProcessId(GetForegroundWindow(), None);
        let target_thread = GetWindowThreadProcessId(h, None);
        let me = GetCurrentThreadId();
        let attached_fg = fg_thread != 0 && fg_thread != me && AttachThreadInput(me, fg_thread, true).as_bool();
        let attached_target = target_thread != 0
            && target_thread != me
            && target_thread != fg_thread
            && AttachThreadInput(me, target_thread, true).as_bool();
        let _ = BringWindowToTop(h);
        let _ = SetForegroundWindow(h);
        if attached_target {
            let _ = AttachThreadInput(me, target_thread, false);
        }
        if attached_fg {
            let _ = AttachThreadInput(me, fg_thread, false);
        }
    }
}

fn app_stem_matches(want: &str, stem: &str) -> bool {
    if stem.len() >= 3 && stem != "applicationframehost" && (want.contains(stem) || stem.contains(want)) {
        return true;
    }
    matches!(
        (want, stem),
        ("obsstudio" | "obs", "obs64" | "obs32")
            | ("aftereffects" | "adobeaftereffects", "afterfx")
            | ("microsoftedge" | "edge", "msedge")
            | ("microsoftpaint" | "paint", "mspaint")
            | ("microsoftword" | "word", "winword")
            | ("microsoftpowerpoint" | "powerpoint", "powerpnt")
            | ("taskmanager", "taskmgr")
            | ("windowsterminal" | "terminal", "windowsterminal" | "wt")
            | ("commandprompt", "cmd" | "windowsterminal" | "wt")
    )
}

/// Whether window `h` belongs to the app called `name`: its program's file
/// name carries the name ("chrome.exe" for "Google Chrome"), or its title is
/// the name or ends with it ("Calculator", "Notes - Notepad"). A page titled
/// "calculator" in a browser is the browser's, not Calculator.
fn shows_app(h: HWND, name: &str) -> bool {
    let squash = |s: &str| {
        s.to_lowercase()
            .chars()
            .filter(|c| c.is_alphanumeric())
            .collect::<String>()
    };
    let want = squash(name);
    if want.is_empty() {
        return true;
    }
    let exe = probe::image_path(probe::pid_of(h)).unwrap_or_default();
    let stem = std::path::Path::new(&exe)
        .file_stem()
        .map(|s| squash(&s.to_string_lossy()))
        .unwrap_or_default();
    if app_stem_matches(&want, &stem) {
        return true;
    }
    let mut buf = [0u16; 512];
    // SAFETY: reads the window's title into our buffer.
    let n = unsafe { GetWindowTextW(h, &mut buf) }.max(0) as usize;
    let title = squash(&String::from_utf16_lossy(&buf[..n]));
    !title.is_empty() && (title == want || title.ends_with(&want))
}

fn resolve_editor_exe(app: &str) -> Option<String> {
    if let Some(exe) = match_cached_app_path(app) {
        return Some(exe);
    }
    let key = app.trim().to_ascii_lowercase();
    let local = std::env::var("LOCALAPPDATA").ok();
    let prog = std::env::var("ProgramFiles").ok();
    let mut candidates: Vec<String> = Vec::new();
    if matches!(key.as_str(), "visual studio code" | "vs code" | "vscode" | "code") {
        if let Some(ref l) = local {
            candidates.push(format!("{l}\\Programs\\Microsoft VS Code\\Code.exe"));
        }
        if let Some(ref p) = prog {
            candidates.push(format!("{p}\\Microsoft VS Code\\Code.exe"));
        }
    } else if key == "cursor" {
        if let Some(ref l) = local {
            candidates.push(format!("{l}\\Programs\\cursor\\Cursor.exe"));
        }
    } else if key == "windsurf" {
        if let Some(ref l) = local {
            candidates.push(format!("{l}\\Programs\\Windsurf\\Windsurf.exe"));
        }
    }
    candidates
        .into_iter()
        .find(|p| std::fs::metadata(p).is_ok_and(|m| m.is_file()))
}

pub fn open(req: &OpenRequest) -> Result<OpenResult, String> {
    // SAFETY: a plain read.
    let before = unsafe { GetForegroundWindow() };
    let done = |kind: &'static str, opened_app: Option<String>| {
        if req.activate {
            settle(before, opened_app.as_deref());
        }
        Ok(OpenResult { kind, opened_app })
    };
    // Echo: a new tab in the browser already in front brings no new window
    // forward: waiting for one would always take the full 4 s.
    let tab_done = |kind: &'static str| {
        if req.activate {
            std::thread::sleep(Duration::from_millis(150));
        }
        Ok(OpenResult { kind, opened_app: None })
    };
    let link = open::link_url(&req.name).map_err(str::to_string)?;
    // Private mode: only the bound app, and a link only inside it when it is a browser.
    if let (Some(target), Some(target_name)) = (req.target, req.target_name.as_deref()) {
        if let Some(url) = link {
            let exe = probe::image_path(target.pid).ok_or("off_target_app")?;
            // Echo: only a web link opens inside a bound browser (a mail or
            // Settings link would hand off to another app).
            if !is_web(&url) || !open::is_browser(&exe) {
                return Err("off_target_app".into());
            }
            shell_open(&exe, Some(&url), req.activate)?;
            return done("url", None);
        }
        // The session already checked the name is the target's.
        if req.activate {
            super::bring_to_front(target, target_name)?;
        }
        return Ok(OpenResult {
            kind: "app",
            opened_app: req.activate.then(|| target_name.to_string()),
        });
    }
    if let Some(url) = link {
        let kind = if url.get(..7).is_some_and(|s| s.eq_ignore_ascii_case("mailto:")) { "draft" } else { "url" };
        return if open_link(&url, before, req.activate)? {
            tab_done(kind)
        } else if is_web(&url) && req.activate {
            settle_web(before);
            Ok(OpenResult { kind, opened_app: None })
        } else if req.activate && url.starts_with("ms-settings:") {
            settle_settings();
            Ok(OpenResult { kind, opened_app: None })
        } else {
            done(kind, None)
        };
    }
    let home = known_path(&FOLDERID_Profile).unwrap_or_default();
    // Echo: a file, by itself (its default app) or "<file> in <app>" (an App
    // Paths app such as Photoshop, started with the file). Documents and
    // media only: open never runs a program, script or shortcut this way.
    let file_path = |spec: &str| -> Option<String> {
        open::folder_path(spec, &home).or_else(|| {
            let (key, rest) = open::known_subfolder(spec)?;
            Some(format!("{}\\{rest}", known_folder_path(key)?))
        })
    };
    if let Some((file, app)) = open::file_in_app(&req.name) {
        let path = file_path(file).ok_or(open::NOT_FOUND)?;
        if !std::fs::metadata(&path).is_ok_and(|m| m.is_file()) {
            return Err(open::NOT_FOUND.into());
        }
        let exe = match_cached_app_path(app).ok_or(open::NOT_FOUND)?;
        shell_open(&exe, Some(&format!("\"{path}\"")), req.activate)?;
        let stem = std::path::Path::new(&exe).file_stem().map(|s| s.to_string_lossy().into_owned());
        if req.activate {
            settle_for(before, stem.as_deref(), Duration::from_secs(25));
        }
        return Ok(OpenResult { kind: "app", opened_app: if req.activate { stem } else { None } });
    }
    if let Some((dir_spec, app)) = open::folder_in_app(&req.name) {
        let path = open::folder_path(dir_spec, &home)
            .or_else(|| open::known_folder(dir_spec).and_then(known_folder_path))
            .or_else(|| {
                let (key, rest) = open::known_subfolder(dir_spec)?;
                Some(format!("{}\\{rest}", known_folder_path(key)?))
            })
            .ok_or(open::NOT_FOUND)?;
        if !std::fs::metadata(&path).is_ok_and(|m| m.is_dir()) {
            return Err(open::NOT_FOUND.into());
        }
        let exe = resolve_editor_exe(app).ok_or(open::NOT_FOUND)?;
        shell_open(&exe, Some(&format!("\"{path}\"")), req.activate)?;
        let stem = std::path::Path::new(&exe).file_stem().map(|s| s.to_string_lossy().into_owned());
        if req.activate {
            settle_for(before, stem.as_deref(), Duration::from_secs(15));
        }
        return Ok(OpenResult { kind: "app", opened_app: if req.activate { stem } else { None } });
    }
    if open::is_document(&req.name)
        && let Some(path) = file_path(&req.name)
    {
        if !std::fs::metadata(&path).is_ok_and(|m| m.is_file()) {
            return Err(open::NOT_FOUND.into());
        }
        let old = window_ids();
        shell_open(&path, None, req.activate)?;
        if req.activate {
            settle_file(&old, &path);
        }
        return Ok(OpenResult { kind: "app", opened_app: None });
    }
    let folder = open::folder_path(&req.name, &home)
        .or_else(|| open::known_folder(&req.name).and_then(known_folder_path))
        .or_else(|| {
            // Echo: "Documents\\Echo Tests" without the user's name.
            let (key, rest) = open::known_subfolder(&req.name)?;
            Some(format!("{}\\{rest}", known_folder_path(key)?))
        });
    if let Some(path) = folder {
        if !std::fs::metadata(&path).is_ok_and(|m| m.is_dir()) {
            return Err(open::NOT_FOUND.into());
        }
        // Explorer with the folder as its argument: never the folder's own handler.
        let old = window_ids();
        shell_open("explorer.exe", Some(&format!("\"{path}\"")), req.activate)?;
        if req.activate {
            settle_file(&old, path.trim_end_matches('\\'));
        }
        return Ok(OpenResult { kind: "folder", opened_app: None });
    }
    // Never launch a second empty browser window if the requested browser is already running:
    // focus its existing visible window instead (prevents "open a new tab in my Edge window"
    // from spawning an extra Edge window!).
    let low_name = req.name.trim().to_ascii_lowercase();
    let is_browser_req = matches!(
        low_name.as_str(),
        "edge" | "microsoft edge" | "msedge"
            | "chrome" | "google chrome"
            | "firefox" | "mozilla firefox"
            | "brave" | "brave browser"
            | "opera" | "vivaldi" | "arc"
    );
    if is_browser_req && let Some(existing) = app_window(&req.name) {
        if req.activate {
            force_front(existing);
            std::thread::sleep(Duration::from_millis(80));
        }
        return Ok(OpenResult {
            kind: "app",
            opened_app: req.activate.then(|| req.name.clone()),
        });
    }
    if let Some(app) = match_cached_app(&req.name)? {
        shell_open(&format!("shell:AppsFolder\\{}", app.id), None, req.activate)?;
        return done("app", req.activate.then_some(app.name));
    }
    // Echo: an app that only App Paths knows (Photoshop, Premiere Pro, After
    // Effects 2026), started by its program file.
    if let Some(path) = match_cached_app_path(&req.name) {
        shell_open(&path, None, req.activate)?;
        let stem = std::path::Path::new(&path).file_stem().map(|s| s.to_string_lossy().into_owned());
        // Big apps show a splash first: wait for the program itself.
        if req.activate {
            settle_for(before, stem.as_deref(), Duration::from_secs(25));
        }
        return Ok(OpenResult { kind: "app", opened_app: if req.activate { stem } else { None } });
    }
    // Echo: an app with no Start entry, only a shortcut on the desktop or the
    // taskbar ("Blender 5.2.lnk" from a zip install), before guessing a website
    // (2026-12-21: "open Blender" went to blender.com, a kitchen-blender site).
    if let Some(lnk) = shortcut_for(&req.name) {
        shell_open(&lnk, None, req.activate)?;
        let stem = open::shortcut_app_name(
            &std::path::Path::new(&lnk).file_stem().map(|s| s.to_string_lossy().into_owned()).unwrap_or_default(),
        );
        if req.activate {
            settle_for(before, Some(stem.as_str()), Duration::from_secs(25));
        }
        return Ok(OpenResult { kind: "app", opened_app: if req.activate { Some(stem) } else { None } });
    }
    if let Some(url) = open::website_fallback(&req.name) {
        return if open_link(&url, before, req.activate)? {
            tab_done("url")
        } else if req.activate {
            settle_web(before);
            Ok(OpenResult { kind: "url", opened_app: None })
        } else {
            done("url", None)
        };
    }
    Err(open::NOT_FOUND.into())
}

/// Echo: a .lnk on the user's or the public desktop, or pinned to the taskbar,
/// whose name (without a trailing version or year) is the requested app.
fn shortcut_for(name: &str) -> Option<String> {
    let want = open::shortcut_app_name(name).to_lowercase();
    if want.len() < 2 {
        return None;
    }
    let mut dirs: Vec<String> = [&FOLDERID_Desktop, &FOLDERID_PublicDesktop].iter().filter_map(|id| known_path(id)).collect();
    if let Ok(appdata) = std::env::var("APPDATA") {
        dirs.push(format!("{appdata}\\Microsoft\\Internet Explorer\\Quick Launch\\User Pinned\\TaskBar"));
    }
    for dir in dirs {
        let Ok(rd) = std::fs::read_dir(&dir) else { continue };
        for e in rd.flatten() {
            let p = e.path();
            if !p.extension().is_some_and(|x| x.eq_ignore_ascii_case("lnk")) {
                continue;
            }
            let stem = p.file_stem().map(|s| s.to_string_lossy().into_owned()).unwrap_or_default();
            if open::shortcut_app_name(&stem).to_lowercase() == want {
                return Some(p.to_string_lossy().into_owned());
            }
        }
    }
    None
}

/// Echo: an http(s) link, the only kind a browser in front opens as a tab
/// (link_url lowercases nothing else, so compare the scheme without case).
fn is_web(url: &str) -> bool {
    let lower = url.get(..8).unwrap_or(url).to_ascii_lowercase();
    lower.starts_with("http://") || lower.starts_with("https://")
}

/// Echo (added on top of macOS, which opens links in the default browser):
/// a web link opens in the browser that is in front, as a new tab, so "open
/// Chrome, go to YouTube" lands in Chrome even when Edge is the default; a
/// mail link and any other front app use the default handler.
/// True when it went to the browser in front (a new tab there).
fn open_link(url: &str, front: HWND, activate: bool) -> Result<bool, String> {
    if is_web(url)
        && !front.0.is_null()
        && let Some(exe) = probe::image_path(probe::owner_of(front).0)
        && open::is_browser(&exe)
    {
        // link_url allows no spaces or quotes: the URL is one argument.
        return shell_open(&exe, Some(url), activate).map(|_| true);
    }
    shell_open(url, None, activate).map(|_| false)
}

#[cfg(test)]
mod tests {
    #[test]
    fn app_stem_matches_known_windows_aliases() {
        assert!(super::app_stem_matches("obsstudio", "obs64"));
        assert!(super::app_stem_matches("obs", "obs64"));
        assert!(super::app_stem_matches("aftereffects", "afterfx"));
        assert!(super::app_stem_matches("microsoftedge", "msedge"));
        assert!(super::app_stem_matches("edge", "msedge"));
        assert!(super::app_stem_matches("paint", "mspaint"));
        assert!(super::app_stem_matches("word", "winword"));
        assert!(super::app_stem_matches("visualstudiocode", "code"));
        assert!(!super::app_stem_matches("obsstudio", "notepad"));
        assert!(!super::app_stem_matches("calculator", "applicationframehost"));
    }

    /// Reads the real App Paths (no launch). Run with --ignored on Windows.
    #[test]
    #[ignore]
    fn app_paths_list_adobe_apps() {
        let found = super::app_paths();
        for (n, p) in found.iter().filter(|(_, p)| p.contains("Adobe")) {
            eprintln!("{n} -> {p}");
        }
        let names: Vec<String> = found.iter().map(|(n, _)| n.clone()).collect();
        for want in ["Photoshop", "Adobe Photoshop 2026", "Premiere Pro", "After Effects"] {
            let i = freefall_client_core::open::match_app(want, &names).expect(want);
            eprintln!("{want} => {}", found[i].1);
        }
    }

    /// Reads the real Apps list (no launch). Run with --ignored on Windows.
    #[test]
    #[ignore]
    fn the_apps_list_resolves_common_names() {
        crate::win::init().unwrap();
        let apps = super::apps().unwrap();
        assert!(apps.len() > 10, "{} apps", apps.len());
        let names: Vec<String> = apps.iter().map(|a| a.name.clone()).collect();
        for want in [
            "chrome",
            "notepad",
            "spotify",
            "edge",
            "file explorer",
            "settings",
            "youtube.com",
        ] {
            let hit = freefall_client_core::open::match_app(want, &names).map(|i| (&apps[i].name, &apps[i].id));
            println!("{want:>14} -> {hit:?}");
        }
    }
}
