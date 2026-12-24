//! Echo: `open "Name"` for the Rust clients, the rules of the macOS client's
//! OpenTarget.swift and Executor.open:
//!
//! - a link: http, https or mailto only (any other scheme is refused and
//!   never falls through to an app lookup); 200 characters at most, no
//!   credentials, a host, no control characters; mailto drafts only an
//!   address with an optional subject and body (never sends);
//! - a folder: a well-known name ("downloads", "desktop") or an absolute
//!   path to an existing folder (never a file or a program);
//! - an app: by name among the apps the system lists (on Windows, the Start
//!   menu's apps, Store apps included).
//!
//! Added for Windows on top of macOS: a bare web address ("youtube.com")
//! that names no app opens as https, and a drive path ("C:\Users") is a
//! path, never a URL scheme. Pure: the OS lookups are injected.

use crate::privacy::TargetBinding;

/// What `open` was asked for, as the backend gets it.
#[derive(Debug, Clone, PartialEq)]
pub struct OpenRequest {
    pub name: String,
    /// Drive: bring it forward. Background: open without taking focus.
    pub activate: bool,
    /// Private mode: the bound app (only it opens; a link only in it, when
    /// it is a browser; never a folder).
    pub target: Option<TargetBinding>,
    pub target_name: Option<String>,
}

/// What the backend opened: `observed.open` ("app", "folder", "url",
/// "draft") and, in Drive, the opened app's display name.
#[derive(Debug, Clone, PartialEq)]
pub struct OpenResult {
    pub kind: &'static str,
    pub opened_app: Option<String>,
}

pub const SCHEME_REFUSED: &str = "open_scheme_refused";
pub const INVALID_URL: &str = "open_invalid_url";
pub const NOT_FOUND: &str = "open_not_found";

/// `Ok(Some(url))` for a link to open, `Ok(None)` when `name` is no link
/// (an app or folder name, or a drive path), `Err` for a refused one.
pub fn link_url(name: &str) -> Result<Option<String>, &'static str> {
    let text = name.trim();
    let b = text.as_bytes();
    // A drive path (C:\ or C:/) is a path on Windows, not the scheme "c".
    if b.len() >= 3 && b[0].is_ascii_alphabetic() && b[1] == b':' && (b[2] == b'\\' || b[2] == b'/') {
        return Ok(None);
    }
    let Some(colon) = text.find(':') else { return Ok(None) };
    let scheme = &text[..colon];
    let scheme_ok = scheme.chars().next().is_some_and(|c| c.is_ascii_alphabetic())
        && scheme.chars().all(|c| c.is_ascii_alphanumeric() || "+.-".contains(c));
    if !scheme_ok {
        return Ok(None);
    }
    let scheme = scheme.to_ascii_lowercase();
    if scheme == "ms-settings" {
        // Echo: a Settings page by name only (see brain lines `settings_page`).
        let page = &text[colon + 1..];
        let ok = (1..=60).contains(&page.len()) && page.bytes().all(|c| c.is_ascii_alphanumeric() || c == b'-');
        return if ok { Ok(Some(format!("ms-settings:{page}"))) } else { Err(SCHEME_REFUSED) };
    }
    if !["http", "https", "mailto"].contains(&scheme.as_str()) {
        return Err(SCHEME_REFUSED);
    }
    if text.chars().count() > 200 || text.contains('\\') || !url_chars(text) || !decodes_clean(text) {
        return Err(INVALID_URL);
    }
    let rest = &text[colon + 1..];
    if scheme == "mailto" {
        if rest.contains('#') {
            return Err(INVALID_URL);
        }
        let (addr, query) = rest.split_once('?').unwrap_or((rest, ""));
        let Some((user, host)) = addr.split_once('@') else {
            return Err(INVALID_URL);
        };
        let user_ok = !user.is_empty() && !user.chars().any(|c| "@/:,;?&%".contains(c));
        let host_ok = !host.is_empty()
            && host
                .chars()
                .all(|c| c.is_alphanumeric() || c == '_' || c == '.' || c == '-');
        let query_ok = query.is_empty()
            || query.split('&').all(|item| {
                item.split_once('=')
                    .is_some_and(|(k, _)| ["subject", "body"].contains(&k.to_ascii_lowercase().as_str()))
            });
        if !(user_ok && host_ok && query_ok) {
            return Err(INVALID_URL);
        }
        return Ok(Some(text.to_string()));
    }
    let Some(after) = rest.strip_prefix("//") else {
        return Err(INVALID_URL);
    };
    let authority = after.split(['/', '?', '#']).next().unwrap_or_default();
    if authority.contains('@') {
        return Err(INVALID_URL); // credentials in a link are never opened
    }
    let (host, port) = match authority.rsplit_once(':') {
        Some((h, p)) if !h.ends_with(']') || authority.starts_with('[') => (h, Some(p)),
        _ => (authority, None),
    };
    if host.is_empty() || host.contains('%') {
        return Err(INVALID_URL);
    }
    if let Some(p) = port
        && !p.parse::<u32>().is_ok_and(|p| (1..=65535).contains(&p))
    {
        return Err(INVALID_URL);
    }
    Ok(Some(text.to_string()))
}

/// Characters a URL may hold unencoded (no spaces, quotes or brackets).
fn url_chars(s: &str) -> bool {
    s.chars().all(|c| c.is_ascii_graphic() && !"\"<>^`{|}".contains(c))
}

/// Percent escapes are well formed and decode to no control character.
fn decodes_clean(s: &str) -> bool {
    let b = s.as_bytes();
    let mut i = 0;
    while i < b.len() {
        if b[i] == b'%' {
            let Some(hex) = s.get(i + 1..i + 3) else { return false };
            let Ok(v) = u8::from_str_radix(hex, 16) else {
                return false;
            };
            if v < 0x20 || v == 0x7f {
                return false;
            }
            i += 3;
        } else {
            i += 1;
        }
    }
    true
}

/// A bare web address ("youtube.com", "en.wikipedia.org/wiki/Cat") as an
/// https link, for a name that is no app. None for anything else.
pub fn bare_web_address(name: &str) -> Option<String> {
    let text = name.trim();
    let (host, path) = text.split_once('/').map_or((text, ""), |(h, p)| (h, p));
    let labels: Vec<&str> = host.split('.').collect();
    let tld = labels.last()?;
    let ok = labels.len() >= 2
        && labels
            .iter()
            .all(|l| !l.is_empty() && l.chars().all(|c| c.is_ascii_alphanumeric() || c == '-'))
        && tld.len() >= 2
        && tld.chars().all(|c| c.is_ascii_alphabetic());
    if !ok {
        return None;
    }
    let url = if path.is_empty() {
        format!("https://{}", host.to_ascii_lowercase())
    } else {
        format!("https://{}/{path}", host.to_ascii_lowercase())
    };
    link_url(&url).ok().flatten()
}

/// Well-known website names when the user says `open "Gmail"` or `open "YouTube"`
/// and no installed desktop app with that name exists.
pub fn known_website(name: &str) -> Option<&'static str> {
    let key = norm(name);
    Some(match key.as_str() {
        "gmail" | "google mail" => "https://mail.google.com",
        "youtube" => "https://www.youtube.com",
        "netflix" => "https://www.netflix.com",
        "chatgpt" => "https://chatgpt.com",
        "claude" => "https://claude.ai",
        "github" => "https://github.com",
        "reddit" => "https://www.reddit.com",
        "wikipedia" | "wiki" => "https://en.wikipedia.org",
        "google" => "https://www.google.com",
        "google drive" | "drive" => "https://drive.google.com",
        "google docs" | "docs" => "https://docs.google.com",
        "google sheets" | "sheets" => "https://docs.google.com/spreadsheets",
        "google slides" | "slides" => "https://docs.google.com/presentation",
        "google maps" | "maps" => "https://www.google.com/maps",
        "google calendar" | "calendar" => "https://calendar.google.com",
        "amazon" => "https://www.amazon.com",
        "linkedin" => "https://www.linkedin.com",
        "twitter" | "x" => "https://x.com",
        "excalidraw" => "https://excalidraw.com",
        "notion" => "https://www.notion.so",
        "figma" => "https://www.figma.com",
        "linear" => "https://linear.app",
        "slack" => "https://app.slack.com",
        "discord" => "https://discord.com/app",
        "spotify" => "https://open.spotify.com",
        "whatsapp" => "https://web.whatsapp.com",
        "twitch" => "https://www.twitch.tv",
        "instagram" => "https://www.instagram.com",
        "facebook" => "https://www.facebook.com",
        "outlook" | "hotmail" => "https://outlook.live.com",
        "vercel" => "https://vercel.com",
        "huggingface" | "hugging face" => "https://huggingface.co",
        _ => return None,
    })
}

/// System/OS names that must NEVER fall back to `https://<name>.com` when not found.
const NON_WEBSITE_NAMES: [&str; 26] = [
    "settings", "explorer", "terminal", "cmd", "powershell", "control", "taskmgr",
    "regedit", "notepad", "calc", "calculator", "paint", "photos", "camera", "clock",
    "store", "mail", "files", "folder", "desktop", "documents", "downloads", "pictures",
    "music", "videos", "recycle",
];

/// Echo: programs people install. Not found means not installed, and their
/// name with .com is often someone else's site (2026-12-21: 19 tabs of a
/// kitchen-blender site), so the user is told instead.
const DESKTOP_APPS: [&str; 34] = [
    "blender", "gimp", "krita", "inkscape", "audacity", "handbrake", "obs", "vlc", "photoshop", "illustrator",
    "indesign", "lightroom", "premiere", "aftereffects", "capcut", "davinci", "resolve", "filmora", "unity", "unreal",
    "godot", "autocad", "solidworks", "sketchup", "freecad", "word", "excel", "powerpoint", "onenote", "vscode",
    "cursor", "steam", "qbittorrent", "7zip",
];

/// Fallback URL when `name` is not an installed app or folder:
/// 1) bare domain ("youtube.com"),
/// 2) curated known website ("Gmail" -> "https://mail.google.com"),
/// 3) single clean alphanumeric word ("Pinterest" -> "https://pinterest.com").
/// Echo: a shortcut's app name without a trailing version or year:
/// "Blender 5.2" -> "Blender", "Adobe Photoshop 2026" -> "Adobe Photoshop".
pub fn shortcut_app_name(stem: &str) -> String {
    let mut words: Vec<&str> = stem.split_whitespace().collect();
    while words.len() > 1
        && words.last().is_some_and(|w| {
            let w = w.trim_start_matches(['v', 'V']).trim_matches(['(', ')']);
            !w.is_empty() && w.chars().all(|c| c.is_ascii_digit() || c == '.')
        })
    {
        words.pop();
    }
    words.join(" ")
}

pub fn website_fallback(name: &str) -> Option<String> {
    if let Some(url) = bare_web_address(name) {
        return Some(url);
    }
    if let Some(url) = known_website(name) {
        return Some(url.to_string());
    }
    let clean = name.trim();
    if !(2..=30).contains(&clean.len()) || clean.starts_with('-') || clean.ends_with('-') {
        return None;
    }
    if !clean.chars().all(|c| c.is_ascii_alphanumeric() || c == '-') {
        return None;
    }
    let low = clean.to_ascii_lowercase();
    if NON_WEBSITE_NAMES.contains(&low.as_str()) || DESKTOP_APPS.contains(&low.as_str()) {
        return None;
    }
    link_url(&format!("https://{low}.com")).ok().flatten()
}

/// A well-known folder by its spoken name: the Windows known-folder name
/// ("Desktop", "Downloads"); "" is the home folder.
pub fn known_folder(name: &str) -> Option<&'static str> {
    Some(match name.trim().to_lowercase().as_str() {
        "home" | "home folder" | "my files" => "",
        "desktop" => "Desktop",
        "documents" | "my documents" => "Documents",
        "downloads" => "Downloads",
        "pictures" | "photos folder" => "Pictures",
        "music" => "Music",
        "movies" | "videos" => "Videos",
        _ => return None,
    })
}

/// Echo: a folder under a well-known one, as Live says it without knowing
/// the user's name: "Documents\\Echo Tests" or "Desktop/Work". Returns the
/// known-folder key and the rest as a Windows relative path. None for
/// anything else, and for a path that climbs out (`..`) or names a drive.
pub fn known_subfolder(name: &str) -> Option<(&'static str, String)> {
    let n = name.trim();
    let cut = n.find(['\\', '/'])?;
    let key = known_folder(&n[..cut])?;
    let rest: Vec<&str> = n[cut + 1..].split(['\\', '/']).filter(|p| !p.is_empty()).collect();
    if rest.is_empty() || rest.iter().any(|p| p.trim() == ".." || p.trim() == "." || p.contains(':') || p.contains('\0')) {
        return None;
    }
    Some((key, rest.join("\\")))
}

/// Echo: file types `open` may hand to an app: documents, media and project
/// files. Never programs, scripts, shortcuts or installers (those would run
/// code instead of opening a file).
const DOCUMENT_EXTS: [&str; 52] = [
    "png", "jpg", "jpeg", "gif", "bmp", "tif", "tiff", "webp", "heic", "svg", "psd", "psb", "ai", "raw", "dng", "cr2",
    "nef", "mp4", "mov", "mkv", "avi", "webm", "m4v", "mp3", "wav", "flac", "m4a", "aac", "ogg", "prproj", "aep",
    "blend", "obj", "fbx", "glb", "txt", "md", "pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "csv", "json",
    "rtf", "odt", "ods", "srt", "zip", "log",
];

pub fn is_document(path: &str) -> bool {
    let file = path.rsplit(['\\', '/']).next().unwrap_or(path);
    match file.rsplit_once('.') {
        Some((stem, ext)) if !stem.is_empty() => DOCUMENT_EXTS.contains(&ext.to_ascii_lowercase().as_str()),
        _ => false,
    }
}

/// Echo: `open "Documents\\a\\photo.png in Photoshop"`: the file part and the
/// app name, split at the last " in " whose left side names a document.
/// None when there is no such split (a plain file, app or folder name).
pub fn file_in_app(name: &str) -> Option<(&str, &str)> {
    let n = name.trim();
    let lower = n.to_ascii_lowercase();
    let i = lower.rfind(" in ")?;
    let (file, app) = (n[..i].trim(), n[i + 4..].trim());
    (is_document(file) && !app.is_empty()).then_some((file, app))
}

/// Code editors that safely accept an existing folder path as a single CLI argument.
const FOLDER_EDITOR_APPS: [&str; 6] = [
    "visual studio code",
    "vs code",
    "vscode",
    "code",
    "cursor",
    "windsurf",
];

/// Echo: `open "Documents\\project in Visual Studio Code"`: split into (folder, app)
/// when the right side names a known code editor and the left side is a folder path.
pub fn folder_in_app(name: &str) -> Option<(&str, &str)> {
    let n = name.trim();
    let lower = n.to_ascii_lowercase();
    let i = lower.rfind(" in ")?;
    let (folder, app) = (n[..i].trim(), n[i + 4..].trim());
    if folder.is_empty() || !FOLDER_EDITOR_APPS.contains(&norm(app).as_str()) {
        return None;
    }
    if known_folder(folder).is_some()
        || known_subfolder(folder).is_some()
        || folder_path(folder, "C:\\Users\\x").is_some()
    {
        Some((folder, app))
    } else {
        None
    }
}

/// Echo: names an app registered under App Paths (not in the Start menu,
/// as Adobe's 2026 apps) answers to: the program's file name ("Photoshop",
/// "AfterFX") and its install folder ("Adobe Photoshop 2026", "Adobe After
/// Effects 2026"), skipping generic folders such as "Support Files".
pub fn app_path_names(exe_path: &str) -> Vec<String> {
    let parts: Vec<&str> = exe_path.split(['\\', '/']).filter(|p| !p.is_empty()).collect();
    let Some(file) = parts.last() else { return vec![] };
    let Some(stem) = file.strip_suffix(".exe").or_else(|| file.strip_suffix(".EXE")) else { return vec![] };
    let mut out = vec![stem.to_string()];
    const GENERIC: [&str; 9] = ["support files", "bin", "x64", "64bit", "app", "program files", "program files (x86)", "windows", "system32"];
    for dir in parts[..parts.len() - 1].iter().rev() {
        let d = dir.to_lowercase();
        if d.ends_with(':') || GENERIC.contains(&d.as_str()) || VENDORS.iter().any(|v| v.trim() == d) {
            continue;
        }
        if d != stem.to_lowercase() {
            out.push(dir.to_string());
        }
        break;
    }
    out
}

/// An absolute folder path as written: a drive path or one under the home
/// folder (`~`, `~\x`, `~/x`). None for anything else (relative names are
/// apps or known folders).
pub fn folder_path(name: &str, home: &str) -> Option<String> {
    let n = name.trim();
    if n.contains('\0') {
        return None;
    }
    let b = n.as_bytes();
    if b.len() >= 3 && b[0].is_ascii_alphabetic() && b[1] == b':' && (b[2] == b'\\' || b[2] == b'/') {
        return Some(n.replace('/', "\\"));
    }
    if n == "~" {
        return Some(home.to_string());
    }
    n.strip_prefix("~\\")
        .or_else(|| n.strip_prefix("~/"))
        .map(|rest| format!("{home}\\{}", rest.replace('/', "\\")))
}

fn norm(s: &str) -> String {
    let s = s.trim().to_lowercase();
    let s = s.strip_suffix(".exe").or_else(|| s.strip_suffix(".app")).unwrap_or(&s);
    s.split_whitespace().collect::<Vec<_>>().join(" ")
}

const VENDORS: [&str; 6] = ["google ", "microsoft ", "ms ", "mozilla ", "adobe ", "apple "];

fn canonical_app_alias(want: &str) -> &str {
    match want {
        "mspaint" | "ms paint" | "microsoft paint" => "paint",
        "calc" => "calculator",
        "snipping" | "snip" => "snipping tool",
        _ => want,
    }
}

/// The app among `apps` (display names) that `name` means: an exact name,
/// then the name without its vendor ("chrome" is "Google Chrome", "edge"
/// is "Microsoft Edge", and "Microsoft Paint" / "MS Paint" is "Paint"), then
/// the shortest app whose words include every word of `name` ("explorer" is
/// "File Explorer"). None when nothing fits.
pub fn match_app(name: &str, apps: &[String]) -> Option<usize> {
    let raw_want = norm(name);
    if raw_want.is_empty() {
        return None;
    }
    let aliased = canonical_app_alias(&raw_want);
    let stripped_want = VENDORS
        .iter()
        .find_map(|v| aliased.strip_prefix(v))
        .unwrap_or(aliased);
    let names: Vec<String> = apps.iter().map(|a| norm(a)).collect();
    for want in [raw_want.as_str(), aliased, stripped_want] {
        if let Some(i) = names.iter().position(|n| n == want) {
            return Some(i);
        }
        if let Some(i) = names
            .iter()
            .position(|n| VENDORS.iter().any(|v| n.strip_prefix(v) == Some(want)))
        {
            return Some(i);
        }
    }
    let words: Vec<&str> = stripped_want.split(' ').collect();
    names
        .iter()
        .enumerate()
        .filter(|(_, n)| {
            let have: Vec<&str> = n.split(' ').collect();
            words.iter().all(|w| have.contains(w))
        })
        .min_by_key(|(_, n)| n.len())
        .map(|(i, _)| i)
}

/// Is `exe` (a file name or path) a web browser a link may open in?
pub fn is_browser(exe: &str) -> bool {
    let file = exe.rsplit(['\\', '/']).next().unwrap_or(exe).to_lowercase();
    [
        "chrome.exe",
        "msedge.exe",
        "firefox.exe",
        "brave.exe",
        "opera.exe",
        "vivaldi.exe",
        "arc.exe",
    ]
    .contains(&file.as_str())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn documents_and_file_in_app() {
        assert!(is_document("Documents\\x\\echo_photo.png"));
        assert!(is_document("C:\\a\\Clip.MP4"));
        assert!(!is_document("Documents\\x\\setup.exe"));
        assert!(!is_document("Documents\\run.ps1"));
        assert!(!is_document("Documents\\a.png.lnk"));
        assert!(!is_document("Documents\\.png"));
        assert!(!is_document("Photoshop"));
        assert_eq!(
            file_in_app("Documents\\Echo Skydive Tests\\echo_photo.png in Adobe Photoshop 2026"),
            Some(("Documents\\Echo Skydive Tests\\echo_photo.png", "Adobe Photoshop 2026"))
        );
        assert_eq!(file_in_app("Documents\\Plans in May\\a.txt in Notepad++"), Some(("Documents\\Plans in May\\a.txt", "Notepad++")));
        assert_eq!(file_in_app("Documents\\a.exe in Photoshop"), None);
        assert_eq!(file_in_app("Sign in to Teams"), None);
        assert_eq!(file_in_app("Documents\\a.png in "), None);
    }

    #[test]
    fn folder_in_editor_app() {
        assert_eq!(
            folder_in_app("Documents\\Echo Skydive Tests\\vscode_fib_run in Visual Studio Code"),
            Some(("Documents\\Echo Skydive Tests\\vscode_fib_run", "Visual Studio Code"))
        );
        assert_eq!(folder_in_app("Desktop in VS Code"), Some(("Desktop", "VS Code")));
        assert_eq!(folder_in_app("Documents\\proj in Cursor"), Some(("Documents\\proj", "Cursor")));
        assert_eq!(folder_in_app("Documents\\proj in Photoshop"), None);
        assert_eq!(folder_in_app("Documents\\..\\evil in Visual Studio Code"), None);
        assert_eq!(folder_in_app("Visual Studio Code"), None);
    }

    #[test]
    fn known_subfolders_and_app_path_names() {
        assert_eq!(known_subfolder("Documents\\Echo Tests\\a"), Some(("Documents", "Echo Tests\\a".into())));
        assert_eq!(known_subfolder("desktop/Work/"), Some(("Desktop", "Work".into())));
        assert_eq!(known_subfolder("Documents"), None);
        assert_eq!(known_subfolder("Documents\\..\\x"), None);
        assert_eq!(known_subfolder("Documents\\C:\\x"), None);
        assert_eq!(known_subfolder("Notes\\x"), None);
        assert_eq!(
            app_path_names(r"C:\Program Files\Adobe\Adobe Photoshop 2026\Photoshop.exe"),
            ["Photoshop", "Adobe Photoshop 2026"]
        );
        assert_eq!(
            app_path_names(r"C:\Program Files\Adobe\Adobe After Effects 2026\Support Files\AfterFX.exe"),
            ["AfterFX", "Adobe After Effects 2026"]
        );
        let names = ["Adobe Premiere Pro".to_string(), "Adobe Premiere Pro 2026".to_string()];
        assert_eq!(match_app("Premiere Pro", &names), Some(0));
        assert_eq!(match_app("Adobe Premiere Pro 2026", &names), Some(1));
        let ae = app_path_names(r"C:\Program Files\Adobe\Adobe After Effects 2026\Support Files\AfterFX.exe");
        assert_eq!(match_app("After Effects", &ae), Some(1));
        let win_apps = ["Paint".to_string(), "Calculator".to_string(), "Notepad".to_string()];
        assert_eq!(match_app("MS Paint", &win_apps), Some(0));
        assert_eq!(match_app("Microsoft Paint", &win_apps), Some(0));
        assert_eq!(match_app("mspaint", &win_apps), Some(0));
        assert_eq!(match_app("calc", &win_apps), Some(1));
    }

    #[test]
    fn links_follow_the_macos_rules() {
        assert_eq!(
            link_url("https://youtube.com").unwrap().as_deref(),
            Some("https://youtube.com")
        );
        assert_eq!(
            link_url(" https://www.youtube.com/results?search_query=cat ")
                .unwrap()
                .as_deref(),
            Some("https://www.youtube.com/results?search_query=cat")
        );
        assert!(link_url("http://localhost:8080/x").unwrap().is_some());
        assert_eq!(link_url("file:///C:/Windows"), Err(SCHEME_REFUSED));
        assert_eq!(link_url("javascript:alert(1)"), Err(SCHEME_REFUSED));
        // Echo: a Settings page by name opens; anything more is refused.
        assert_eq!(link_url("ms-settings:privacy").unwrap().as_deref(), Some("ms-settings:privacy"));
        assert_eq!(link_url("ms-settings:display?x=1"), Err(SCHEME_REFUSED));
        assert_eq!(link_url("ms-settings:"), Err(SCHEME_REFUSED));
        assert_eq!(link_url("https://user:pw@example.com"), Err(INVALID_URL));
        assert_eq!(link_url("https://exa mple.com"), Err(INVALID_URL));
        assert_eq!(link_url("https://example.com/%0a"), Err(INVALID_URL));
        assert_eq!(link_url("https://example.com/%zz"), Err(INVALID_URL));
        assert_eq!(link_url("https://example.com:0"), Err(INVALID_URL));
        assert_eq!(link_url("https:example.com"), Err(INVALID_URL));
        assert_eq!(
            link_url(&format!("https://e.com/{}", "a".repeat(200))),
            Err(INVALID_URL)
        );
        assert_eq!(link_url("Google Chrome"), Ok(None));
        assert_eq!(link_url("C:\\Users\\me"), Ok(None), "a drive path is no scheme");
    }

    #[test]
    fn mailto_only_drafts_an_address_with_subject_and_body() {
        assert!(
            link_url("mailto:bob@example.com?subject=Hi%20there&body=See%20you")
                .unwrap()
                .is_some()
        );
        assert_eq!(link_url("mailto:bob@example.com?cc=eve@x.com"), Err(INVALID_URL));
        assert_eq!(link_url("mailto:bob@example.com#x"), Err(INVALID_URL));
        assert_eq!(link_url("mailto:no-at-sign"), Err(INVALID_URL));
    }

    #[test]
    fn a_bare_web_address_opens_as_https() {
        assert_eq!(bare_web_address("youtube.com").as_deref(), Some("https://youtube.com"));
        assert_eq!(
            bare_web_address("en.Wikipedia.org/wiki/Cat").as_deref(),
            Some("https://en.wikipedia.org/wiki/Cat")
        );
        assert_eq!(bare_web_address("Notepad"), None);
        assert_eq!(bare_web_address("Notepad++"), None);
        assert_eq!(bare_web_address("report.v2"), None, "a numeric last label is no domain");
        assert_eq!(bare_web_address("my file.txt"), None);
    }

    #[test]
    fn folders_are_known_names_or_absolute_paths() {
        assert_eq!(known_folder("Downloads"), Some("Downloads"));
        assert_eq!(known_folder("movies"), Some("Videos"));
        assert_eq!(known_folder("home"), Some(""));
        assert_eq!(known_folder("Spotify"), None);
        let home = "C:\\Users\\me";
        assert_eq!(
            folder_path("C:/Users/me/Projects", home).as_deref(),
            Some("C:\\Users\\me\\Projects")
        );
        assert_eq!(folder_path("~/Videos", home).as_deref(), Some("C:\\Users\\me\\Videos"));
        assert_eq!(folder_path("~", home).as_deref(), Some(home));
        assert_eq!(folder_path("Projects", home), None);
    }

    #[test]
    fn apps_match_by_name_vendor_or_words() {
        let apps: Vec<String> = [
            "Chrome Remote Desktop",
            "Google Chrome",
            "Microsoft Edge",
            "Notepad",
            "Notepad++",
            "File Explorer",
            "Spotify",
            "Word",
        ]
        .map(String::from)
        .to_vec();
        let pick = |n: &str| match_app(n, &apps).map(|i| apps[i].as_str());
        assert_eq!(pick("chrome"), Some("Google Chrome"));
        assert_eq!(pick("Google Chrome"), Some("Google Chrome"));
        assert_eq!(pick("edge"), Some("Microsoft Edge"));
        assert_eq!(pick("notepad"), Some("Notepad"));
        assert_eq!(pick("notepad.exe"), Some("Notepad"));
        assert_eq!(pick("explorer"), Some("File Explorer"));
        assert_eq!(pick("SPOTIFY"), Some("Spotify"));
        assert_eq!(pick("word"), Some("Word"));
        assert_eq!(pick("photoshop"), None);
        assert_eq!(pick(""), None);
    }

    #[test]
    fn browsers_are_known_by_their_program() {
        assert!(is_browser("C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe"));
        assert!(is_browser("msedge.exe"));
        assert!(!is_browser("notepad.exe"));
    }

    #[test]
    fn website_fallback_resolves_known_and_single_word_sites() {
        assert_eq!(website_fallback("Gmail").as_deref(), Some("https://mail.google.com"));
        assert_eq!(website_fallback("YouTube").as_deref(), Some("https://www.youtube.com"));
        assert_eq!(website_fallback("Netflix").as_deref(), Some("https://www.netflix.com"));
        assert_eq!(website_fallback("ChatGPT").as_deref(), Some("https://chatgpt.com"));
        assert_eq!(website_fallback("Claude").as_deref(), Some("https://claude.ai"));
        assert_eq!(website_fallback("Pinterest").as_deref(), Some("https://pinterest.com"));
        assert_eq!(website_fallback("youtube.com").as_deref(), Some("https://youtube.com"));
        assert_eq!(website_fallback("settings"), None);
        assert_eq!(website_fallback("Blender"), None);
        assert_eq!(website_fallback("notepad"), None);
        assert_eq!(website_fallback("nonexistent multi word app"), None);
    }
}

#[cfg(test)]
mod echo_shortcut_tests {
    use super::shortcut_app_name;

    #[test]
    fn shortcut_names_drop_versions_and_years() {
        assert_eq!(shortcut_app_name("Blender 5.2"), "Blender");
        assert_eq!(shortcut_app_name("Adobe Photoshop 2026"), "Adobe Photoshop");
        assert_eq!(shortcut_app_name("OBS Studio"), "OBS Studio");
        assert_eq!(shortcut_app_name("7"), "7");
    }
}
