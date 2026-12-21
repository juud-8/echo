//! Where Echo lives, the bar's saved place, Start with Windows, and a small log.

use std::path::{Path, PathBuf};

use serde_json::{Value, json};
use windows::Win32::System::Registry::{
    HKEY_CURRENT_USER, REG_SZ, RRF_RT_REG_SZ, RegDeleteKeyValueW, RegGetValueW, RegSetKeyValueW,
};
use windows::core::w;

/// True when `dir` is the Echo home (contains bridge\bridge.py).
fn is_home(dir: &Path) -> bool {
    dir.join("bridge").join("bridge.py").is_file()
}

/// Walk `start` and its ancestors until a folder containing bridge\bridge.py.
fn find_home(start: &Path) -> Option<PathBuf> {
    start.ancestors().find(|d| is_home(d)).map(Path::to_path_buf)
}

/// The echo-pc folder: ECHO_HOME, or the checkout/install root that holds
/// `bridge\bridge.py`. Installed layout is `%LOCALAPPDATA%\Echo\app\Echo.exe`
/// (parent of the exe's folder). A source build is `clients\target\release\echo.exe`
/// (walk ancestors until `bridge\bridge.py`).
pub fn home() -> PathBuf {
    if let Some(h) = std::env::var_os("ECHO_HOME") {
        return PathBuf::from(h);
    }
    let exe = std::env::current_exe().unwrap_or_default();
    if let Some(dir) = exe.parent().and_then(find_home) {
        return dir;
    }
    exe.parent()
        .and_then(|d| d.parent())
        .map(PathBuf::from)
        .unwrap_or_default()
}

fn state_file() -> PathBuf {
    home().join("app").join("bar.json")
}

/// The bar's saved place: its centre x and top y (physical pixels), shown.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Place {
    pub cx: i32,
    pub top: i32,
    pub visible: bool,
}

pub fn load() -> Option<Place> {
    let v: Value = serde_json::from_str(&std::fs::read_to_string(state_file()).ok()?).ok()?;
    Some(Place {
        cx: v["cx"].as_i64()? as i32,
        top: v["top"].as_i64()? as i32,
        visible: v["visible"].as_bool().unwrap_or(true),
    })
}

pub fn save(p: Place) {
    let v = json!({"cx": p.cx, "top": p.top, "visible": p.visible});
    let _ = std::fs::create_dir_all(home().join("app"));
    let _ = std::fs::write(state_file(), v.to_string());
}

pub fn log(line: &str) {
    use std::io::Write;
    let path = home().join("app").join("echo-bar.log");
    if let Ok(mut f) = std::fs::OpenOptions::new().create(true).append(true).open(path) {
        let t = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_secs())
            .unwrap_or(0);
        let _ = writeln!(f, "{t} {line}");
    }
}

const RUN: windows::core::PCWSTR = w!("Software\\Microsoft\\Windows\\CurrentVersion\\Run");

/// Start with Windows: the per-user Run key (the tray menu sets the same one).
pub fn autostart() -> bool {
    let mut size = 0u32;
    // SAFETY: a size query on a value of the current user's Run key.
    unsafe {
        RegGetValueW(
            HKEY_CURRENT_USER,
            RUN,
            w!("Echo"),
            RRF_RT_REG_SZ,
            None,
            None,
            Some(&mut size),
        )
    }
    .is_ok()
}

pub fn set_autostart(on: bool) {
    // SAFETY: writes or deletes one value under the current user's Run key.
    unsafe {
        if on {
            let exe = std::env::current_exe().unwrap_or_default();
            let cmd: Vec<u16> = format!("\"{}\" --autostart", exe.display())
                .encode_utf16()
                .chain(std::iter::once(0))
                .collect();
            let _ = RegSetKeyValueW(
                HKEY_CURRENT_USER,
                RUN,
                w!("Echo"),
                REG_SZ.0,
                Some(cmd.as_ptr() as *const _),
                (cmd.len() * 2) as u32,
            );
        } else {
            let _ = RegDeleteKeyValueW(HKEY_CURRENT_USER, RUN, w!("Echo"));
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;

    #[test]
    fn find_home_walks_ancestors_to_bridge_py() {
        let tmp = std::env::temp_dir().join(format!("echo-home-{}", std::process::id()));
        let nested = tmp.join("clients").join("target").join("release");
        fs::create_dir_all(tmp.join("bridge")).unwrap();
        fs::write(tmp.join("bridge").join("bridge.py"), b"# test").unwrap();
        fs::create_dir_all(&nested).unwrap();
        assert_eq!(find_home(&nested).as_deref(), Some(tmp.as_path()));
        let _ = fs::remove_dir_all(&tmp);
    }

    #[test]
    fn echo_home_env_wins() {
        // SAFETY: this test process is the only writer of ECHO_HOME here.
        unsafe { std::env::set_var("ECHO_HOME", r"C:\echo-test-home") };
        assert_eq!(home(), PathBuf::from(r"C:\echo-test-home"));
        unsafe { std::env::remove_var("ECHO_HOME") };
    }
}
