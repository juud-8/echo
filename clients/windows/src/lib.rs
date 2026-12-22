//! Freefall client for Windows.
//!
//! The session, protocol, safety and privacy rules come from
//! `freefall-client-core`. This crate adds the Windows backends:
//!
//! - capture: Windows.Graphics.Capture. Full screen (the default): one
//!   monitor item. Private mode (opt-in): one item per top-level window of
//!   the bound process (pid plus creation time), composited on black; no
//!   window, no frame ([`frame`], [`winlist`], `win::capture`).
//! - accessibility: UI Automation, one cache request on the target's own
//!   windows; password fields are never read ([`uia`], `win::ax`).
//! - input: UIA patterns (Invoke, Toggle, Select, Value, SetFocus) for
//!   element lines and posted window messages for raw lines in background
//!   mode, never moving the pointer ([`background`]); SendInput tagged with
//!   EVENT_TAG only in drive mode, refused while a modifier is held ([`keys`]).
//! - user monitor: low-level keyboard and mouse hooks; Esc twice stops
//!   everything, user input takes over ([`hooks`], `win::monitor`).
//!
//! Everything that decides something is OS-neutral and tested on any OS.
//! The `win` module only calls the Windows APIs and is compiled on Windows
//! (checked from a Mac with `make check-windows`).

pub mod background;
pub mod brain;
pub mod frame;
pub mod hooks;
pub mod keys;
pub mod uia;
pub mod winlist;

#[cfg(windows)]
pub mod win;

use freefall_client_core::consent::Gate;
use freefall_client_core::fakes;
use freefall_client_core::runner::{self, Args, FAKE_TARGET, RunHooks};

pub const CLIENT_NAME: &str = concat!(
    "freefall-windows/",
    env!("CARGO_PKG_VERSION_MAJOR"),
    ".",
    env!("CARGO_PKG_VERSION_MINOR")
);

/// Shown before the first frame: what is shared, with whom, and how to stop.
pub fn disclosure(a: &Args) -> String {
    let what = match &a.private {
        Some(name) => format!("only the windows of {name} (Private mode)"),
        None => "your full screen (display 1)".into(),
    };
    format!(
        "Freefall is sharing {what} with the brain at {} until this run ends.{drive} \
         Windows draws a yellow border around what is shared. Press Esc twice to stop everything. \
         Esc twice may not reach Freefall while a window running as administrator has focus; \
         click another window first, or close this terminal to stop.",
        a.brain,
        drive = if a.mode == freefall_client_core::protocol::Mode::Drive {
            " Drive mode: Freefall moves your mouse and types; pressing a key, clicking or scrolling yourself stops what it is doing."
        } else {
            ""
        },
    )
}

/// The binary: `--fake` runs the fake backends on any OS; otherwise the real
/// Windows backends (Windows only).
pub fn main() -> i32 {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let mut a = match runner::parse_args(&args) {
        Ok(a) => a,
        Err(e) => {
            eprintln!("{e}");
            return 2;
        }
    };
    // Echo: the owner launcher's token (never on the command line).
    a.owner = freefall_client_core::owner::OwnerToken::from_env();
    if a.mode == freefall_client_core::protocol::Mode::Drive && a.owner.is_none() {
        // Before the sharing notice: nothing is shared or started.
        eprintln!("drive mode needs the owner launcher: start Freefall with echo-pc\\freefall.ps1");
        return 2;
    }
    let print = |line: String| println!("{line}");
    let result = if a.fake {
        // --fake never starts a brain: it is the Start menu entry's check
        // for one that already answers.
        let backends = fakes::backends(a.private.as_ref().map(|_| FAKE_TARGET)).0;
        runner::run_with_output(CLIENT_NAME, &a, backends, RunHooks::fake(), print).map_err(explain)
    } else {
        run_real(&a, print)
    };
    runner::exit_code(result)
}

/// A real run, with the bundled brain started first when none listens
/// (public #1213), before anything is shared.
fn run_real(a: &Args, print: impl FnMut(String)) -> Result<(), String> {
    let exe = std::env::current_exe().unwrap_or_default();
    // Echo: the owner launcher (echo-pc\freefall.ps1, the Echo service)
    // started its brain and waits for it before starting this client: never
    // start the bundled brain or move the port then; the session proves the
    // launcher's token (runner).
    let ensured = if a.owner.is_some() {
        brain::Ensured {
            started: None,
            url: a.brain.clone(),
            owner_token: None,
        }
    } else {
        brain::ensure(&a.brain, &exe, brain::START_WAIT)?
    };
    let mut started = ensured.started;
    if let Some(b) = &started {
        for note in b.notes() {
            eprintln!("brain: {note}");
        }
    }
    // The brain may listen on the next free port (another program held the asked one).
    let a = &Args {
        brain: ensured.url,
        ..a.clone()
    };
    let owner_token = ensured.owner_token;
    // A run without --text only checks the connection: no capture backend,
    // no input hooks; the fake ones stand in and no frame is sent. It still
    // proves the token of the brain this run started. Echo: `--serve` and
    // `--live` are real runs that take their requests later.
    let result = if a.text.is_none() && !a.serve && !a.live {
        let backends = fakes::backends(None).0;
        let hooks = RunHooks {
            owner_token,
            ..RunHooks::fake()
        };
        runner::run_with_output(CLIENT_NAME, a, backends, hooks, print)
    } else {
        real(a, owner_token, print)
    };
    match &mut started {
        // The brain this run started: if it died, its own output says why.
        Some(b) => result.map_err(|e| match b.exited() {
            Some(why) => format!("{e}\n{why}"),
            None => e,
        }),
        None => result.map_err(explain),
    }
}

/// "cannot reach the brain" alone does not say what to do: add how to start
/// one. Only for a brain this run did not start.
pub fn explain(error: String) -> String {
    if error.starts_with("cannot reach the brain:") {
        format!("{error}\n{}", brain::START_HINT)
    } else {
        error
    }
}

#[cfg(windows)]
fn real(a: &Args, owner_token: Option<String>, output: impl FnMut(String)) -> Result<(), String> {
    win::init()?;
    let target = a.private.as_deref().map(win::find_target).transpose()?;
    if a.mode == freefall_client_core::protocol::Mode::Drive
        && let (Some(t), Some(name)) = (target, a.private.as_deref())
    {
        win::bring_to_front(t, name)?;
    }
    let backends = win::backends(target, a.mode == freefall_client_core::protocol::Mode::Background)?;
    let monitor = win::monitor::Monitor::start()?;
    let hooks = RunHooks {
        // Unused without --private (full screen binds nothing).
        target: target.unwrap_or(FAKE_TARGET),
        // The session owns the monitor; the hooks come off when it ends.
        user_events: Box::new(move || monitor.drain()),
        // Echo: which control the user clicks, only while Echo guides or watches them.
        watcher: Some(Box::new(win::watch::WinWatcher::default())),
        // Echo: Allow / Deny on screen (dry-run never asks).
        confirmer: Some(Box::new(win::confirm::WinConfirmer)),
        // Echo: the macOS companion (the Drop by the pointer, flying to
        // each click) while the agent drives; dry-run shows nothing.
        overlay: match a.mode {
            freefall_client_core::protocol::Mode::Drive | freefall_client_core::protocol::Mode::Guide => {
                win::overlay::WinOverlay::start()
                    .map(|o| Box::new(o) as Box<dyn freefall_client_core::overlay::Overlay>)
                    .ok()
            }
            _ => None,
        },
        // Echo: the microphone, only for Live mode (opened once it is on).
        // ECHO_MIC_WAV (tests): a recording plays as if spoken.
        mic: match (a.live || a.serve, std::env::var("ECHO_MIC_WAV")) {
            (false, _) => None,
            (true, Ok(path)) => {
                Some(Box::new(win::mic::WavMic::open(&path)?) as Box<dyn freefall_client_core::backend::Microphone>)
            }
            (true, Err(_)) => Some(Box::new(win::mic::WinMic::new())),
        },
        // Echo: Ctrl+Alt+Space records a voice command (`--serve` only).
        // ECHO_TEST_HOTKEY_S (tests): one press that many seconds in.
        hotkey: match (
            a.serve,
            std::env::var("ECHO_TEST_HOTKEY_S")
                .ok()
                .and_then(|v| v.parse::<f64>().ok()),
        ) {
            (false, _) => None,
            (true, Some(after)) => {
                let start = std::time::Instant::now();
                let mut fired = false;
                Some(Box::new(move || {
                    if !fired && start.elapsed().as_secs_f64() >= after {
                        fired = true;
                        1u32
                    } else {
                        0
                    }
                }) as Box<dyn FnMut() -> u32>)
            }
            (true, None) => win::hotkey::voice_hotkey(),
        },
        // What is shared, printed once the user said yes.
        consent: Some(Gate::terminal(a.yes).sharing(disclosure(a))),
        owner_token,
    };
    runner::run_with_output(CLIENT_NAME, a, backends, hooks, output)
}

#[cfg(not(windows))]
fn real(a: &Args, owner_token: Option<String>, _: impl FnMut(String)) -> Result<(), String> {
    let _ = RunHooks {
        target: FAKE_TARGET,
        user_events: Box::new(Vec::new),
        watcher: None,
        confirmer: None,
        overlay: None,
        mic: None,
        hotkey: None,
        consent: Some(Gate::terminal(a.yes)),
        owner_token,
    };
    Err("the real Windows backends run on Windows only; use --fake here".into())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn client_name_reports_the_package_release() {
        let release = CLIENT_NAME.strip_prefix("freefall-windows/").unwrap();
        assert!(release.split('.').eq(env!("CARGO_PKG_VERSION").split('.').take(2)));
    }

    #[test]
    fn the_disclosure_names_what_is_shared() {
        let full = runner::parse_args(&["--fake".to_string()]).unwrap();
        assert!(disclosure(&full).contains("full screen"));
        assert!(disclosure(&full).contains("Esc twice"));
        assert!(
            disclosure(&full).contains("running as administrator has focus"),
            "the hooks' known gap is said"
        );
        let private = runner::parse_args(&["--private".to_string(), "notepad".to_string()]).unwrap();
        assert!(disclosure(&private).contains("only the windows of notepad"));
    }

    #[test]
    fn a_refused_brain_says_how_to_start_one() {
        let refused = "cannot reach the brain: connection refused (os error 10061)".to_string();
        let explained = explain(refused.clone());
        assert!(explained.starts_with(&refused));
        assert!(explained.contains("freefall-brain.cmd"), "{explained}");
        assert!(explained.contains("--port"), "{explained}");
        let other = "handshake failed: bad response".to_string();
        assert_eq!(explain(other.clone()), other);
    }

    #[test]
    fn real_backends_say_where_they_run() {
        #[cfg(not(windows))]
        assert!(
            real(&runner::parse_args(&[]).unwrap(), None, |_| {})
                .unwrap_err()
                .contains("Windows only")
        );
    }
}
