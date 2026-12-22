//! The command line both client binaries share.
//!
//! ```text
//! freefall-windows --fake [--brain ws://127.0.0.1:8765/v1/session] [--text "..."]
//!                  [--mode dry-run|background|drive] [--private NAME] [--seconds N]
//! ```
//!
//! Dry-run is the default. `--fake` uses the fake backends (fixture frame,
//! scripted accessibility tree, input recorder): nothing on this machine is
//! captured or touched. Without `--fake` the OS backends are used once they
//! exist. A headless client denies every confirmation.

use std::time::{Duration, Instant};

use crate::backend::Backends;
use crate::consent;
use crate::disclosure;
use crate::fakes;
use crate::owner::{self, OwnerToken};
use crate::privacy::{CaptureScope, TargetBinding, private_display};
use crate::protocol::{BrainEvent, DEFAULT_BRAIN_URL, Mode};
use crate::session::{ANOTHER_FREEFALL, Client, ClientConfig, UserMonitor};
use crate::transport::{Transport, WsTransport};

#[derive(Debug, Clone, PartialEq)]
pub struct Args {
    pub brain: String,
    pub text: Option<String>,
    pub mode: Mode,
    pub private: Option<String>,
    pub fake: bool,
    pub seconds: u64,
    /// Echo: the owner launcher's token (FREEFALL_OWNER_TOKEN), read by
    /// [`main`], never from the command line.
    pub owner: Option<OwnerToken>,
    /// Echo: Live mode instead of a typed task (`--live`): the microphone
    /// and the screen stream to the brain's realtime model until Esc twice,
    /// the brain ends it, or `seconds` run out.
    pub live: bool,
    /// Echo: Live mode's provider spec (`--live-provider`), else the brain's.
    pub live_provider: Option<String>,
    /// Echo: let the live model speak (`--speak`); silent by default.
    pub speak: bool,
    /// Echo: the Echo service's long session (`--serve`): requests come as
    /// JSON lines on stdin, events go out as JSON lines on stdout.
    pub serve: bool,
    /// Accept the recipients the run names without being asked (real runs
    /// ask in the terminal before the first frame).
    pub yes: bool,
}

pub fn parse_args(args: &[String]) -> Result<Args, String> {
    let mut a = Args {
        brain: DEFAULT_BRAIN_URL.into(),
        text: None,
        mode: Mode::DryRun,
        private: None,
        fake: false,
        seconds: 30,
        owner: None,
        live: false,
        live_provider: None,
        speak: false,
        serve: false,
        yes: false,
    };
    let mut it = args.iter();
    while let Some(flag) = it.next() {
        let mut value = || it.next().cloned().ok_or(format!("{flag} needs a value"));
        match flag.as_str() {
            "--brain" => a.brain = value()?,
            "--text" => a.text = Some(value()?),
            "--mode" => a.mode = Mode::parse(&value()?).ok_or("mode is dry-run, background, guide or drive")?,
            "--private" => a.private = Some(value()?),
            "--seconds" => a.seconds = value()?.parse().map_err(|_| "seconds must be a number")?,
            "--fake" => a.fake = true,
            "--live" => a.live = true,
            "--live-provider" => a.live_provider = Some(value()?),
            "--speak" => a.speak = true,
            "--serve" => a.serve = true,
            "--yes" => a.yes = true,
            "--help" | "-h" => return Err(USAGE.into()),
            other => return Err(format!("unknown argument {other}\n{USAGE}")),
        }
    }
    // Echo: drive is allowed when the owner launcher started this client
    // (checked in run_with_output, where the token is known). The user's
    // standing choice is full control without a prompt; risky lines still
    // go through the brain's confirmations. Safety on a real desktop (held
    // keys released on Esc twice, takeover, exit; Private-mode drive kept on
    // the target) is built and tested with fakes and checked live separately.
    // Background acts only on a bound app, and only --private binds one: a full
    // screen session would answer every acting line with no_target_app (#1155).
    if a.mode == Mode::Background && a.private.is_none() {
        return Err("background mode acts on one app: add --private APP, for example --private notepad".into());
    }
    if a.text.as_ref().is_some_and(|text| text.trim().is_empty()) {
        return Err("--text needs a non-empty request".into());
    }
    if a.serve && (a.live || a.text.is_some()) {
        return Err("--serve takes its requests on stdin".into());
    }
    if a.live && a.text.is_some() {
        return Err("--live and --text are separate: Live mode hears its requests".into());
    }
    Ok(a)
}

pub const USAGE: &str = "usage: --fake [--brain URL] [--text TEXT | --live [--live-provider SPEC] [--speak] | --serve] [--mode dry-run|background|guide|drive] [--private NAME] [--seconds N] [--yes]
drive needs the owner launcher (FREEFALL_OWNER_TOKEN in the environment).";
const DRIVE_NEEDS_OWNER: &str =
    "drive mode needs the owner launcher: start Freefall with echo-pc\\freefall.ps1 (it sets FREEFALL_OWNER_TOKEN)";

/// The fake app instance `--private` binds to in fake runs.
pub const FAKE_TARGET: TargetBinding = TargetBinding {
    pid: 4242,
    start_time: 1,
};
const TASK_TIMEOUT: &str = "timed out before the task ended";
/// Brain errors that refuse the request itself: the model has no key, or a
/// scripted demo model was asked to act outside dry-run.
const REFUSED_REQUEST: [&str; 2] = ["missing_key", "dry_run_only"];
/// What a run without `--text` prints: it captured nothing.
pub const NO_SCREEN_SENT: &str = "connected, no screen sent (no --text: connection check only)";
/// Printed for a brain this launch did not start: it holds no token we
/// gave it, so it cannot prove what it is.
pub const NOT_VERIFIED: &str = "brain not verified: this launch did not start the brain";

/// The binaries' exit code for a run: 0 when the task finished (or there was
/// no task, only a connection check), 3 when another Freefall's brain refused
/// the run, 1 with the reason on stderr otherwise.
/// Lines already went to stdout, so a failed task still shows its results.
pub fn exit_code(result: Result<(), String>) -> i32 {
    match result {
        Ok(()) => 0,
        Err(e) => {
            eprintln!("error: {e}");
            if e.starts_with(ANOTHER_FREEFALL) {
                ANOTHER_FREEFALL_EXIT
            } else {
                1
            }
        }
    }
}

/// The exit code when another Freefall's brain refused this run: the Start
/// menu entry tells the user to close that Freefall instead of starting a
/// second brain that cannot get the port.
pub const ANOTHER_FREEFALL_EXIT: i32 = 3;

pub fn main(client_name: &str, real: fn() -> Result<Backends, String>) -> i32 {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let mut a = match parse_args(&args) {
        Ok(a) => a,
        Err(e) => {
            eprintln!("{e}");
            return 2;
        }
    };
    a.owner = OwnerToken::from_env();
    if a.mode == Mode::Drive && a.owner.is_none() {
        eprintln!("{DRIVE_NEEDS_OWNER}");
        return 2;
    }
    let backends = if a.fake {
        fakes::backends(a.private.as_ref().map(|_| FAKE_TARGET)).0
    } else {
        match real() {
            Ok(b) => b,
            Err(e) => {
                eprintln!("{e}");
                return 2;
            }
        }
    };
    let mut hooks = RunHooks::fake();
    if !a.fake {
        hooks.consent = Some(consent::Gate::terminal(a.yes));
    }
    exit_code(run_with_output(client_name, &a, backends, hooks, |line| {
        println!("{line}")
    }))
}

/// What an OS binary adds to [`run`]: the real Private-mode target and the
/// user-input monitor (low-level hooks on Windows).
pub struct RunHooks {
    /// The app instance `--private NAME` binds to.
    pub target: TargetBinding,
    /// User input from the OS monitor. The session owns it and polls it
    /// between brain messages and before every command (Esc twice stops
    /// everything, other input takes over).
    pub user_events: UserMonitor,
    /// Echo: names what the user clicks while Echo guides or watches (None: it cannot).
    pub watcher: Option<Box<dyn crate::backend::Watcher>>,
    /// Echo: shows confirmations on screen (None: denied, as headless).
    pub confirmer: Option<Box<dyn crate::safety::Confirmer>>,
    /// Echo: the on-screen companion (None: nothing drawn).
    pub overlay: Option<Box<dyn crate::overlay::Overlay>>,
    /// Echo: the microphone for `--live` (None: Live mode cannot start).
    pub mic: Option<Box<dyn crate::backend::Microphone>>,
    /// Echo: voice-command hotkey presses since the last poll (`--serve`).
    pub hotkey: Option<Box<dyn FnMut() -> u32>>,
    /// The consent step before the first frame. None only for `--fake`
    /// runs, which send the fixture frame, never this computer's screen.
    pub consent: Option<consent::Gate>,
    /// The owner token of the brain this run started itself (Windows starts
    /// the bundled brain). None: the token a launcher put in the environment
    /// for this brain URL, if any (`owner::from_env`).
    pub owner_token: Option<String>,
}

impl RunHooks {
    /// The hooks of a `--fake` run: the fake target, no user input, no
    /// consent step.
    pub fn fake() -> Self {
        RunHooks {
            target: FAKE_TARGET,
            user_events: Box::new(Vec::new),
            watcher: None,
            confirmer: None,
            overlay: None,
            mic: None,
            hotkey: None,
            consent: None,
            owner_token: None,
        }
    }
}

/// Connect, send one request, answer the brain until the task ends or time is up.
/// A timeout or a task the brain stopped is an error; its lines are dropped
/// (the binaries use [`run_with_output`], which prints them first).
pub fn run(client_name: &str, a: &Args, backends: Backends) -> Result<Vec<String>, String> {
    run_with(client_name, a, backends, RunHooks::fake())
}

/// [`run`] with a real target and a user-input monitor.
pub fn run_with(client_name: &str, a: &Args, backends: Backends, hooks: RunHooks) -> Result<Vec<String>, String> {
    let mut lines = Vec::new();
    run_with_output(client_name, a, backends, hooks, |line| lines.push(line))?;
    Ok(lines)
}

/// [`run_with`] that hands each line to `output` as it comes, so command
/// results and replies stay visible even when the task fails.
pub fn run_with_output(
    client_name: &str,
    a: &Args,
    backends: Backends,
    mut hooks: RunHooks,
    mut output: impl FnMut(String),
) -> Result<(), String> {
    // Don't submit a task the client would abandon at once.
    if a.text.is_some() && a.seconds == 0 {
        return Err(TASK_TIMEOUT.into());
    }
    let mut cfg = ClientConfig::new(client_name);
    // A brain this launch started proves its token before anything is sent
    // (Session::start fails otherwise); any other brain is named unverified.
    // Echo: the owner launcher's token (FREEFALL_OWNER_TOKEN without
    // FREEFALL_OWNER_BRAIN: echo-pc\freefall.ps1, the Echo service) proves
    // the same way.
    cfg.owner_token = hooks
        .owner_token
        .clone()
        .or_else(|| owner::from_env(&a.brain))
        .or_else(|| a.owner.as_ref().map(|t| t.secret().to_string()));
    let verified = cfg.owner_token.is_some();
    if a.mode == Mode::Drive && !verified {
        return Err(DRIVE_NEEDS_OWNER.into());
    }
    cfg.mode = a.mode;
    // Echo: the launcher is the user's consent to Drive; the brain grants it
    // only to the session that proves the token.
    cfg.drive_consent = a.mode == Mode::Drive && verified;
    if let Some(name) = &a.private {
        // Select once. Capture still checks the bound instance on every frame.
        let display = if cfg.platform.as_deref() == Some("windows") {
            match backends.capture.displays().as_slice() {
                [] => return Err("no display".into()),
                [only] => only.id,
                displays => private_display(hooks.target, displays, &backends.capture.windows())
                    .ok_or_else(|| format!("no visible window of {name:?} on any display"))?,
            }
        } else {
            1
        };
        cfg.scope = CaptureScope::Private {
            display,
            binding: hooks.target,
            name: name.clone(),
        };
    }
    let t = WsTransport::connect(&a.brain, Duration::from_secs(5))?;
    let mut c = Client::new(cfg, t, backends);
    c.set_user_monitor(hooks.user_events);
    if let Some(watcher) = hooks.watcher {
        c.set_watcher(watcher);
    }
    if let Some(confirmer) = hooks.confirmer {
        c.set_confirmer(confirmer);
    }
    if let Some(overlay) = hooks.overlay {
        c.set_overlay(overlay);
    }
    let created = c.start(Duration::from_secs(5))?;
    output(format!("session {} with {}", created.session, created.brain));
    if verified {
        output("brain verified: it is the brain this launch started".into());
    } else {
        output(format!("{NOT_VERIFIED} at {}", a.brain));
    }
    output(disclosure::line(&created, &disclosure::env_base_url));
    // No request, no frame: a bare launch (the Linux menu entry, the Windows
    // Start menu check) only checks the connection and sends no frame. The
    // binaries give such a run the fake backends, so no screen backend (on
    // Wayland, the screen-share dialog) is even opened. Echo: `--serve` and
    // `--live` take their requests later and run on.
    if a.text.is_none() && !a.serve && !a.live {
        output(NO_SCREEN_SENT.into());
        return Ok(());
    }
    // Real runs: the user accepts the recipients before the first frame.
    // Echo: a Drive or `--serve` session the owner launcher started is the
    // user's standing choice (as its drive_consent), so it asks no one; the
    // Echo service's stdin carries JSON requests, not a terminal answer.
    let standing = a.owner.is_some() && (a.serve || a.mode == Mode::Drive);
    if let Some(gate) = &mut hooks.consent
        && !standing
    {
        // A brain on another machine receives the screen itself.
        let mut recipients = disclosure::recipients(&created, &disclosure::env_base_url);
        recipients.extend(disclosure::brain_recipient(&a.brain));
        gate.check(&recipients, &mut output)?;
    }
    let sent = c.capture_once()?;
    for line in log_lines("capture", c.log.drain(..)) {
        output(line);
    }
    if !sent && a.text.is_some() {
        // A refused first capture (Private-mode plan or guard) used to leave
        // no trace: the run exited 0 with nothing on screen (#793).
        output("first capture sent no frame".into());
    }
    let outcome = match &a.text {
        None if a.serve => run_serve(&mut c, a, hooks.mic, hooks.hotkey, &mut output),
        None if a.live => run_live(&mut c, a, hooks.mic, &mut output),
        None => Ok(()),
        Some(text) => {
            c.send_text(text)?;
            let start = Instant::now();
            wait_for_task(&mut c, Duration::from_secs(a.seconds), || start.elapsed())
        }
    };
    // Echo: a task that ended without the brain's word (time up, Esc twice,
    // an error) still ends on screen; one the brain ended was shown already.
    if (a.text.is_some() || a.live) && (c.stopped() || outcome.is_err()) {
        c.finish_overlay(false);
    }
    // Exit: let go of anything the agent still holds (the Drop does it too,
    // for error paths; this one reports what was released).
    let released = c.release_input();
    if a.serve {
        return outcome; // its events went out as JSON lines
    }
    for r in &c.results {
        output(format!(
            "{} ok={} {}",
            r.cmd_id,
            r.ok,
            r.error.as_deref().unwrap_or_default()
        ));
    }
    for s in &c.said {
        output(format!("say: {s}"));
    }
    if c.stopped() {
        output("stopped: Esc pressed twice".into());
    }
    if !released.is_empty() {
        output(format!("released: {}", released.join(", ")));
    }
    // Windows Background input refusals, one hint per command (public #900).
    for hint in c.refusal_hints() {
        output(hint);
    }
    // The rest of the session log: capture refusals, brain errors,
    // confirmations and release failures (public #907, #806).
    for line in log_lines("log", c.log.drain(..)) {
        output(line);
    }
    outcome
}

/// Echo: Live mode. Ask the brain to start it, open the microphone once it
/// is on, and stream audio and frames until Esc twice, `seconds`, or the
/// brain turns it off (an error then says why). The microphone is closed and
/// Live stopped on every way out.
fn run_live<T: Transport>(
    c: &mut Client<T>,
    a: &Args,
    mic: Option<Box<dyn crate::backend::Microphone>>,
    output: &mut impl FnMut(String),
) -> Result<(), String> {
    let mut mic = mic.ok_or("Live mode needs a microphone")?;
    c.start_live(a.live_provider.as_deref(), a.speak)?;
    let start = Instant::now();
    let budget = Duration::from_secs(a.seconds);
    let mut open = false;
    let mut last_frame = Duration::ZERO;
    let result = (|| loop {
        let now = start.elapsed();
        if now >= budget {
            return Ok(());
        }
        if !open && now > Duration::from_secs(15) {
            return Err("Live mode did not start".to_string());
        }
        c.poll_user()?;
        if c.stopped() {
            return Ok(());
        }
        let poll = if c.settling() {
            SETTLE_INTERVAL
        } else {
            Duration::from_millis(20)
        };
        match c.pump(poll)? {
            Some(BrainEvent::LiveState(s)) if s.on && !open => {
                mic.start()?;
                open = true;
                output(format!("live on: {}", s.provider.unwrap_or_default()));
            }
            Some(BrainEvent::LiveState(s)) if !s.on => {
                return match s.error {
                    Some(e) => Err(format!("Live mode: {e}")),
                    None => Ok(()),
                };
            }
            Some(BrainEvent::LiveActivity(a)) if a.interrupted == Some(true) => {
                c.voice_out.clear();
                mic.flush_voice();
            }
            Some(BrainEvent::LiveTranscript(t)) if t.is_final == Some(true) => {
                let who = if t.role == crate::protocol::brain::Speaker::User {
                    "you"
                } else {
                    "freefall"
                };
                output(format!("{who}: {}", t.text));
            }
            _ => {}
        }
        if c.stopped() {
            return Ok(());
        }
        for pcm in c.voice_out.drain(..) {
            if open && a.speak {
                mic.play_voice(&pcm);
            }
        }
        if open {
            let pcm = mic.read();
            c.send_audio(&pcm)?;
        }
        let now = start.elapsed();
        let interval = if c.settling() { SETTLE_INTERVAL } else { FRAME_INTERVAL };
        if now.saturating_sub(last_frame) >= interval {
            c.capture_once()?;
            last_frame = start.elapsed();
        }
    })();
    mic.stop();
    let _ = c.stop_live();
    result
}

/// Echo: `--serve`, the Echo service's one long session (as the macOS app
/// keeps one). Requests, one JSON object per stdin line:
///   {"op":"task","text":"..."}   start a task (one at a time)
///   {"op":"stop"}                stop the task (the session stays)
///   {"op":"confirm","confirm_id":"...","approved":true}   the phone's answer
///   {"op":"live","on":true,"speak":false,"provider":null}  Live mode on/off
///   {"op":"live_text","text":"..."}  a typed request for Live (Live must be on)
///   {"op":"voice","on":true}     voice commands (the hotkey records a request)
///   {"op":"talk"}                record one spoken request now (a mic button)
///   {"op":"live","on":true,"source":"phone"}  Live with the phone's microphone:
///   {"op":"audio","pcm":"<hex>"}  its PCM16 24 kHz mono audio, as it comes
/// Live with speak on also emits {"ev":"voice_out","pcm":"<hex>"} (the agent's
/// voice) and {"ev":"interrupted"} when the user talks over it.
/// Events, one JSON object per stdout line, `ev` naming it: ready, task
/// (state, title), label, say, confirm (confirm_id, summary),
/// confirm.resolved (confirm_id, approved, by), live (on, error),
/// transcript (role, text), stopped (Esc twice: the session ends; the
/// service starts a new one). The screen is captured only while a task or
/// Live runs, and the microphone only while Live is on. Closing stdin ends
/// the session.
fn run_serve<T: Transport>(
    c: &mut Client<T>,
    a: &Args,
    mut mic: Option<Box<dyn crate::backend::Microphone>>,
    mut hotkey: Option<Box<dyn FnMut() -> u32>>,
    output: &mut impl FnMut(String),
) -> Result<(), String> {
    use serde_json::{Value, json};
    // Push to talk: speech is anything louder than this RMS (a quiet room
    // measured 10); a pause this long after speech ends the request.
    const SPEECH_RMS: f64 = 400.0;
    const END_PAUSE: Duration = Duration::from_millis(1200);
    const NOTHING_SAID: Duration = Duration::from_secs(8);
    const LONGEST: Duration = Duration::from_secs(30);
    let mut voice = false;
    c.action_points = Some(Vec::new());
    c.show_targets = true;
    let mut talk = false; // the Echo bar's mic button: one request, voice commands on or off
    let mut recording: Option<(Instant, bool, Option<Instant>)> = None; // start, heard, quiet since
    use std::sync::mpsc::TryRecvError;
    let (tx, rx) = std::sync::mpsc::channel::<String>();
    std::thread::spawn(move || {
        for line in std::io::stdin().lines() {
            let Ok(line) = line else { break };
            if tx.send(line).is_err() {
                break;
            }
        }
    });
    let mut emit = |v: Value| output(v.to_string());
    emit(json!({"ev": "ready"}));
    let mut task: Option<Value> = None;
    let mut live = false;
    let mut mic_open = false;
    let mut local_voice = false;
    let mut phone_audio = false; // Live hears the phone, not this PC's microphone
    let mut seen_confirms = c.confirms.len();
    let mut last_frame: Option<Instant> = None;
    let mut idle_since: Option<Instant> = Some(Instant::now());
    let mut paused = false;
    let mut last_level_at = Instant::now();
    let mut last_level_nonzero = false;
    let result = loop {
        // Requests from the service.
        loop {
            let line = match rx.try_recv() {
                Ok(l) => l,
                Err(TryRecvError::Empty) => break,
                Err(TryRecvError::Disconnected) => return finish_serve(c, &mut mic, live, Ok(())),
            };
            let Ok(req) = serde_json::from_str::<Value>(&line) else {
                emit(json!({"ev": "error", "message": "bad request line"}));
                continue;
            };
            match req["op"].as_str().unwrap_or_default() {
                "task" => {
                    let text = req["text"].as_str().unwrap_or_default().trim();
                    if text.is_empty() {
                        emit(json!({"ev": "error", "message": "task needs text"}));
                    } else if task.is_some() {
                        emit(json!({"ev": "error", "message": "busy"}));
                    } else {
                        // The brain plans on a current frame.
                        c.capture_once()?;
                        last_frame = Some(Instant::now());
                        paused = false;
                        idle_since = None;
                        c.send_text(text)?;
                        task = Some(Value::Null); // its id comes with task.updated
                    }
                }
                "stop" => match &task {
                    Some(id) if !id.is_null() => c.dismiss_task(&id.clone())?,
                    // Echo: a spoken task has no task id; the brain stops Live's work.
                    _ if live => c.dismiss_task(&json!("live"))?,
                    _ => emit(json!({"ev": "error", "message": "no task running"})),
                },
                "confirm" => {
                    let id = req["confirm_id"].as_str().unwrap_or_default();
                    if !c.answer_confirm(id, req["approved"] == json!(true), "phone")? {
                        emit(json!({"ev": "error", "message": "unknown or settled confirm_id", "confirm_id": id}));
                    }
                }
                "live" if req["on"] == json!(true) && !live => {
                    c.capture_once()?;
                    last_frame = Some(Instant::now());
                    paused = false;
                    idle_since = None;
                    phone_audio = req["source"] == json!("phone");
                    local_voice = !phone_audio && req["speak"] == json!(true);
                    c.start_live(
                        req["provider"].as_str().or(a.live_provider.as_deref()),
                        req["speak"] == json!(true),
                    )?;
                    live = true;
                }
                "audio" => {
                    if live && phone_audio {
                        match hex_bytes(req["pcm"].as_str().unwrap_or_default()) {
                            Some(pcm) if pcm.len() % 2 == 0 => c.send_audio(&pcm)?,
                            _ => emit(json!({"ev": "error", "message": "bad audio"})),
                        }
                    }
                }
                "live" if req["on"] == json!(false) && live => {
                    local_voice = false;
                    if mic_open && let Some(m) = mic.as_mut() {
                        m.flush_voice();
                    }
                    c.stop_live()?;
                }
                "live" => {}
                "live.cancel_turn" | "live.undo" if !live => emit(json!({"ev":"error","message":"live is off"})),
                "live.cancel_turn" => {
                    if mic_open && let Some(m) = mic.as_mut() {
                        m.flush_voice();
                    }
                    c.cancel_live_turn()?;
                }
                "live.undo" => match req.get("steps").map_or(Some(1), Value::as_u64) {
                    Some(n @ 1..=5) => c.undo_live(n)?,
                    _ => emit(json!({"ev":"error","message":"invalid undo steps"})),
                },
                "live_text" => {
                    let text = req["text"].as_str().unwrap_or_default().trim();
                    if !live {
                        emit(json!({"ev": "error", "message": "live is off"}));
                    } else if text.is_empty() || text.len() > 4000 {
                        emit(json!({"ev": "error", "message": "live_text needs text"}));
                    } else {
                        c.live_text(text)?;
                    }
                }
                "resume" => {
                    c.resume_task()?;
                }
                "talk" => talk = true,
                "voice" => {
                    voice = req["on"] == json!(true);
                    if !voice && let Some((_, heard, _)) = recording.take() {
                        if let Some(m) = mic.as_mut() {
                            m.stop();
                        }
                        let _ = heard;
                    }
                    emit(json!({"ev": "voice", "on": voice, "hotkey": hotkey.is_some()}));
                }
                other => emit(json!({"ev": "error", "message": format!("unknown op {other:?}")})),
            }
        }
        c.poll_user()?;
        if c.stopped() {
            emit(json!({"ev": "stopped"}));
            break Ok(());
        }
        let poll = if c.settling() {
            SETTLE_INTERVAL
        } else {
            Duration::from_millis(20)
        };
        let event = c.pump(poll)?;
        if let Some(points) = &mut c.action_points {
            for point in points.drain(..) {
                emit(point);
            }
        }
        match event {
            Some(BrainEvent::TaskUpdated(t)) => {
                let ended = matches!(t.state.as_str(), "done" | "stopped" | "failed");
                task = if ended { None } else { Some(t.task_id.clone()) };
                let note = match &t.notes {
                    Some(Value::Array(v)) => v.last().and_then(Value::as_str).map(str::to_string),
                    Some(Value::String(s)) => Some(s.clone()),
                    _ => None,
                };
                emit(json!({"ev": "task", "id": t.task_id, "state": t.state, "title": t.title, "note": note}));
            }
            Some(BrainEvent::Label(l)) => emit(json!({"ev": "label", "label": l.label, "detail": l.detail})),
            Some(BrainEvent::Say(s)) => emit(json!({"ev": "say", "text": s.text})),
            Some(BrainEvent::UserWatch(w)) => emit(json!({"ev": "watch", "on": c.watching(), "task": w.task})),
            Some(BrainEvent::ConfirmRequest(r)) => {
                let mut e = json!({"ev": "confirm", "confirm_id": r.confirm_id, "summary": r.summary, "countdown_s": r.countdown_s});
                if let Some((_, jpeg, at)) = c.target_picture.take().filter(|(id, ..)| *id == r.confirm_id) {
                    e["picture"] = jpeg.into();
                    e["at"] = json!(at);
                }
                emit(e);
            }
            Some(BrainEvent::LiveActivity(a)) => {
                if a.interrupted == Some(true) {
                    c.voice_out.clear();
                    if mic_open && let Some(m) = mic.as_mut() {
                        m.flush_voice();
                    }
                    emit(json!({"ev": "interrupted"}));
                }
            }
            Some(BrainEvent::LiveState(s)) => {
                if s.on && !mic_open && !phone_audio {
                    match mic.as_mut().map(|m| m.start()) {
                        Some(Ok(())) => mic_open = true,
                        Some(Err(e)) => {
                            emit(json!({"ev": "error", "message": e}));
                            c.stop_live()?;
                        }
                        None => {
                            emit(json!({"ev": "error", "message": "no microphone"}));
                            c.stop_live()?;
                        }
                    }
                }
                if !s.on {
                    if mic_open {
                        if let Some(m) = mic.as_mut() {
                            m.stop();
                        }
                        mic_open = false;
                    }
                    live = false;
                    local_voice = false;
                    phone_audio = false;
                    c.voice_out.clear();
                    c.finish_overlay(s.error.is_none());
                }
                emit(json!({"ev": "live", "on": s.on, "provider": s.provider, "error": s.error}));
            }
            Some(BrainEvent::LiveTranscript(t)) if t.is_final == Some(true) => {
                let role = if t.role == crate::protocol::brain::Speaker::User {
                    "user"
                } else {
                    "agent"
                };
                emit(json!({"ev": "transcript", "role": role, "text": t.text, "ok": t.ok != Some(false), "undo": t.undo.unwrap_or(0)}));
            }
            _ => {}
        }
        while let Some(pcm) = c.voice_out.pop_front() {
            if live && phone_audio {
                emit(json!({"ev": "voice_out", "pcm": hex_string(&pcm)}));
            } else if local_voice && mic_open && let Some(m) = mic.as_mut() {
                m.play_voice(&pcm);
            }
        }
        for (id, approved, by) in c.confirms[seen_confirms..].to_vec() {
            emit(json!({"ev": "confirm.resolved", "confirm_id": id, "approved": approved, "by": by}));
        }
        seen_confirms = c.confirms.len();
        if mic_open && let Some(m) = mic.as_mut() {
            let pcm = m.read();
            if !pcm.is_empty() && last_level_at.elapsed() >= Duration::from_millis(65) {
                let n = pcm.len() / 2;
                let sum: f64 = pcm
                    .chunks_exact(2)
                    .map(|b| (i16::from_le_bytes([b[0], b[1]]) as f64).powi(2))
                    .sum();
                let rms = (sum / n.max(1) as f64).sqrt();
                let lvl = ((rms / 3500.0).clamp(0.0, 1.0) * 100.0).round() / 100.0;
                if lvl >= 0.03 || last_level_nonzero {
                    emit(json!({"ev": "voice.level", "level": lvl}));
                    last_level_nonzero = lvl >= 0.03;
                    last_level_at = Instant::now();
                }
            }
            c.send_audio(&pcm)?;
        }
        // Voice commands: the hotkey starts a recording; a pause after
        // speech, the hotkey again, or the time limit ends it.
        let presses = hotkey.as_mut().map_or(0, |h| h());
        let pressed = (presses > 0 && voice) || std::mem::take(&mut talk);
        if pressed && !live && !mic_open {
            if recording.is_none() && task.is_none() {
                match mic.as_mut().map(|m| m.start()) {
                    Some(Ok(())) => {
                        recording = Some((Instant::now(), false, None));
                        c.overlay_label("Listening");
                        emit(json!({"ev": "voice", "on": voice, "recording": true}));
                    }
                    Some(Err(e)) => emit(json!({"ev": "error", "message": e})),
                    None => emit(json!({"ev": "error", "message": "no microphone"})),
                }
            } else if let Some(r) = recording.as_mut() {
                r.0 = Instant::now() - LONGEST; // ends below
            }
        }
        if let Some((start, heard, quiet)) = recording.as_mut() {
            let pcm = mic.as_mut().map(|m| m.read()).unwrap_or_default();
            if !pcm.is_empty() {
                let n = pcm.len() / 2;
                let sum: f64 = pcm
                    .chunks_exact(2)
                    .map(|b| (i16::from_le_bytes([b[0], b[1]]) as f64).powi(2))
                    .sum();
                let rms = (sum / n.max(1) as f64).sqrt();
                if last_level_at.elapsed() >= Duration::from_millis(65) {
                    // The cloud grows with your voice while it records, as in Live.
                    let lvl = ((rms / 3500.0).clamp(0.0, 1.0) * 100.0).round() / 100.0;
                    if lvl >= 0.03 || last_level_nonzero {
                        emit(json!({"ev": "voice.level", "level": lvl}));
                        last_level_nonzero = lvl >= 0.03;
                        last_level_at = Instant::now();
                    }
                }
                if rms > SPEECH_RMS {
                    *heard = true;
                    *quiet = None;
                } else if *heard && quiet.is_none() {
                    *quiet = Some(Instant::now());
                }
                c.send_audio(&pcm)?;
            }
            let done = start.elapsed() >= LONGEST
                || (*heard && quiet.is_some_and(|q| q.elapsed() >= END_PAUSE))
                || (!*heard && start.elapsed() >= NOTHING_SAID);
            if done {
                let said = *heard;
                recording = None;
                if let Some(m) = mic.as_mut() {
                    m.stop();
                }
                if said {
                    c.end_audio()?;
                    c.overlay_label("Thinking");
                } else {
                    c.finish_overlay(false);
                }
                emit(json!({"ev": "voice", "on": voice, "recording": false, "heard": said}));
            }
        }
        // Frames only while something runs (and a moment after, for the
        // brain's last look); then the capture closes.
        let active = task.is_some() || live || recording.is_some() || !c.pending_confirms().is_empty();
        if active {
            idle_since = None;
        } else if idle_since.is_none() {
            idle_since = Some(Instant::now());
        }
        let busy = active || idle_since.is_some_and(|t| t.elapsed() < Duration::from_secs(3));
        if busy {
            let interval = if c.settling() { SETTLE_INTERVAL } else { FRAME_INTERVAL };
            if last_frame.is_none_or(|t| t.elapsed() >= interval) {
                c.capture_once()?;
                last_frame = Some(Instant::now());
                paused = false;
            }
        } else if !paused {
            c.pause_capture();
            paused = true;
        }
    };
    finish_serve(c, &mut mic, live, result)
}

fn finish_serve<T: Transport>(
    c: &mut Client<T>,
    mic: &mut Option<Box<dyn crate::backend::Microphone>>,
    live: bool,
    result: Result<(), String>,
) -> Result<(), String> {
    if let Some(m) = mic.as_mut() {
        m.stop();
    }
    if live {
        let _ = c.stop_live();
    }
    c.pause_capture();
    result
}

/// Session log lines for the terminal, each with `prefix`. A run whose
/// target stays hidden logs the same refusal on every capture, so repeats
/// in a row print once with a count.
pub fn log_lines(prefix: &str, log: impl IntoIterator<Item = String>) -> Vec<String> {
    let mut runs: Vec<(String, usize)> = Vec::new();
    for line in log {
        match runs.last_mut() {
            Some((last, n)) if *last == line => *n += 1,
            _ => runs.push((line, 1)),
        }
    }
    runs.into_iter()
        .map(|(line, n)| match n {
            1 => format!("{prefix}: {line}"),
            n => format!("{prefix}: {line} (x{n})"),
        })
        .collect()
}

/// Answer the brain until the task ends. `Ok` when it is done or the user
/// pressed Esc twice (their own stop, reported as a line); an error when the
/// brain stopped it or `budget` ran out. Polls take the remaining budget, so a
/// huge `--seconds` never overflows an `Instant`.
const FRAME_INTERVAL: Duration = Duration::from_millis(250);

/// Echo: audio crosses the service pipe as hex (JSON lines).
fn hex_bytes(s: &str) -> Option<Vec<u8>> {
    if s.len() % 2 != 0 {
        return None;
    }
    (0..s.len())
        .step_by(2)
        .map(|i| u8::from_str_radix(s.get(i..i + 2)?, 16).ok())
        .collect()
}

fn hex_string(b: &[u8]) -> String {
    const DIGITS: &[u8; 16] = b"0123456789abcdef";
    let mut s = String::with_capacity(b.len() * 2);
    for &x in b {
        s.push(DIGITS[(x >> 4) as usize] as char);
        s.push(DIGITS[(x & 15) as usize] as char);
    }
    s
}

#[cfg(test)]
mod echo_hex_tests {
    #[test]
    fn audio_hex_round_trips() {
        let pcm: Vec<u8> = (0..=255).collect();
        assert_eq!(super::hex_bytes(&super::hex_string(&pcm)).unwrap(), pcm);
        assert!(super::hex_bytes("abc").is_none());
        assert!(super::hex_bytes("zz").is_none());
    }
}
/// Echo: grabs while the screen settles after a batch (Session::settling).
const SETTLE_INTERVAL: Duration = Duration::from_millis(30);

fn wait_for_task<T: Transport>(
    c: &mut Client<T>,
    budget: Duration,
    mut elapsed: impl FnMut() -> Duration,
) -> Result<(), String> {
    let mut last_frame = Duration::ZERO;
    loop {
        let remaining = budget.saturating_sub(elapsed());
        if remaining.is_zero() {
            break;
        }
        c.poll_user()?;
        if c.stopped() {
            return Ok(());
        }
        let poll = if c.settling() {
            SETTLE_INTERVAL
        } else {
            Duration::from_millis(100)
        };
        let event = c.pump(remaining.min(poll))?;
        if c.stopped() {
            return Ok(()); // Esc twice while a batch ran
        }
        match event {
            Some(BrainEvent::TaskUpdated(t)) => match t.state.as_str() {
                "done" => return Ok(()),
                "stopped" => return Err("task stopped".into()),
                _ => {}
            },
            // The brain refused the request before any task existed: no task
            // will ever end, so stop now with its words instead of waiting
            // out --seconds and saying "timed out".
            Some(BrainEvent::Error(e)) if REFUSED_REQUEST.contains(&e.code.as_str()) => return Err(e.message),
            _ => {}
        }
        // A read can cross both the refresh interval and the task timeout.
        let now = elapsed();
        if now >= budget {
            break;
        }
        // Echo: up to 4 frames a second, as the macOS client (maxFPS 4);
        // the backend sends unchanged pictures only once a second.
        let interval = if c.settling() { SETTLE_INTERVAL } else { FRAME_INTERVAL };
        if now.saturating_sub(last_frame) >= interval {
            c.capture_once()?;
            last_frame = elapsed();
        }
    }
    Err(TASK_TIMEOUT.into())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn log_lines_prefix_each_line_and_count_repeats() {
        // public #907: a hidden Private-mode target logs one refusal per
        // capture; the exit print says it once with a count.
        let log = [
            "no frame: NoTargetWindow",
            "no frame: NoTargetWindow",
            "brain error x: y",
            "no frame: NoTargetWindow",
        ];
        assert_eq!(
            log_lines("log", log.map(String::from)),
            [
                "log: no frame: NoTargetWindow (x2)",
                "log: brain error x: y",
                "log: no frame: NoTargetWindow",
            ]
        );
        assert!(log_lines("capture", Vec::new()).is_empty());
    }

    #[test]
    fn a_session_with_an_owner_token_needs_the_brains_matching_proof() {
        use crate::protocol::{encode, ev};
        use crate::transport::{Incoming, mem_pair};
        use serde_json::{Value, json};

        let token = "k".repeat(64);
        // `answer`: what the brain puts in owner_proof for the nonce it got.
        let start = |answer: fn(&str, &str) -> Option<String>| {
            let (transport, mut brain) = mem_pair();
            let brain_token = token.clone();
            let brain_side = std::thread::spawn(move || {
                let Ok(Some(Incoming::Text(create))) = brain.recv(Duration::from_secs(5)) else {
                    panic!("no session.create");
                };
                let create: Value = serde_json::from_str(&create).unwrap();
                let data = &create["data"];
                let nonce = data["owner_nonce"].as_str().unwrap().to_string();
                assert_eq!(nonce.len(), 64);
                assert_eq!(
                    data["owner_proof"].as_str().unwrap(),
                    owner::proof(&brain_token, owner::Role::App, &nonce),
                    "the client proves the token, never sends it"
                );
                assert!(!create.to_string().contains(&brain_token));
                let mut created = json!({"session": "s_1", "brain": "test"});
                if let Some(p) = answer(&brain_token, &nonce) {
                    created["owner_proof"] = p.into();
                }
                brain
                    .send_text(encode(ev::SESSION_CREATED, Some("s_1"), 0.0, 1, &created))
                    .unwrap();
            });
            let mut cfg = ClientConfig::new("test");
            cfg.owner_token = Some(token.clone());
            let mut c = Client::new(cfg, transport, fakes::backends(None).0);
            let result = c.start(Duration::from_secs(5)).map(|_| ());
            brain_side.join().unwrap();
            result
        };
        assert_eq!(start(|t, n| Some(owner::proof(t, owner::Role::Brain, n))), Ok(()));
        let not_ours = Err(crate::session::NOT_OURS.to_string());
        assert_eq!(start(|_, _| None), not_ours, "a brain without the token");
        // The app's proof sent back (a replay) is not the brain's.
        assert_eq!(start(|t, n| Some(owner::proof(t, owner::Role::App, n))), not_ours);
    }

    #[test]
    fn nothing_the_brain_sends_before_its_proof_is_acted_on() {
        use crate::protocol::{encode, ev};
        use crate::transport::{Incoming, mem_pair};
        use serde_json::{Value, json};

        let token = "k".repeat(64);
        let (transport, mut brain) = mem_pair();
        let brain_token = token.clone();
        let brain_side = std::thread::spawn(move || {
            let Ok(Some(Incoming::Text(create))) = brain.recv(Duration::from_secs(5)) else {
                panic!("no session.create");
            };
            let create: Value = serde_json::from_str(&create).unwrap();
            let nonce = create["data"]["owner_nonce"].as_str().unwrap().to_string();
            // Before session.created: a click, an element query and a
            // confirmation. A brain that is not ours must not get any of them run.
            let click = json!({"cmds": [{"cmd_id": "c_1", "line": "click 10 10", "mode": "background"}]});
            brain
                .send_text(encode(ev::COMMANDS, Some("s_1"), 0.0, 1, &click))
                .unwrap();
            let query = json!({"query_id": "q_1"});
            brain
                .send_text(encode(ev::AX_QUERY, Some("s_1"), 0.0, 2, &query))
                .unwrap();
            let confirm = json!({"confirm_id": "k_1", "summary": "send it", "countdown_s": 5.0});
            brain
                .send_text(encode(ev::CONFIRM_REQUEST, Some("s_1"), 0.0, 3, &confirm))
                .unwrap();
            let proof = owner::proof(&brain_token, owner::Role::Brain, &nonce);
            let created = json!({"session": "s_1", "brain": "test", "owner_proof": proof});
            brain
                .send_text(encode(ev::SESSION_CREATED, Some("s_1"), 0.0, 4, &created))
                .unwrap();
            // Everything the client sent after its session.create.
            let mut sent = Vec::new();
            while let Ok(Some(Incoming::Text(t))) = brain.recv(Duration::from_millis(300)) {
                sent.push(t);
            }
            sent
        });
        let (backends, h) = fakes::backends(Some(FAKE_TARGET));
        let mut cfg = ClientConfig::new("test");
        cfg.owner_token = Some(token);
        cfg.mode = Mode::Background;
        cfg.confirm = crate::safety::ConfirmPolicy::Approve;
        let mut c = Client::new(cfg, transport, backends);
        let created = c.start(Duration::from_secs(5)).unwrap();
        assert_eq!(created.session, "s_1");
        drop(c);
        let sent = brain_side.join().unwrap();
        assert!(sent.is_empty(), "nothing went back to the brain: {sent:?}");
        assert!(h.posted.borrow().is_empty(), "no input was posted");
        assert!(h.ax_reads.borrow().is_empty(), "no element table was read");
    }

    #[test]
    fn a_brain_that_serves_another_freefall_is_named_plainly() {
        use crate::session::ANOTHER_FREEFALL;
        assert_eq!(exit_code(Err(ANOTHER_FREEFALL.into())), ANOTHER_FREEFALL_EXIT);
        assert_eq!(exit_code(Err("cannot reach the brain: refused".into())), 1);
    }

    fn s(v: &[&str]) -> Vec<String> {
        v.iter().map(|x| x.to_string()).collect()
    }

    /// What a stub brain received: frames, and the kinds of text messages.
    struct Received {
        frames: usize,
        kinds: Vec<String>,
    }

    /// A WebSocket brain on a free loopback port that answers
    /// `session.created` with `created` and ends any task at once.
    fn stub_brain(created: serde_json::Value) -> (String, std::thread::JoinHandle<Received>) {
        use crate::protocol::{encode, ev};
        use tungstenite::Message;

        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let url = format!("ws://{}/v1/session", listener.local_addr().unwrap());
        let handle = std::thread::spawn(move || {
            let (stream, _) = listener.accept().unwrap();
            stream.set_read_timeout(Some(Duration::from_secs(10))).unwrap();
            let mut ws = tungstenite::accept(stream).unwrap();
            let mut got = Received {
                frames: 0,
                kinds: Vec::new(),
            };
            while let Ok(msg) = ws.read() {
                match msg {
                    Message::Binary(_) => got.frames += 1,
                    Message::Text(text) => {
                        let v: serde_json::Value = serde_json::from_str(&text).unwrap();
                        let kind = v["type"].as_str().unwrap_or_default().to_string();
                        let reply = match kind.as_str() {
                            ev::SESSION_CREATE => Some(encode(ev::SESSION_CREATED, Some("s_1"), 0.0, 1, &created)),
                            ev::INPUT_TEXT_APPEND => {
                                let task = serde_json::json!({"task_id": 1, "state": "done", "title": "t"});
                                Some(encode(ev::TASK_UPDATED, Some("s_1"), 1.0, 2, &task))
                            }
                            _ => None,
                        };
                        got.kinds.push(kind);
                        if let Some(reply) = reply {
                            ws.send(Message::text(reply)).unwrap();
                        }
                    }
                    Message::Close(_) => break,
                    _ => {}
                }
            }
            got
        });
        (url, handle)
    }

    fn anthropic_brain() -> serde_json::Value {
        serde_json::json!({
            "session": "s_1", "brain": "freefall/0.2",
            "provider": "anthropic:claude-sonnet-5", "decider": "local", "stt": "off", "voice_local": false
        })
    }

    /// The hooks of a real run, with a consent gate that answers `answers`
    /// in order and records each question.
    fn real_hooks(
        path: &std::path::Path,
        answers: &[Option<&str>],
    ) -> (RunHooks, std::rc::Rc<std::cell::RefCell<Vec<String>>>) {
        let asked = std::rc::Rc::new(std::cell::RefCell::new(Vec::new()));
        let log = asked.clone();
        let mut answers: Vec<Option<String>> = answers.iter().rev().map(|a| a.map(String::from)).collect();
        let gate = consent::Gate::new(
            Some(path.to_path_buf()),
            false,
            Box::new(move |q: &str| {
                log.borrow_mut().push(q.to_string());
                answers.pop().flatten()
            }),
        );
        let hooks = RunHooks {
            consent: Some(gate),
            ..RunHooks::fake()
        };
        (hooks, asked)
    }

    fn consent_file(name: &str) -> std::path::PathBuf {
        let dir = std::env::temp_dir().join(format!("freefall-runner-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        dir.join(consent::FILE)
    }

    #[test]
    fn a_bare_launch_connects_and_sends_no_frame() {
        // The Linux menu entry runs `freefall` with no arguments: it used to
        // send one full-screen frame before looking at --text.
        let (url, brain) = stub_brain(anthropic_brain());
        let a = parse_args(&s(&["--brain", &url])).unwrap();
        let path = consent_file("bare");
        let (hooks, asked) = real_hooks(&path, &[]);
        let mut out = Vec::new();
        run_with_output("test", &a, fakes::backends(None).0, hooks, |l| out.push(l)).unwrap();
        let got = brain.join().unwrap();
        assert_eq!(got.frames, 0, "{out:?}");
        assert_eq!(got.kinds, [crate::protocol::ev::SESSION_CREATE]);
        assert!(
            out.iter().any(|l| l.starts_with("connected, no screen sent")),
            "{out:?}"
        );
        assert!(asked.borrow().is_empty(), "nothing to consent to");
    }

    #[test]
    fn a_real_run_names_the_recipients_and_waits_for_a_yes_before_the_first_frame() {
        let path = consent_file("ask");
        let args = |url: &str| parse_args(&s(&["--brain", url, "--text", "hi", "--seconds", "5"])).unwrap();

        // No one answers (no terminal): no frame, no request.
        let (url, brain) = stub_brain(anthropic_brain());
        let (hooks, asked) = real_hooks(&path, &[None]);
        let err = run_with_output("test", &args(&url), fakes::backends(None).0, hooks, |_| {}).unwrap_err();
        let got = brain.join().unwrap();
        assert!(err.starts_with("no screen sent"), "{err}");
        assert_eq!(got.frames, 0);
        assert_eq!(got.kinds, [crate::protocol::ev::SESSION_CREATE]);
        assert!(asked.borrow()[0].contains("to Anthropic"), "{:?}", asked.borrow());
        assert!(!path.exists());

        // Enter: the frame and the request go out, and the yes is kept.
        let (url, brain) = stub_brain(anthropic_brain());
        let (hooks, _) = real_hooks(&path, &[Some("\n")]);
        let mut out = Vec::new();
        run_with_output("test", &args(&url), fakes::backends(None).0, hooks, |l| out.push(l)).unwrap();
        let got = brain.join().unwrap();
        assert!(got.frames >= 1, "{out:?}");
        assert!(out.contains(&"consent: accepted for Anthropic".to_string()), "{out:?}");

        // The same recipients on the next run: no question.
        let (url, brain) = stub_brain(anthropic_brain());
        let (hooks, asked) = real_hooks(&path, &[]);
        run_with_output("test", &args(&url), fakes::backends(None).0, hooks, |_| {}).unwrap();
        assert!(brain.join().unwrap().frames >= 1);
        assert!(asked.borrow().is_empty());

        // A hosted safety check adds OpenAI: ask again before any frame.
        let mut more = anthropic_brain();
        more["decider"] = "openai:gpt-6-luna".into();
        let (url, brain) = stub_brain(more);
        let (hooks, asked) = real_hooks(&path, &[Some("n\n")]);
        let err = run_with_output("test", &args(&url), fakes::backends(None).0, hooks, |_| {}).unwrap_err();
        assert_eq!(err, "no screen sent: you did not accept");
        assert_eq!(brain.join().unwrap().frames, 0);
        assert!(asked.borrow()[0].contains("OpenAI is new"), "{:?}", asked.borrow());
        let _ = std::fs::remove_dir_all(path.parent().unwrap());
    }

    #[test]
    fn yes_is_a_flag() {
        assert!(parse_args(&s(&["--yes"])).unwrap().yes);
        assert!(!parse_args(&s(&[])).unwrap().yes);
    }

    #[test]
    fn a_refused_request_ends_at_once_with_the_brains_words() {
        use crate::protocol::{encode, ev};
        use crate::transport::mem_pair;
        use serde_json::json;

        let cases = [
            (
                "freefall-windows/0.2",
                "missing_key",
                "No key for OpenRouter. Run setx OPENROUTER_API_KEY <your key> in a terminal, then start Freefall again.",
            ),
            (
                "freefall-linux/0.2",
                "missing_key",
                "No key for OpenRouter. Run export OPENROUTER_API_KEY=<your key>, then start Freefall from that terminal.",
            ),
            (
                "freefall-linux/0.2",
                "dry_run_only",
                "The demo model only runs in dry run.",
            ),
        ];
        for (client, code, message) in cases {
            let (transport, mut brain) = mem_pair();
            let mut c = Client::new(ClientConfig::new(client), transport, fakes::backends(None).0);
            let created = json!({"session": "s_1", "brain": "test"});
            brain
                .send_text(encode(ev::SESSION_CREATED, Some("s_1"), 0.0, 1, &created))
                .unwrap();
            c.start(Duration::from_secs(1)).unwrap();
            let error = json!({"code": code, "message": message});
            brain.send_text(encode(ev::ERROR, Some("s_1"), 1.0, 2, &error)).unwrap();
            // The clock stands still for a few reads: without the fix the
            // loop waits out the whole budget and says "timed out".
            let budget = Duration::from_secs(30);
            let mut clock = [0, 0, 0, 0].into_iter().map(Duration::from_secs);
            let outcome = wait_for_task(&mut c, budget, || clock.next().unwrap_or(budget));
            assert_eq!(outcome, Err(message.to_string()), "{client} {code}");
        }
    }

    #[test]
    fn live_mode_takes_its_own_options_and_no_text() {
        let a = parse_args(&s(&["--live", "--live-provider", "fake:fixture", "--speak"])).unwrap();
        assert!(a.live && a.speak);
        assert_eq!(a.live_provider.as_deref(), Some("fake:fixture"));
        assert!(!parse_args(&s(&["--live"])).unwrap().speak, "silent unless asked");
        assert!(parse_args(&s(&["--live", "--text", "hi"])).is_err());
    }

    #[test]
    fn refresh_only_while_the_task_is_pending() {
        use crate::protocol::{encode, ev};
        use crate::transport::mem_pair;
        use serde_json::json;

        let check = |states: &[&str], seconds, expected, frames| {
            let (transport, mut brain) = mem_pair();
            let (backends, h) = fakes::backends(Some(FAKE_TARGET));
            let mut cfg = ClientConfig::new("test");
            cfg.scope = CaptureScope::Private {
                display: 1,
                binding: FAKE_TARGET,
                name: "Fixture".into(),
            };
            let mut c = Client::new(cfg, transport, backends);
            let created = json!({"session": "s_1", "brain": "test"});
            brain
                .send_text(encode(ev::SESSION_CREATED, Some("s_1"), 0.0, 1, &created))
                .unwrap();
            c.start(Duration::from_secs(1)).unwrap();
            c.capture_once().unwrap();
            for (i, state) in states.iter().enumerate() {
                let task = json!({"task_id": 1, "state": state, "title": "test"});
                brain
                    .send_text(encode(ev::TASK_UPDATED, Some("s_1"), 1.0, i as u64 + 2, &task))
                    .unwrap();
            }
            // The first read reaches the one-second refresh boundary.
            let budget = Duration::from_secs(seconds);
            let mut clock = [0, 1, 1, 1].into_iter().map(Duration::from_secs);
            let outcome = wait_for_task(&mut c, budget, || clock.next().unwrap_or(budget));
            assert_eq!(outcome, expected);
            assert_eq!(*h.grabs.borrow(), frames);
            assert_eq!(h.ax_reads.borrow().len(), frames as usize);
        };
        check(&["done"], u64::MAX, Ok(()), 1);
        check(&["stopped"], 2, Err("task stopped".into()), 1);
        check(&["active"], 1, Err(TASK_TIMEOUT.into()), 1);
        check(&["active", "done"], 2, Ok(()), 2);
    }

    #[test]
    fn dry_run_is_the_default_and_drive_parses() {
        let a = parse_args(&s(&["--fake", "--text", "hi"])).unwrap();
        assert_eq!(
            (a.mode, a.fake, a.brain.as_str()),
            (Mode::DryRun, true, DEFAULT_BRAIN_URL)
        );
        assert!(parse_args(&s(&["--text", "  "])).is_err());
        // Drive parses; run_with_output refuses it without the owner token.
        assert_eq!(parse_args(&s(&["--mode", "drive"])).unwrap().mode, Mode::Drive);
        assert!(
            parse_args(&s(&["--mode", "background"]))
                .unwrap_err()
                .contains("--private"),
            "full screen binds no app, so background could never act"
        );
        for mode in ["dry-run", "guide"] {
            assert!(parse_args(&s(&["--mode", mode])).is_ok(), "{mode} needs no --private");
        }
        assert!(parse_args(&s(&["--mode"])).is_err());
        assert!(parse_args(&s(&["--bogus"])).is_err());
        assert_eq!(
            parse_args(&s(&["--mode", "background", "--private", "FixtureApp"]))
                .unwrap()
                .private
                .as_deref(),
            Some("FixtureApp")
        );
    }
}
