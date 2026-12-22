//! One client session with the brain: send frames and element tables, run the
//! brain's commands through the mode gate, answer confirmations and queries.
//!
//! Defaults are the safe ones: dry-run mode (plan, post nothing), full-screen
//! capture unless the user picks Private mode, confirmations denied by a
//! client without UI, Esc twice stops everything.

use std::collections::VecDeque;
use std::time::{Duration, Instant};

use serde::Serialize;
use serde_json::{Value, json};

use crate::backend::{AxAction, Backends};
use crate::lines::{self, Line};
use crate::media::{self, MediaKind};
use crate::owner;
use crate::plan::{self, Mapping};
use crate::privacy::{self, CaptureScope, FrameGuard, TargetBinding, WindowInfo};
use crate::protocol::*;
use crate::safety::{self, ConfirmAnswer, ConfirmPolicy, Confirmer, Decision, InputArbiter, PendingConfirm, UserEvent};
use crate::transport::{Incoming, Transport};

#[derive(Debug, Clone)]
pub struct ClientConfig {
    /// `client` in session.create, e.g. "freefall-windows/0.2".
    pub client_name: String,
    pub mode: Mode,
    pub scope: CaptureScope,
    pub drive_consent: bool,
    pub confirm: ConfirmPolicy,
    /// `platform` in session.create (macos, windows, linux): the brain plans
    /// ctrl shortcuts on Windows and Linux. From the client name by default.
    pub platform: Option<String>,
    /// The token the launcher started the brain with. Set: `start` sends
    /// the owner proof and fails unless the brain proves the same token, so
    /// nothing is captured for a program that only holds the port.
    pub owner_token: Option<String>,
}

impl ClientConfig {
    pub fn new(client_name: &str) -> Self {
        ClientConfig {
            client_name: client_name.to_string(),
            mode: Mode::DryRun,
            scope: CaptureScope::FullScreen { display: 1 },
            drive_consent: false,
            confirm: ConfirmPolicy::Deny,
            platform: platform_of(client_name).map(str::to_string),
            owner_token: None,
        }
    }
}

/// `start` with an owner token, when the brain did not prove it holds it.
pub const NOT_OURS: &str = "brain not verified: the program at the brain's address did not prove it is the brain \
     this launch started, so nothing was sent. Another program may hold the port; close Freefall and start it again";

/// The brain's close reason when it serves only the app that started it
/// (in the brain's server/__init__.py).
const OWNER_ONLY_REASON: &str = "serves only the app that started it";

/// Said instead of a bare close when another Freefall's brain holds the port.
pub const ANOTHER_FREEFALL: &str = "another Freefall is running, and its brain serves only the Freefall that started it, \
     so this run sent nothing. Close that Freefall first (on Windows, the \"Freefall brain\" window on the taskbar), \
     then start Freefall again";

fn closed(reason: Option<String>) -> String {
    match reason {
        Some(r) => format!("brain closed the session: {r}"),
        None => "brain closed the session".into(),
    }
}

/// A session refused because another Freefall started the brain gets the
/// plain words; any other error stays as it is.
fn another_freefall(error: String) -> String {
    if error.contains(OWNER_ONLY_REASON) {
        ANOTHER_FREEFALL.into()
    } else {
        error
    }
}

/// Drains the user's input since the last call (the OS monitor).
pub type UserMonitor = Box<dyn FnMut() -> Vec<UserEvent>>;

// Echo: settled frames arrive every 30 ms, so 16 lasted under a second while a
// line waited for focus (2 s): its frame was gone ("no_frame_mapping").
const KEEP_FRAMES: usize = 128;
/// Echo: agent voice chunks kept for the player (oldest dropped past this).
const VOICE_OUT_MAX: usize = 400;
/// Echo: after a batch's input, the screen counts as settled once it held
/// still this long after changing...
const SETTLE_QUIET_S: f64 = 0.06;
/// ...or once it did not change at all for this long...
const SETTLE_FIRST_S: f64 = 0.18;
/// ...and at the latest this long after the batch (a video keeps changing).
const SETTLE_MAX_S: f64 = 0.85;
/// Changes smaller than this share of the frame (a blinking caret) are
/// not the screen moving; small UI updates (Explorer rename box, menus) count.
const SETTLE_SMALL_SHARE: f64 = 0.001;
/// Exact changed-pixel threshold (0.05% = ~460 px at 1280x720) when the capture
/// backend reports `changed_pixels`. Filters sparse 2-100 px desktop noise
/// whose bounding box can span 20-35% of the screen, while still treating real
/// UI updates (selections, rename boxes, menus, dialogs) as real movement.
const SETTLE_SMALL_PIXEL_SHARE: f64 = 0.0005;

/// Echo: watching the screen settle after a batch's input.
#[derive(Debug, Clone, Copy)]
struct Settle {
    start: f64,
    last_change: f64,
    changed: bool,
}
const KEEP_TABLES: usize = 8;

/// Echo: how long after a command every frame carries the focus report.
const REPORT_AFTER_CMD_S: f64 = 3.0;
const POINTER_REFUSAL_HINT: &str =
    "Background pointer input refused. Check that the requested point is inside the target window and unobstructed.";
const KEYBOARD_REFUSAL_HINT: &str = "Background keyboard/text input refused. Check that the target window is still open and the intended field is selected.";

struct InputRefusal {
    cmd_id: String,
    hint: &'static str,
}

/// Only attribute refusals when the plan identifies exactly one input family.
fn refusal_hint(events: &[plan::PlannedEvent]) -> Option<&'static str> {
    let (mut pointer, mut keys) = (false, false);
    for e in events {
        match e {
            plan::PlannedEvent::MouseMove { .. }
            | plan::PlannedEvent::MouseDown { .. }
            | plan::PlannedEvent::MouseUp { .. }
            | plan::PlannedEvent::Scroll { .. } => pointer = true,
            plan::PlannedEvent::KeyDown { .. }
            | plan::PlannedEvent::KeyUp { .. }
            | plan::PlannedEvent::Unicode { .. } => keys = true,
            plan::PlannedEvent::Sleep { .. } => {}
        }
    }
    match (pointer, keys) {
        (true, false) => Some(POINTER_REFUSAL_HINT),
        (false, true) => Some(KEYBOARD_REFUSAL_HINT),
        _ => None,
    }
}

pub struct Client<T: Transport> {
    pub cfg: ClientConfig,
    t: T,
    b: Backends,
    started: Instant,
    ids: u64,
    pub session: Option<String>,
    seq: u32,
    frames: VecDeque<(u32, Mapping, Vec<WindowInfo>)>,
    guard: FrameGuard,
    /// Element tables sent, with the app each one was read from (Echo: in
    /// full screen that is the app in front when it was read).
    tables: VecDeque<(String, TargetBinding, Vec<AxElement>)>,
    last_table: Option<(TargetBinding, Vec<AxElement>, [u32; 2])>,
    table_serial: u32,
    arbiter: InputArbiter,
    thinking: bool,
    live_work: bool,
    /// The mouse movement that was under way when the task began (`safety::Hand`).
    hand: Option<safety::Hand>,
    /// Suppress Live commands already in transit until the brain acknowledges stop.
    awaiting_pause: bool,
    /// Commands not finished yet, the running one first.
    queue: VecDeque<WireCommand>,
    /// When the `wait` at the front of the queue is over.
    wake: Option<Instant>,
    /// The command the on-screen companion has already flown to.
    flown: Option<String>,
    /// Results not sent yet.
    finished: Vec<CommandResult>,
    stopped: bool,
    /// The OS user-input monitor (low-level hooks on Windows), polled between
    /// brain messages and before every command, so takeover and Esc twice
    /// fire while a batch runs.
    monitor: Option<UserMonitor>,
    /// Echo: names what the user clicks while `watching` (`user.watch`).
    watcher: Option<Box<dyn crate::backend::Watcher>>,
    watching: bool,
    /// Echo: shows confirmations to the user (None: `cfg.confirm` answers).
    confirmer: Option<Box<dyn Confirmer>>,
    /// Echo: the on-screen companion (None: nothing drawn).
    overlay: Option<Box<dyn crate::overlay::Overlay>>,
    /// Echo: questions on screen, by confirm_id, until answered.
    pending: Vec<(String, Box<dyn PendingConfirm>)>,
    /// Successful pointer posts for --serve, drained after each pump.
    pub action_points: Option<Vec<Value>>,
    /// Echo: on: a question about a point on the screen comes with a picture of it.
    pub show_targets: bool,
    /// The newest one: which question, a JPEG in base64, and the point in it (0 to 1).
    pub target_picture: Option<(String, String, [f64; 2])>,
    /// Echo: confirmations settled so far: (confirm_id, approved, by), by is
    /// "pc", "timeout", "phone" or "stop" (for the Echo bridge's confirm.resolved).
    pub confirms: Vec<(String, bool, String)>,
    /// Local-only notes (never sent to the brain or a model).
    pub log: Vec<String>,
    pub said: Vec<String>,
    pub labels: Vec<String>,
    pub results: Vec<CommandResult>,
    /// Echo: the focus (role, title) last sent in client.state; None until
    /// the first report. A frame whose focus differs sends a new report.
    last_focus: Option<(TargetBinding, Option<(String, String)>)>,
    /// Echo: the last command after which the app was seen to have handled
    /// the input (settle_input). Focus read later, with no newer command
    /// run, is at least as fresh, so it is reported settled too.
    settled_after: Option<String>,
    /// Last monotonic timestamp of a focus report poll (throttles empty-frame UIA RPCs).
    last_focus_poll_at: f64,
    settle: Option<Settle>,
    audio_seq: u32,
    /// Echo: the last live.state from the brain.
    pub live: Option<brain::LiveState>,
    /// Echo: agent voice (PCM16 24 kHz mono) not yet taken by a player.
    pub voice_out: std::collections::VecDeque<Vec<u8>>,
    /// Local Windows diagnostics, kept separate from the session log and wire results.
    refusals: Vec<InputRefusal>,
}

fn window_at(windows: &[WindowInfo], x: f64, y: f64) -> Option<&WindowInfo> {
    windows.iter().find(|w| {
        let [left, top, width, height] = w.rect;
        w.on_screen && x >= left && x < left + width && y >= top && y < top + height
    })
}

impl<T: Transport> Client<T> {
    pub fn new(cfg: ClientConfig, t: T, b: Backends) -> Self {
        let guard = FrameGuard::new(&cfg.scope);
        Client {
            cfg,
            t,
            b,
            started: Instant::now(),
            ids: 0,
            session: None,
            seq: 0,
            frames: VecDeque::new(),
            guard,
            tables: VecDeque::new(),
            last_table: None,
            table_serial: 0,
            arbiter: InputArbiter::new(),
            thinking: false,
            live_work: false,
            hand: None,
            awaiting_pause: false,
            queue: VecDeque::new(),
            wake: None,
            flown: None,
            finished: Vec::new(),
            stopped: false,
            monitor: None,
            watcher: None,
            watching: false,
            confirmer: None,
            overlay: None,
            pending: Vec::new(),
            action_points: None,
            show_targets: false,
            target_picture: None,
            confirms: Vec::new(),
            log: Vec::new(),
            said: Vec::new(),
            labels: Vec::new(),
            results: Vec::new(),
            last_focus: None,
            settled_after: None,
            last_focus_poll_at: -1.0,
            settle: None,
            audio_seq: 0,
            live: None,
            voice_out: std::collections::VecDeque::new(),
            refusals: Vec::new(),
        }
    }

    pub fn now(&self) -> f64 {
        self.started.elapsed().as_secs_f64()
    }

    pub fn stopped(&self) -> bool {
        self.stopped
    }

    fn send(&mut self, kind: &str, data: &impl Serialize) -> Result<(), String> {
        self.ids += 1;
        let text = encode(kind, self.session.as_deref(), self.now(), self.ids, data);
        self.t.send_text(text)
    }

    fn binding(&self) -> Option<TargetBinding> {
        self.cfg.scope.binding()
    }

    /// The app whose elements go to the brain: the bound target, or (Echo)
    /// in a full-screen session that acts, the app in front. The whole
    /// screen is shared there already, and secure fields stay out of every
    /// table. A full-screen dry run reads no app, as upstream.
    fn table_target(&self) -> Option<TargetBinding> {
        match &self.cfg.scope {
            CaptureScope::Private { binding, .. } => Some(*binding),
            CaptureScope::FullScreen { .. } if self.cfg.mode == Mode::DryRun => None,
            CaptureScope::FullScreen { .. } => self.b.probe.frontmost(),
        }
    }

    /// Send `session.create` and wait for `session.created`.
    pub fn start(&mut self, timeout: Duration) -> Result<SessionCreated, String> {
        let mut modes = vec![Mode::DryRun];
        if self.cfg.mode != Mode::DryRun {
            modes.push(self.cfg.mode);
        }
        let target_app = match &self.cfg.scope {
            CaptureScope::Private { name, .. } => Some(name.clone()),
            CaptureScope::FullScreen { .. } => None,
        };
        let mut capabilities = vec![CAPABILITIES[0].to_string()];
        if target_app.is_some() {
            capabilities.push(CAPABILITIES[1].to_string()); // element tables need a bound target
        }
        if self.overlay.as_ref().is_some_and(|o| o.supports_draw())
            && matches!(self.cfg.mode, Mode::Drive | Mode::Guide)
        {
            capabilities.push("draw".into());
        }
        if self.b.input.can_open() {
            capabilities.push("open".to_string()); // Echo: the brain offers `open "Name"`
        }
        // Echo: frames after a batch are marked settled when the screen rests.
        if self.b.capture.supports_crop() {
            capabilities.push(ev::CROP_QUERY.into());
        }
        capabilities.push("settled".to_string());
        if self.can_watch() {
            capabilities.push(ev::USER_WATCH.into());
        }
        if self.can_front() {
            capabilities.push(ev::WINDOW_FRONT.into());
        }
        // The brain uses the first display until the frame metadata arrives.
        let mut displays = self.b.capture.displays();
        if self.cfg.platform.as_deref() == Some("windows")
            && let CaptureScope::Private { display, .. } = self.cfg.scope
            && let Some(index) = displays.iter().position(|d| d.id == display)
        {
            displays[..=index].rotate_right(1);
        }
        let mut create = SessionCreate {
            client: self.cfg.client_name.clone(),
            displays,
            modes,
            mode: self.cfg.mode,
            input_backend: if self.cfg.mode.posts_nothing() {
                "dry-run".into()
            } else {
                self.b.input.name().into()
            },
            target_app,
            capabilities,
            drive_consent: (self.cfg.mode == Mode::Drive).then_some(self.cfg.drive_consent),
            platform: self.cfg.platform.clone(),
            owner_nonce: None,
            owner_proof: None,
        };
        let mut expected = None;
        if let Some(token) = &self.cfg.owner_token {
            let nonce = owner::random_hex()?;
            create.owner_proof = Some(owner::proof(token, owner::Role::App, &nonce));
            expected = Some(owner::proof(token, owner::Role::Brain, &nonce));
            create.owner_nonce = Some(nonce);
        }
        self.send(ev::SESSION_CREATE, &create)?;
        let deadline = Instant::now() + timeout;
        let Some(expected) = expected else {
            while Instant::now() < deadline {
                let event = self.pump(deadline - Instant::now()).map_err(another_freefall)?;
                if let Some(BrainEvent::SessionCreated(c)) = event {
                    return Ok(c);
                }
            }
            return Err("no session.created from the brain".into());
        };
        // Until the brain proves the token, nothing it sends is acted on:
        // only session.created is read and every other event is dropped (no
        // command runs, no element table or confirmation reply goes out), as
        // in the Mac app. A brain started with a token closes a session that
        // does not prove it; one that does not answer is no more ours.
        while Instant::now() < deadline {
            let text = match self.t.recv(deadline - Instant::now()) {
                Ok(None) | Ok(Some(Incoming::Binary(_))) => continue,
                Ok(Some(Incoming::Text(t))) => t,
                Ok(Some(Incoming::Closed)) => {
                    let why = closed(self.t.close_reason());
                    self.stopped = true;
                    return Err(another_freefall(format!("{NOT_OURS} ({why})")));
                }
                Err(e) => {
                    self.stopped = true;
                    return Err(format!("{NOT_OURS} ({e})"));
                }
            };
            let Ok(BrainEvent::SessionCreated(c)) = BrainEvent::parse(&text) else {
                continue;
            };
            if !c.owner_proof.as_deref().is_some_and(|p| owner::matches(p, &expected)) {
                // Echo: anything else listening on the brain's port gets no
                // frame, no state and no input.
                self.stopped = true;
                return Err(NOT_OURS.into());
            }
            self.handle(&BrainEvent::SessionCreated(c.clone()))?;
            return Ok(c);
        }
        self.stopped = true;
        Err(format!("{NOT_OURS} (no session.created from the brain)"))
    }

    pub fn send_text(&mut self, text: &str) -> Result<(), String> {
        self.hand = Some(safety::Hand::started(safety::clock()));
        self.send(ev::INPUT_TEXT_APPEND, &json!({ "text": text }))
    }

    /// Echo: start Live mode: the brain streams the microphone and the
    /// screen to its realtime model. `provider` None: the brain's choice.
    /// Spoken replies only when `speak` (silent otherwise; text still shows).
    pub fn start_live(&mut self, provider: Option<&str>, speak: bool) -> Result<(), String> {
        self.send(ev::LIVE_START, &json!({ "provider": provider, "speak": speak }))
    }

    /// Echo: stop a task and keep the session (the phone's or tray's Stop).
    pub fn dismiss_task(&mut self, task_id: &Value) -> Result<(), String> {
        self.send(ev::TASK_DISMISS, &json!({ "task_id": task_id }))
    }

    /// Echo: stop capturing while the service is idle.
    pub fn pause_capture(&mut self) {
        self.b.capture.pause();
    }

    /// Echo: the end of a spoken request (push to talk); the brain
    /// transcribes the audio sent since the last end and runs it as a task.
    pub fn end_audio(&mut self) -> Result<(), String> {
        self.send(ev::INPUT_AUDIO_END, &json!({}))
    }

    /// Echo: show a state word on the companion (Listening while recording).
    pub fn overlay_label(&mut self, label: &str) {
        if let Some(o) = self.overlay.as_mut() {
            o.label(label, None);
        }
    }

    /// Echo: a typed request for the live model (one brain for typing and speech).
    pub fn live_text(&mut self, text: &str) -> Result<(), String> {
        self.hand = Some(safety::Hand::started(safety::clock()));
        self.send(ev::LIVE_TEXT, &json!({ "text": text }))
    }

    pub fn cancel_live_turn(&mut self) -> Result<(), String> {
        self.awaiting_pause = true;
        self.queue.clear();
        self.wake = None;
        self.release_input();
        self.send(ev::LIVE_CANCEL_TURN, &json!({}))
    }

    pub fn undo_live(&mut self, steps: u64) -> Result<(), String> {
        if !(1..=5).contains(&steps) {
            return Err("invalid undo steps".into());
        }
        self.send(ev::LIVE_UNDO, &json!({"steps":steps}))
    }

    pub fn stop_live(&mut self) -> Result<(), String> {
        self.send(ev::LIVE_STOP, &json!({}))
    }

    /// Echo: resume a task paused by user takeover (re-looks at current screen)
    /// using the standard `live.text` wire event so PROTOCOL.md stays unchanged.
    pub fn resume_task(&mut self) -> Result<(), String> {
        self.awaiting_pause = false;
        self.hand = Some(safety::Hand::started(safety::clock()));
        self.send(ev::LIVE_TEXT, &json!({ "text": "continue" }))
    }

    /// Echo: microphone audio, PCM16 mono 24 kHz, for Live mode.
    pub fn send_audio(&mut self, pcm: &[u8]) -> Result<(), String> {
        if pcm.is_empty() || self.stopped {
            return Ok(());
        }
        self.audio_seq = self.audio_seq.wrapping_add(1);
        let (ts, seq) = (self.now(), self.audio_seq);
        self.t.send_binary(media::encode(MediaKind::AudioIn, ts, seq, pcm))
    }

    /// Capture and send one frame if the scope allows it, then the target's
    /// element table (Private mode). Returns whether a frame was sent.
    /// Echo: true while the screen is being watched for the end of a
    /// batch's effect (the runner grabs faster meanwhile).
    pub fn settling(&self) -> bool {
        self.settle.is_some()
    }

    pub fn capture_once(&mut self) -> Result<bool, String> {
        if self.stopped || self.guard.tripped().is_some() {
            return Ok(false);
        }
        // Live layout first (#748): bounds, windows and input must agree
        // with the OS right now, not with startup coordinates.
        self.b.capture.refresh();
        let display = self.cfg.scope.display();
        let bounds = self.b.capture.display_bounds(display).ok_or("unknown display")?;
        let windows = self.b.capture.windows();
        let plan = match privacy::plan_capture(&self.cfg.scope, bounds, &windows) {
            Ok(p) => p,
            Err(why) => {
                self.log.push(format!("no frame: {why:?}"));
                return Ok(false);
            }
        };
        // Commands run in this same loop, so every input acknowledged so far
        // was posted before this instant and none during the grab.
        let window = self.b.capture.window_stamp();
        let captured = self.now();
        let finishing = self.settle.is_some_and(|s| {
            captured - s.start >= SETTLE_MAX_S
                || captured - s.last_change >= if s.changed { SETTLE_QUIET_S } else { SETTLE_FIRST_S }
        });
        if finishing {
            self.b.capture.force_next();
        }
        let frame = self.b.capture.grab(display, &plan)?;
        let total_px = (frame.width as f64 * frame.height as f64).max(1.0);
        let big_change = match (frame.changed_pixels, &frame.changed_rect) {
            (Some(px), _) => (px as f64) > SETTLE_SMALL_PIXEL_SHARE * total_px,
            (None, Some(r)) if r.len() == 4 => (r[2] * r[3]) as f64 > SETTLE_SMALL_SHARE * total_px,
            (None, Some(_)) => false,
            (None, None) => !frame.jpeg.is_empty(),
        };
        let mut settled = None;
        if let Some(s) = self.settle.as_mut() {
            if big_change {
                s.last_change = captured;
                s.changed = true;
            }
            if finishing && (!big_change || captured - s.start >= SETTLE_MAX_S) {
                settled = Some(true);
                self.settle = None;
            }
        }
        if frame.jpeg.is_empty() {
            // Echo: the backend saw no change since its last frame and the
            // heartbeat is not due. Skip redundant 33 Hz UIA GetFocusedElement()
            // polling once post-command settled focus was already reported (or
            // throttle to 5 Hz while still waiting for an app to settle), so
            // slow COM dialogs never starve the client loop.
            let after = self.results.last().map(|r| r.cmd_id.clone());
            let recent = self
                .results
                .last()
                .is_some_and(|r| self.now() - r.at < REPORT_AFTER_CMD_S);
            let already_settled = after.is_some() && after == self.settled_after;
            if recent && !already_settled && self.now() - self.last_focus_poll_at >= 0.20 {
                self.report_state(after, true)?;
            }
            return Ok(false);
        }
        if !self.guard.allow(frame.owner, self.b.probe.as_ref()) {
            self.log
                .push(format!("capture stopped: {}", self.guard.tripped().unwrap_or("guard")));
            return Ok(false);
        }
        self.seq += 1;
        let seq = self.seq;
        let size = [frame.width, frame.height];
        self.t
            .send_binary(media::encode(MediaKind::ScreenFrame, self.now(), seq, &frame.jpeg))?;
        self.b.capture.sent(display, seq, &windows);
        let private = plan.keep.is_some();
        let meta = FrameMeta {
            seq,
            width: frame.width,
            height: frame.height,
            display,
            scale: frame.width as f64 / plan.region[2],
            changed_rect: frame.changed_rect.clone(),
            region: private.then_some(plan.region),
            windows: plan.windows,
            window,
            captured: Some(captured),
            settled,
        };
        self.send(ev::FRAME_META, &meta)?;
        // Echo: the target's focus with each frame when it changed (the
        // first frame always reports), so the first turn knows it too; and
        // with every frame for a few seconds after a command ran, since the
        // brain trusts a focus report only once it came FOCUS_REPORT_LAG_S
        // (1.2 s) after the line that moved focus (an app moves focus a moment
        // after the click), and a report sent sooner is never repeated
        // otherwise.
        let after = self.results.last().map(|r| r.cmd_id.clone());
        let recent = self
            .results
            .last()
            .is_some_and(|r| self.now() - r.at < REPORT_AFTER_CMD_S);
        let already_settled = after.is_some() && after == self.settled_after;
        // Once send_results() already delivered a settled post-command focus
        // report, cap changed-frame focus polling to 4 Hz so bursty 33 Hz
        // repaints (e.g. Explorer Desktop refresh after Ctrl+Shift+N) never
        // stall the single-threaded client loop in UIA GetFocusedElement().
        if !already_settled || self.last_focus.is_none() || self.now() - self.last_focus_poll_at >= 0.25 {
            self.report_state(after, recent && !already_settled)?;
        }
        self.frames.push_back((
            seq,
            Mapping {
                region: plan.region,
                frame: size,
            },
            windows,
        ));
        while self.frames.len() > KEEP_FRAMES {
            self.frames.pop_front();
        }
        if let Some(target) = self.table_target() {
            self.send_table(target, seq, plan.region, size)?;
        }
        Ok(true)
    }

    /// Echo: what a question is about, cut from the newest frame the brain has: 320 x 180
    /// screen pixels (more on a bigger screen) around the point. None when the frame no
    /// longer shows what is there, or the user may not be asked about it here.
    fn picture_of(&mut self, r: &freefall_protocol::ConfirmRequest) -> Option<(String, String, [f64; 2])> {
        let ([x, y], seq) = (r.at?, r.seq?);
        if !self.show_targets || self.guard.tripped().is_some() {
            return None;
        }
        let of = |seq: u32| self.frames.iter().find(|(s, ..)| *s == seq).map(|(_, m, _)| *m);
        let m = of(seq)?;
        if of(self.seq)? != m || x >= m.frame[0] || y >= m.frame[1] {
            return None;
        }
        let zoom = (m.region[3] / 1080.0).clamp(1.0, 3.0);
        let side = |at: u32, want: f64, shown: f64, frame: u32| {
            let len = ((want * zoom * frame as f64 / shown).round() as u32).clamp(1, frame);
            (at.saturating_sub(len / 2).min(frame - len), len)
        };
        let (left, w) = side(x, 320.0, m.region[2], m.frame[0]);
        let (top, h) = side(y, 180.0, m.region[3], m.frame[1]);
        let part = self.b.capture.crop(self.cfg.scope.display(), self.seq, [left, top, w, h])?;
        if part.jpeg.len() > 1 << 20 || !self.guard.allow(self.cfg.scope.binding(), self.b.probe.as_ref()) {
            return None;
        }
        let place = |at: u32, start: u32, len: u32| (at as f64 + 0.5 - start as f64) / len as f64;
        Some((
            r.confirm_id.clone(),
            data_encoding::BASE64.encode(&part.jpeg),
            [place(x, left, w), place(y, top, h)],
        ))
    }

    fn send_table(&mut self, target: TargetBinding, seq: u32, region: [f64; 4], size: [u32; 2]) -> Result<(), String> {
        let tree = self.b.ax.tree(target, region, size)?;
        let (elements, truncated) = privacy::element_table(&tree, target, size);
        if self.last_table.as_ref() == Some(&(target, elements.clone(), size))
            && let Some((table, _, _)) = self.tables.back()
        {
            let table = table.clone();
            return self.send(
                ev::AX_ELEMENTS,
                &AxElements {
                    table,
                    frame_seq: seq,
                    frame: size,
                    elements: None,
                    truncated: None,
                    unchanged: Some(true),
                },
            );
        }
        self.table_serial += 1;
        let table = format!("t{}", self.table_serial);
        self.tables.push_back((table.clone(), target, elements.clone()));
        while self.tables.len() > KEEP_TABLES {
            self.tables.pop_front();
        }
        self.last_table = Some((target, elements.clone(), size));
        self.send(
            ev::AX_ELEMENTS,
            &AxElements {
                table,
                frame_seq: seq,
                frame: size,
                elements: Some(elements),
                truncated: truncated.then_some(true),
                unchanged: None,
            },
        )
    }

    /// Receive and handle at most one message, and carry on after a `wait`
    /// that is over. Returns early when a `wait` ends before `timeout`.
    pub fn pump(&mut self, timeout: Duration) -> Result<Option<BrainEvent>, String> {
        let left = |t: Instant| t.saturating_duration_since(Instant::now());
        let timeout = self.wake.map_or(timeout, |t| timeout.min(left(t)));
        // Echo: answers given on screen go out before anything else waits.
        self.poll_confirms()?;
        let timeout = if self.pending.is_empty() {
            timeout
        } else {
            timeout.min(Duration::from_millis(50))
        };
        let text = match self.t.recv(timeout)? {
            // Only when nothing has arrived: a stop already sent comes first.
            None => return self.run_queue().map(|_| None),
            Some(Incoming::Binary(b)) => {
                // Echo: the agent's voice (Live with speak on) waits here for
                // whoever plays it (the Echo service sends it to the phone).
                if let Ok((MediaKind::VoiceOut, _, _, pcm)) = media::decode(&b) {
                    if self.voice_out.len() >= VOICE_OUT_MAX {
                        self.voice_out.pop_front();
                    }
                    self.voice_out.push_back(pcm.to_vec());
                }
                return Ok(None);
            }
            Some(Incoming::Closed) => return Err(closed(self.t.close_reason())),
            Some(Incoming::Text(t)) => t,
        };
        let event = BrainEvent::parse(&text)?;
        self.handle(&event)?;
        Ok(Some(event))
    }

    fn handle(&mut self, event: &BrainEvent) -> Result<(), String> {
        match event {
            BrainEvent::SessionCreated(c) => self.session = Some(c.session.clone()),
            BrainEvent::Say(s) if self.overlay.is_some() => {
                if let Some(o) = self.overlay.as_mut() {
                    o.say(&s.text);
                }
                self.said.push(s.text.clone());
            }
            BrainEvent::TaskUpdated(t)
                if self.overlay.is_some() && matches!(t.state.as_str(), "done" | "stopped" | "failed") =>
            {
                if let Some(o) = self.overlay.as_mut() {
                    o.finish(t.state == "done");
                }
            }
            BrainEvent::Label(l) => {
                match l.label.as_str() {
                    "Thinking" | "Working" => self.thinking = true,
                    "Listening" => self.thinking = false,
                    "Paused" => {
                        self.awaiting_pause = false;
                        self.thinking = false;
                        self.live_work = false;
                    }
                    _ => {}
                }
                if let Some(o) = self.overlay.as_mut() {
                    o.label(&l.label, l.detail.as_deref());
                }
                if matches!(l.label.as_str(), "Paused" | "Listening") {
                    // The task ended. As on macOS, what is left never runs and
                    // nothing stays held; the brain forgets its holds here too.
                    // A cancelled tool may have been awaiting a confirmation.
                    // Retire that dialog before a replacement request can run.
                    while let Some((id, mut dialog)) = self.pending.pop() {
                        dialog.close();
                        self.settle_confirm(&id, false, "stop")?;
                    }
                    self.queue.clear();
                    self.wake = None;
                    self.release_input();
                }
                self.labels.push(l.label.clone());
            }
            BrainEvent::Say(s) => self.said.push(s.text.clone()),
            BrainEvent::Error(e) => self.log.push(format!("brain error {}: {}", e.code, e.message)),
            BrainEvent::Commands(c) => {
                self.queue.extend(c.cmds.iter().cloned());
                self.run_queue()?;
            }
            BrainEvent::ConfirmRequest(r) if self.awaiting_pause => {
                self.settle_confirm(&r.confirm_id, false, "stop")?;
            }
            BrainEvent::ConfirmRequest(r) if self.confirmer.is_some() && !self.stopped => {
                // Echo: ask the user on screen; the reply goes out from
                // poll_confirms once they answer (or the countdown ends).
                // First the picture: the question's own window may cover the place.
                self.target_picture = self.picture_of(r);
                let wait = safety::confirm_wait(r.countdown_s, safety::CONFIRM_LIMIT_S);
                let asked = self.confirmer.as_mut().map(|c| c.ask(&r.summary, wait));
                match asked {
                    Some(Ok(p)) => {
                        self.log.push(format!("confirm asked: {}", r.summary));
                        self.pending.push((r.confirm_id.clone(), p));
                    }
                    _ => {
                        // No dialog could be shown: no, as without a screen.
                        self.log.push(format!("confirm dialog failed; denied: {}", r.summary));
                        self.settle_confirm(&r.confirm_id, false, "pc")?;
                    }
                }
            }
            BrainEvent::ConfirmVoice(v) => {
                // Echo: a spoken yes/no closes the open dialog like its buttons.
                if self.answer_confirm(&v.confirm_id, v.approved, "voice")? {
                    self.log.push(format!("confirm answered by voice: {}", v.approved));
                }
            }
            BrainEvent::ConfirmRequest(r) => {
                let approved = self.cfg.confirm == ConfirmPolicy::Approve && !self.stopped;
                self.log.push(format!("confirm {:?}: {}", approved, r.summary));
                self.send(
                    ev::CONFIRM_REPLY,
                    &ConfirmReply {
                        confirm_id: r.confirm_id.clone(),
                        approved,
                    },
                )?;
            }
            BrainEvent::CropQuery(q) => {
                let mut answer = brain::CropResult {
                    query_id: q.query_id.clone(),
                    seq: q.seq,
                    jpeg: None,
                    size: None,
                    rect: None,
                };
                if !self.stopped
                    && self.seq == q.seq
                    && self.guard.tripped().is_none()
                    && let Some(part) = self.b.capture.crop(self.cfg.scope.display(), q.seq, q.rect)
                    && part.jpeg.len() <= 5 << 20
                    && self.guard.allow(self.cfg.scope.binding(), self.b.probe.as_ref())
                {
                    answer.jpeg = Some(data_encoding::BASE64.encode(&part.jpeg));
                    answer.rect = Some(part.rect);
                    answer.size = Some(part.size);
                }
                self.send(ev::CROP_RESULT, &answer)?;
            }
            BrainEvent::AxQuery(q) => {
                // Only the bound target's elements; without one, nothing (no other app is read).
                let (elements, frame) = match (self.table_target(), self.frames.back().map(|(_, m, _)| *m)) {
                    (Some(target), Some(m)) => {
                        let tree = self.b.ax.tree(target, m.region, m.frame)?;
                        (privacy::element_table(&tree, target, m.frame).0, Some(m.frame))
                    }
                    _ => (Vec::new(), None),
                };
                let app = match &self.cfg.scope {
                    CaptureScope::Private { name, .. } => Some(name.clone()),
                    CaptureScope::FullScreen { .. } => None,
                };
                self.send(
                    ev::AX_RESULT,
                    &AxResult {
                        query_id: q.query_id.clone(),
                        app,
                        elements,
                        frame,
                    },
                )?;
            }
            BrainEvent::InkDraw(data) => {
                if let Err(e) = self.legacy_ink(data) {
                    self.log.push(format!("ink: {e}"));
                }
            }
            BrainEvent::LiveState(s) => {
                if let Some(o) = self.overlay.as_mut() {
                    if s.on {
                        o.label("Listening", None);
                    } else if let Some(e) = &s.error {
                        o.say(e);
                    }
                }
                if let Some(e) = &s.error {
                    self.log.push(format!("live: {e}"));
                }
                self.live_work = false;
                self.awaiting_pause = false;
                if !s.on {
                    self.watch(false);
                }
                self.live = Some(s.clone());
            }
            BrainEvent::UserWatch(w) => self.watch(w.on),
            // The next client.state says what is in front now. Not while the user has the PC.
            BrainEvent::WindowFront(w) => {
                if self.can_front() && !self.stopped && !self.awaiting_pause {
                    self.b.input.front(&w.app);
                }
            }
            BrainEvent::LiveTranscript(t) if t.role == brain::Speaker::Agent && t.is_final == Some(true) => {
                if let Some(o) = self.overlay.as_mut() {
                    o.say(&t.text);
                }
                self.said.push(t.text.clone());
            }
            // Listening releases holds after each line. Live activity spans
            // the entire request, including the gaps between Holo decisions.
            BrainEvent::LiveActivity(a) if a.who == brain::Speaker::Agent => self.live_work = a.active,
            BrainEvent::LiveTranscript(_) | BrainEvent::LiveActivity(_) => {}
            BrainEvent::TaskUpdated(_) | BrainEvent::Other(_) => {}
        }
        Ok(())
    }

    /// Run queued commands up to a `wait` that is not over, and send their
    /// results. It never sleeps: frames, queries and stop go on meanwhile.
    fn run_queue(&mut self) -> Result<(), String> {
        while let Some(c) = self.queue.front().cloned() {
            // The user moves first: a takeover or Esc twice since the last
            // command NACKs the rest, which then never run.
            if self.poll_user()? != Decision::Ignore {
                break;
            }
            if let Ok(Line::Wait { ms }) = lines::parse(&c.line)
                && !self.stopped
                && !self.awaiting_pause
            {
                let now = Instant::now();
                if now < *self.wake.get_or_insert(now + Duration::from_millis(ms)) {
                    break;
                }
                self.wake = None;
            }
            // Echo: the companion lands before the real pointer moves. The wait
            // is a `wake`, so a takeover meanwhile still stops the line, and the
            // line's own checks run after it.
            if self.flown.as_ref() != Some(&c.cmd_id) {
                self.flown = Some(c.cmd_id.clone());
                let flight = self.fly_ahead(&c);
                if !flight.is_zero() {
                    self.wake = Some(Instant::now() + flight);
                    break;
                }
            } else if self.wake.is_some_and(|t| Instant::now() < t) {
                break;
            }
            self.wake = None;
            let result = self.execute(&c);
            self.finished.push(result);
            self.queue.pop_front();
        }
        self.send_results()
    }

    /// Echo: send the companion to a pointer line's target. Zero when the line
    /// has none or cannot run; `run` then says why.
    fn fly_ahead(&mut self, c: &WireCommand) -> Duration {
        if self.cfg.mode != Mode::Drive || self.stopped || self.awaiting_pause {
            return Duration::ZERO;
        }
        let Ok(line) = lines::parse(&c.line) else {
            return Duration::ZERO;
        };
        if line.point().is_none()
            || safety::check_mode(self.cfg.mode, c.mode, self.cfg.drive_consent, self.binding().is_some()).is_err()
        {
            return Duration::ZERO;
        }
        let Some((_, mapping, _)) = c
            .frame_seq
            .or(c.seq)
            .and_then(|seq| self.frames.iter().find(|(s, ..)| *s == seq))
        else {
            return Duration::ZERO;
        };
        let to = plan::plan(&line, mapping).ok().and_then(|events| {
            events.iter().find_map(|e| match e {
                plan::PlannedEvent::MouseMove { x, y } => Some((*x, *y)),
                _ => None,
            })
        });
        match (to, self.overlay.as_mut()) {
            (Some((x, y)), Some(o)) => o.fly_to(x, y),
            _ => Duration::ZERO,
        }
    }

    fn send_results(&mut self) -> Result<(), String> {
        if self.finished.is_empty() {
            return Ok(());
        }
        let results = std::mem::take(&mut self.finished);
        let last = results.last().map(|r| r.cmd_id.clone());
        if self.cfg.mode != Mode::DryRun && results.iter().any(|r| r.ok) {
            // Echo: watch the screen until the batch's effect is drawn.
            let now = self.now();
            self.settle = Some(Settle {
                start: now,
                last_change: now,
                changed: false,
            });
        }
        self.results.extend(results.iter().cloned());
        self.send(ev::COMMAND_RESULTS, &CommandResults { results })?;
        if let Some(last) = last {
            // Echo: read focus once the app has handled the batch's input, and
            // say so, so the brain need not wait a fixed lag for it.
            let settled = self.cfg.mode != Mode::DryRun && self.b.ax.settle_input();
            self.settled_after = settled.then(|| last.clone());
            self.report_focus(Some(last), true, settled)?;
        }
        Ok(())
    }

    /// Echo: `client.state` after a batch ran, with the target's focused
    /// element (`ax_focus`, read after `after_cmd`), as the macOS app reports
    /// it, so the brain's safety gate can tell a text field from a button
    /// before the next Space or Return. Private mode outside dry-run only:
    /// that is where a target is bound and input was posted to it.
    ///
    /// `always`: after a batch a report is always sent; on a frame (`false`)
    /// only when the focus differs from the last one sent, as the macOS app
    /// reports on change. `after_cmd`: the last command run before the read.
    fn report_state(&mut self, after_cmd: Option<String>, always: bool) -> Result<(), String> {
        let settled = after_cmd.is_some() && after_cmd == self.settled_after;
        self.report_focus(after_cmd, always, settled)
    }

    fn report_focus(&mut self, after_cmd: Option<String>, always: bool, settled: bool) -> Result<(), String> {
        if self.cfg.mode == Mode::DryRun {
            return Ok(());
        }
        // Private: the bound app. Full screen (the whole screen is shared):
        // the app in front, as the macOS app reports the frontmost app's
        // focus; nothing is reported while the front app is unknown.
        let binding = match self.cfg.scope {
            CaptureScope::Private { binding, .. } => binding,
            CaptureScope::FullScreen { .. } => match self.b.probe.frontmost() {
                Some(b) => b,
                None => return Ok(()),
            },
        };
        self.last_focus_poll_at = self.now();
        let focus = self.b.ax.focus(binding);
        let key = (binding, focus.as_ref().map(|f| (f.role.clone(), f.title.clone())));
        if !always && self.last_focus.as_ref() == Some(&key) {
            return Ok(());
        }
        self.last_focus = Some(key);
        let ax_focus = focus.map(|f| brain::AxFocus {
            role: f.role,
            title: f.title,
            context: f.context,
            after_cmd: after_cmd.clone(),
            settled: settled.then_some(true),
        });
        let (x, y) = self.b.input.pointer().unwrap_or((0.0, 0.0));
        let state = ClientState {
            held: self.b.input.held(),
            frontmost_app: privacy::frontmost_for_wire(self.b.probe.frontmost(), &self.cfg.scope),
            pointer: Point { x, y },
            drive_consent: (self.cfg.mode == Mode::Drive).then_some(self.cfg.drive_consent),
            front_program: self.front_program(),
            front_title: self.front_title(),
            ax_focus,
        };
        self.send(ev::CLIENT_STATE, &state)
    }

    fn execute(&mut self, c: &WireCommand) -> CommandResult {
        let outcome = self.run(c);
        let at = self.now();
        match outcome {
            Ok(observed) => CommandResult {
                cmd_id: c.cmd_id.clone(),
                ok: true,
                at,
                error: None,
                observed: Some(observed),
            },
            Err(error) => CommandResult {
                cmd_id: c.cmd_id.clone(),
                ok: false,
                at,
                error: Some(error),
                observed: None,
            },
        }
    }

    fn legacy_ink(&mut self, data: &Value) -> Result<(), String> {
        let p = &data["params"];
        if let Some(shape @ ("note" | "note_hide")) = data["shape"].as_str() {
            if self.stopped || !matches!(self.cfg.mode, Mode::Drive | Mode::Guide) {
                return Err("drawing disabled".into());
            }
            let mapping = self.frames.back().ok_or("no_frame_mapping")?.1;
            if shape == "note_hide" {
                let id = p["id"].as_str().unwrap_or("all");
                if let Some(o) = self.overlay.as_mut() {
                    if id.is_empty() || id.eq_ignore_ascii_case("all") {
                        o.clear();
                    } else {
                        let _ = o.draw(crate::overlay::Ink {
                            shape: "erase".into(),
                            args: serde_json::json!({ "id": id }),
                            mapping,
                            ttl_ms: 100,
                        });
                    }
                }
                return Ok(());
            }
            let text = p["text"].as_str().map(str::trim).unwrap_or("");
            if text.is_empty() || text.chars().count() > 2000 {
                return Err("invalid note text".into());
            }
            if let Some(target) = self.table_target() {
                fn protected(nodes: &[privacy::AxNode]) -> bool {
                    nodes.iter().any(|n| n.secure || protected(&n.children))
                }
                if protected(&self.b.ax.tree(target, mapping.region, mapping.frame)?) {
                    return Err("protected_field".into());
                }
            }
            let mut args = p.clone();
            if let Some(obj) = args.as_object_mut() {
                obj.entry("keep").or_insert(serde_json::json!(true));
            }
            let ttl_ms = data["ttl_ms"].as_u64().unwrap_or(600_000).clamp(500, 3_600_000);
            if let Some(o) = self.overlay.as_mut() {
                let _ = o.draw(crate::overlay::Ink {
                    shape: "note".into(),
                    args,
                    mapping,
                    ttl_ms,
                });
            }
            return Ok(());
        }
        let num = |key: &str| p[key].as_i64().filter(|v| v.abs_diff(0) <= 100000).ok_or("invalid ink");
        let line = match data["shape"].as_str() {
            Some("clear") => "clear".into(),
            Some("circle") => {
                let r = num("w")? / 2;
                format!("circle {} {} {r}", num("x")? + r, num("y")? + num("h")? / 2)
            }
            Some("rect") => format!("box {} {} {} {}", num("x")?, num("y")?, num("w")?, num("h")?),
            Some(shape @ ("line" | "arrow")) => {
                format!("{shape} {} {} {} {}", num("x1")?, num("y1")?, num("x2")?, num("y2")?)
            }
            Some("text") => format!("text {} {} {}", num("x")?, num("y")?, p["text"]),
            _ => return Err("unknown shape".into()),
        };
        let mapping = self.frames.back().ok_or("no_frame_mapping")?.1;
        self.draw_line(
            &line,
            mapping,
            data["ttl_ms"].as_u64().unwrap_or(4000).clamp(100, 30000),
        )?;
        Ok(())
    }

    fn draw_line(&mut self, line: &str, mapping: Mapping, ttl_ms: u64) -> Result<Value, String> {
        if self.stopped || !matches!(self.cfg.mode, Mode::Drive | Mode::Guide) {
            return Err("drawing disabled".into());
        }
        let [w, h] = mapping.frame;
        let Some(freefall_lines::Parsed::Command(cmd)) =
            freefall_lines::parse_line(line, Some(w.into()), Some(h.into()), 0, None, true)
        else {
            return Err("invalid drawing".into());
        };
        if !freefall_lines::draw::is_draw_verb(&cmd.verb) {
            return Err("not a drawing".into());
        }
        if cmd.verb != "clear"
            && cmd.verb != "erase"
            && let Some(target) = self.table_target()
        {
            fn protected(nodes: &[privacy::AxNode]) -> bool {
                nodes.iter().any(|n| n.secure || protected(&n.children))
            }
            if protected(&self.b.ax.tree(target, mapping.region, mapping.frame)?) {
                return Err("drawing hidden near secure fields".into());
            }
        }
        let overlay = self.overlay.as_mut().ok_or("drawing unavailable")?;
        if cmd.verb == "clear" {
            overlay.clear();
        } else {
            overlay.draw(crate::overlay::Ink {
                shape: cmd.verb,
                args: Value::Object(cmd.args),
                mapping,
                ttl_ms,
            })?;
        }
        Ok(json!({"via":"overlay"}))
    }

    fn run(&mut self, c: &WireCommand) -> Result<Value, String> {
        if self.stopped || self.awaiting_pause {
            return Err("bad_command: stopped by the user".into());
        }
        let verb = c.line.split_whitespace().next().unwrap_or("").to_ascii_lowercase();
        if freefall_lines::draw::is_draw_verb(&freefall_lines::draw::alias(&verb)) {
            let seq = c.frame_seq.or(c.seq).ok_or("no_frame_mapping")?;
            let mapping = self
                .frames
                .iter()
                .find(|(s, ..)| *s == seq)
                .ok_or("no_frame_mapping")?
                .1;
            return self.draw_line(&c.line, mapping, 5500);
        }
        let line = lines::parse(&c.line).map_err(|e| format!("bad_command: {e}"))?;
        if !line.posts_input() {
            return Ok(json!({ "via": "noop" }));
        }
        let target = self.binding();
        safety::check_mode(self.cfg.mode, c.mode, self.cfg.drive_consent, target.is_some())?;
        if !matches!(line, Line::Release { .. })
            && let Some(expected) = &c.window
            && (expected.is_empty() || self.b.capture.window_stamp().as_ref() != Some(expected))
        {
            return Err("stale_target".into());
        }
        if line.is_element() {
            return self.run_element(c, &line);
        }
        if matches!(&line, Line::Release { key } if key == "all") {
            if self.cfg.mode == Mode::DryRun {
                return Ok(json!({ "via": "dry-run", "planned": ["release all"] }));
            }
            // The brain's own `release all` ends a drag where the pointer is.
            let released = self.release(false);
            return Ok(json!({ "via": "hid-events", "released": released }));
        }
        if let Line::Open { target } = &line {
            return self.open(target);
        }
        let seq = c.frame_seq.or(c.seq).ok_or("no_frame_mapping")?;
        let (_, mapping, windows) = self.frames.iter().find(|(s, ..)| *s == seq).ok_or("no_frame_mapping")?;
        let events = plan::plan(&line, mapping)?;
        if c.window.is_some() && !matches!(line, Line::Release { .. }) {
            // Foreground can stay put while a different window covers the target.
            // Compare only the endpoint owners and bounds, never unrelated windows.
            let mut moves = events.iter().filter_map(|event| match event {
                plan::PlannedEvent::MouseMove { x, y } => Some((*x, *y)),
                _ => None,
            });
            if let Some(first) = moves.next() {
                let current = self.b.capture.windows();
                for (x, y) in [first, moves.next_back().unwrap_or(first)] {
                    if window_at(windows, x, y) != window_at(&current, x, y) {
                        return Err("stale_target".into());
                    }
                }
            }
        }
        if self.cfg.mode == Mode::DryRun {
            let planned: Vec<String> = events.iter().map(ToString::to_string).collect();
            return Ok(json!({ "via": "dry-run", "planned": planned }));
        }
        match self.b.input.post(&events, self.cfg.mode, target) {
            Ok(via) => {
                if let Some(points) = &mut self.action_points
                    && let Some(plan::PlannedEvent::MouseMove { x, y }) = events
                        .iter()
                        .rev()
                        .find(|e| matches!(e, plan::PlannedEvent::MouseMove { .. }))
                {
                    // The phone streams the primary display. Use the actual posted
                    // destination (drag endpoint), never a model or JPEG coordinate.
                    let [left, top, w, h] = mapping.region;
                    if left == 0.0 && top == 0.0 && self.cfg.mode == Mode::Drive {
                        points.push(json!({
                            "ev": "action.point", "x": x.floor() as i64, "y": y.floor() as i64,
                            "w": 1, "h": 1, "screen_w": w as u32, "screen_h": h as u32
                        }));
                    }
                }
                Ok(json!({ "via": via }))
            }
            Err(e) => {
                // Part of the events may have gone out: let go of anything
                // the agent still holds before reporting the failure.
                let released = self.release_input();
                if !released.is_empty() {
                    self.log.push(format!("released after a failed post: {released:?}"));
                }
                if self.cfg.platform.as_deref() == Some("windows")
                    && self.cfg.mode == Mode::Background
                    && e == "off_target_window"
                    && let Some(hint) = refusal_hint(&events)
                {
                    self.refusals.push(InputRefusal {
                        cmd_id: c.cmd_id.clone(),
                        hint,
                    });
                }
                Err(e)
            }
        }
    }

    /// Let go of every key and button the agent holds (drive mode), as a stop
    /// does: a held mouse button goes back to where it went down first.
    /// Returns the names released; a failure is logged, never fatal.
    pub fn release_input(&mut self) -> Vec<String> {
        self.release(true)
    }

    fn release(&mut self, back: bool) -> Vec<String> {
        if self.cfg.mode.posts_nothing() {
            return Vec::new();
        }
        let res = if back {
            self.b.input.let_go()
        } else {
            self.b.input.release_all()
        };
        match res {
            Ok(names) => names,
            Err(e) => {
                self.log.push(format!("release failed: {e}"));
                Vec::new()
            }
        }
    }

    /// The OS user-input monitor, polled between brain messages and before
    /// every command.
    pub fn set_user_monitor(&mut self, monitor: UserMonitor) {
        self.monitor = Some(monitor);
    }

    /// Echo: names what the user clicks while the brain guides or watches them.
    pub fn set_watcher(&mut self, watcher: Box<dyn crate::backend::Watcher>) {
        self.watcher = Some(watcher);
    }

    /// Only where the whole screen is shared: what the user does in an app
    /// that is not shared is never told.
    fn can_watch(&self) -> bool {
        self.watcher.is_some()
            && matches!(self.cfg.scope, CaptureScope::FullScreen { .. })
            && matches!(self.cfg.mode, Mode::Drive | Mode::Guide)
    }

    /// As `open`: only Drive brings a window forward, and only where the whole screen is shared.
    fn can_front(&self) -> bool {
        self.cfg.mode == Mode::Drive
            && matches!(self.cfg.scope, CaptureScope::FullScreen { .. })
            && self.b.input.can_front()
    }

    fn watch(&mut self, on: bool) {
        let on = on && self.can_watch() && !self.stopped;
        if on != self.watching
            && let Some(w) = self.watcher.as_mut()
        {
            self.watching = on;
            w.set(on);
        }
    }

    pub fn watching(&self) -> bool {
        self.watching
    }

    /// Echo: show confirmations on screen instead of answering by policy.
    pub fn set_confirmer(&mut self, confirmer: Box<dyn Confirmer>) {
        self.confirmer = Some(confirmer);
    }

    /// Echo: draw the on-screen companion.
    pub fn set_overlay(&mut self, overlay: Box<dyn crate::overlay::Overlay>) {
        self.overlay = Some(overlay);
    }

    /// Echo: the task ended here (time up, Esc twice): the companion says so.
    pub fn finish_overlay(&mut self, ok: bool) {
        if let Some(o) = self.overlay.as_mut() {
            o.finish(ok);
        }
    }

    /// Echo: confirmations still on screen.
    pub fn pending_confirms(&self) -> Vec<String> {
        self.pending.iter().map(|(id, _)| id.clone()).collect()
    }

    /// Echo: answer a confirmation from elsewhere (the phone). First answer
    /// wins: one already settled returns false and changes nothing; an open
    /// one is taken off the screen and answered.
    pub fn answer_confirm(&mut self, confirm_id: &str, approved: bool, by: &str) -> Result<bool, String> {
        let Some(i) = self.pending.iter().position(|(id, _)| id == confirm_id) else {
            return Ok(false);
        };
        let (id, mut p) = self.pending.remove(i);
        p.close();
        self.settle_confirm(&id, approved && !self.stopped, by)?;
        Ok(true)
    }

    /// Send answers given on screen; after Esc twice every open one is no.
    fn poll_confirms(&mut self) -> Result<(), String> {
        let mut i = 0;
        while i < self.pending.len() {
            let answer = if self.stopped {
                self.pending[i].1.close();
                Some((false, "stop"))
            } else {
                self.pending[i].1.answer().map(|a| match a {
                    ConfirmAnswer::Approved => (true, "pc"),
                    ConfirmAnswer::Denied => (false, "pc"),
                    ConfirmAnswer::TimedOut => (false, "timeout"),
                })
            };
            match answer {
                Some((approved, by)) => {
                    let (id, _) = self.pending.remove(i);
                    self.settle_confirm(&id, approved, by)?;
                }
                None => i += 1,
            }
        }
        Ok(())
    }

    fn settle_confirm(&mut self, confirm_id: &str, approved: bool, by: &str) -> Result<(), String> {
        self.log.push(format!(
            "confirm {confirm_id} {} by {by}",
            if approved { "approved" } else { "denied" }
        ));
        self.confirms.push((confirm_id.to_string(), approved, by.to_string()));
        self.send(
            ev::CONFIRM_REPLY,
            &ConfirmReply {
                confirm_id: confirm_id.to_string(),
                approved,
            },
        )
    }

    /// Feed everything the user did since the last poll to the session.
    /// Returns the strongest decision (KillAll over Interrupt over Ignore).
    pub fn poll_user(&mut self) -> Result<Decision, String> {
        if self.watching {
            for did in self.watcher.as_mut().map(|w| w.drain()).unwrap_or_default() {
                self.send(ev::USER_DID, &did)?;
            }
        }
        let events = match self.monitor.as_mut() {
            Some(m) => m(),
            None => return Ok(Decision::Ignore),
        };
        let mut strongest = Decision::Ignore;
        for e in events {
            match self.on_user_event(e)? {
                Decision::KillAll => strongest = Decision::KillAll,
                Decision::Interrupt if strongest == Decision::Ignore => strongest = Decision::Interrupt,
                _ => {}
            }
        }
        Ok(strongest)
    }

    /// `open "name"`: no input events. A session with a target app opens only
    /// that app (`Notepad` is `notepad.exe`), or a link in it when it is a
    /// browser (the backend checks that). Dry-run plans it; Guide never
    /// opens anything. Echo: the backend opens it (crate::open), like the
    /// macOS client's Executor.open; Drive brings it forward.
    fn open(&mut self, name: &str) -> Result<Value, String> {
        let app = |s: &str| s.trim().to_lowercase().trim_end_matches(".exe").to_string();
        let link = crate::open::link_url(name).map_err(str::to_string)?;
        let (target, target_name) = match &self.cfg.scope {
            CaptureScope::Private { binding, name, .. } => (Some(*binding), Some(name.clone())),
            CaptureScope::FullScreen { .. } => (None, None),
        };
        if link.is_none()
            && let Some(t) = &target_name
            && app(name) != app(t)
        {
            return Err("off_target_app".into());
        }
        if self.cfg.mode == Mode::DryRun {
            return Ok(json!({ "via": "dry-run", "planned": ["open"] }));
        }
        if self.cfg.mode == Mode::Guide {
            return Err("bad_command: Guide mode never opens apps".into());
        }
        let r = self.b.input.open(&crate::open::OpenRequest {
            name: name.to_string(),
            activate: self.cfg.mode == Mode::Drive,
            target,
            target_name,
        })?;
        let mut v = json!({ "via": "shell", "open": r.kind });
        if let Some(a) = r.opened_app {
            v["opened_app"] = json!(a);
        }
        Ok(v)
    }

    fn run_element(&mut self, c: &WireCommand, line: &Line) -> Result<Value, String> {
        let r = c.element.as_ref().ok_or("bad_command: element line without a table")?;
        // The app the table was read from (full screen: the app then in front).
        let target = match self.binding() {
            Some(b) => b,
            None if self.cfg.mode == Mode::DryRun => return Err("no_target_app".into()),
            None => self
                .tables
                .iter()
                .find(|(t, _, _)| *t == r.table)
                .map(|(_, b, _)| *b)
                .ok_or("stale_target")?,
        };
        let n = match line {
            Line::PressElement { n } | Line::TypeElement { n, .. } | Line::FocusElement { n } => *n,
            _ => unreachable!(),
        };
        if n != r.n {
            return Err("bad_command: element id differs from the table reference".into());
        }
        let (_, _, table) = self
            .tables
            .iter()
            .find(|(t, _, _)| *t == r.table)
            .ok_or("stale_target")?;
        let el = table.iter().find(|e| e.n == Some(n)).cloned().ok_or("stale_target")?;
        // Re-read: the element must still be there with the same role, name and frame.
        let m = self.frames.back().map(|(_, m, _)| *m).ok_or("no_frame_mapping")?;
        let tree = self.b.ax.tree(target, m.region, m.frame)?;
        let (now, _) = privacy::element_table(&tree, target, m.frame);
        let same = |e: &AxElement| {
            e.role == el.role
                && (
                    e.title.as_ref(),
                    e.label.as_ref(),
                    e.placeholder.as_ref(),
                    e.id.as_ref(),
                ) == (
                    el.title.as_ref(),
                    el.label.as_ref(),
                    el.placeholder.as_ref(),
                    el.id.as_ref(),
                )
                && (e.x - el.x).abs() <= 1
                && (e.y - el.y).abs() <= 1
                && (e.w - el.w).abs() <= 1
                && (e.h - el.h).abs() <= 1
        };
        let current = now.into_iter().find(same).ok_or("stale_target")?;
        let action = match line {
            Line::PressElement { .. } => AxAction::Press,
            Line::FocusElement { .. } => AxAction::Focus,
            Line::TypeElement { text, .. } => AxAction::Insert(text.clone()),
            _ => unreachable!(),
        };
        if current.enabled == Some(false) && action != AxAction::Focus {
            return Err("element_disabled".into());
        }
        // Background mode must not steal foreground focus (#747): a Focus
        // action (or Press on a text field, which focuses) is refused
        // recoverably so the planner can use coordinates or ask for Drive.
        // Dry-run above already planned it without posting anything.
        if self.cfg.mode == Mode::Background
            && (matches!(action, AxAction::Focus)
                || (matches!(action, AxAction::Press)
                    && matches!(current.role.as_str(), "field" | "combobox" | "document")))
        {
            return Err(
                "background_focus: focusing would steal the foreground in Background mode; use coordinates or Drive mode"
                    .into(),
            );
        }
        let read_back = json!({ "role": current.role, "title": current.title, "label": current.label });
        if self.cfg.mode == Mode::DryRun {
            let verb = match action {
                AxAction::Press => "press",
                AxAction::Focus => "focus",
                AxAction::Insert(_) => "insert",
            };
            return Ok(json!({ "via": "dry-run", "planned": [format!("ax {verb} #{n}")], "element": read_back }));
        }
        if self.cfg.mode == Mode::Drive
            && let Some(o) = self.overlay.as_mut()
            && let Ok((x, y)) = m.to_global(current.x + current.w / 2, current.y + current.h / 2)
        {
            // The press acts on the element, not on a point: nothing can go
            // stale in this short wait. The next line polls the user.
            std::thread::sleep(o.fly_to(x, y));
        }
        let via = self.b.ax.act(target, &current, &action)?;
        Ok(json!({ "via": via, "element": read_back }))
    }

    /// Feed one user input event from the OS monitor. Esc twice stops the
    /// session for good; other user input NACKs what is in flight.
    ///
    /// Takeover follows the macOS client: it applies while commands are in
    /// flight, the agent is deciding or holds input, and not in background or
    /// guide mode (the user keeps working elsewhere there). Esc twice applies
    /// in every mode. Both let go of whatever the agent holds.
    /// Echo: while it guides or watches the user, their own clicks are the
    /// point: they stop Echo only when it has a command of its own to run.
    pub fn on_user_event(&mut self, e: UserEvent) -> Result<Decision, String> {
        if e.tag != safety::EVENT_TAG
            && matches!(e.kind, safety::UserEventKind::KeyDown { escape: true })
            && let Some(o) = self.overlay.as_mut()
        {
            o.clear();
        }
        let interrupts = !matches!(self.cfg.mode, Mode::Background | Mode::Guide);
        if e.tag != safety::EVENT_TAG
            && e.kind == safety::UserEventKind::MouseMove
            && self.hand.as_mut().is_some_and(|h| h.still_moving(e.t))
        {
            return Ok(Decision::Ignore);
        }
        // Let the user reach and answer a confirmation dialog.
        let deciding = (self.thinking || self.live_work) && self.pending.is_empty() && !self.watching;
        let busy = interrupts && (deciding || !self.queue.is_empty() || !self.b.input.held().is_empty());
        let d = self.arbiter.observe(e, busy);
        let scope = match d {
            Decision::Ignore => return Ok(d),
            Decision::Interrupt => {
                if let Some(o) = self.overlay.as_mut() {
                    o.label("Paused", Some("Paused · say continue"));
                }
                NackScope::UserInput
            }
            Decision::KillAll => {
                self.stopped = true;
                self.watch(false);
                if let Some(o) = self.overlay.as_mut() {
                    o.finish(false);
                }
                NackScope::Escape
            }
        };
        self.awaiting_pause |= self.live_work || self.live.as_ref().is_some_and(|s| s.on);
        self.live_work = false;
        self.thinking = false;
        let released = self.release_input();
        self.wake = None;
        let cmd_ids: Vec<String> = self.queue.drain(..).map(|c| c.cmd_id).collect();
        let at = self.now();
        self.finished.extend(cmd_ids.iter().map(|id| CommandResult {
            cmd_id: id.clone(),
            ok: false,
            at,
            error: Some("bad_command: interrupted by the user".into()),
            observed: None,
        }));
        let nack = InputNack {
            scope,
            cmd_ids,
            released,
        };
        self.send(ev::INPUT_NACK, &nack)?;
        self.send_results()?;
        Ok(d)
    }

    /// Echo: the program in front, only while the whole screen is shared.
    fn front_title(&self) -> Option<String> {
        match self.cfg.scope {
            CaptureScope::FullScreen { .. } => self.b.probe.front_title(),
            _ => None,
        }
    }

    fn front_program(&self) -> Option<String> {
        match self.cfg.scope {
            CaptureScope::FullScreen { .. } => self.b.probe.front_program(),
            _ => None,
        }
    }

    /// `client.state` with the pointer and held keys. `frontmost` is the
    /// frontmost app instance; only the target's name is ever sent.
    pub fn send_state(
        &mut self,
        held: Vec<String>,
        pointer: Point,
        frontmost: Option<TargetBinding>,
    ) -> Result<(), String> {
        let state = ClientState {
            held,
            frontmost_app: privacy::frontmost_for_wire(frontmost, &self.cfg.scope),
            pointer,
            drive_consent: (self.cfg.mode == Mode::Drive).then_some(self.cfg.drive_consent),
            front_program: self.front_program(),
            front_title: self.front_title(),
            ax_focus: None,
        };
        self.send(ev::CLIENT_STATE, &state)
    }

    /// The CLI prints these once at exit, after releasing input.
    pub fn refusal_hints(&self) -> impl Iterator<Item = String> + '_ {
        self.refusals.iter().map(|r| format!("{}: {}", r.cmd_id, r.hint))
    }
}

/// Exit, an error or a panic: never leave a key or button down.
impl<T: Transport> Drop for Client<T> {
    fn drop(&mut self) {
        // Echo: no question stays on screen after the session.
        for (_, p) in self.pending.iter_mut() {
            p.close();
        }
        let _ = self.release_input();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_refusal_hint_needs_one_unambiguous_input_family() {
        use crate::lines::parse;
        use crate::plan::plan;
        let m = Mapping {
            region: [0.0, 0.0, 10.0, 10.0],
            frame: [10, 10],
        };
        let planned = |l: &str| plan(&parse(l).unwrap(), &m).unwrap();
        assert_eq!(refusal_hint(&planned("click 1 1")), Some(POINTER_REFUSAL_HINT));
        assert_eq!(refusal_hint(&planned(r#"type "x""#)), Some(KEYBOARD_REFUSAL_HINT));
        assert_eq!(refusal_hint(&planned("press a")), Some(KEYBOARD_REFUSAL_HINT));
        assert_eq!(refusal_hint(&planned("wait 10")), None, "sleeps only");
        assert_eq!(refusal_hint(&[]), None, "nothing to post");
        let mixed = [planned("click 1 1"), planned("press a")].concat();
        assert_eq!(refusal_hint(&mixed), None, "both families: no guess");
    }
}
