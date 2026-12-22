//! Client-side safety: Esc twice stops everything, user input interrupts the
//! agent, the session mode gates every command, and confirmations default to
//! deny. Mirrors `KillSwitch` and `InputArbiter` in the Swift client.

use crate::protocol::Mode;

/// Tag put on every input event the agent posts, so the monitor can tell agent
/// input from the user's. Same value as the Python core and the Swift client.
pub const EVENT_TAG: i64 = 0x05C7_D1FE;

#[derive(Debug, Clone, Default)]
pub struct KillSwitch {
    window_s: f64,
    last_escape: Option<f64>,
    reason: Option<String>,
}

impl KillSwitch {
    pub fn new() -> Self {
        KillSwitch {
            window_s: 1.0,
            last_escape: None,
            reason: None,
        }
    }
    pub fn stopped(&self) -> bool {
        self.reason.is_some()
    }
    pub fn reason(&self) -> Option<&str> {
        self.reason.as_deref()
    }
    /// Returns true when this Esc is the second within the window.
    pub fn on_escape(&mut self, t: f64) -> bool {
        if let Some(last) = self.last_escape
            && t - last >= 0.0
            && t - last <= self.window_s
        {
            self.trigger("Esc pressed twice");
            self.last_escape = None;
            return true;
        }
        self.last_escape = Some(t);
        false
    }
    pub fn trigger(&mut self, why: &str) {
        if self.reason.is_none() {
            self.reason = Some(why.to_string());
        }
    }
    pub fn reset(&mut self) {
        self.reason = None;
        self.last_escape = None;
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum UserEventKind {
    KeyDown { escape: bool },
    KeyUp,
    MouseDown,
    MouseUp,
    MouseMove,
    Scroll,
}

/// Echo: the clock of the user's events (`UserEvent::t`), in seconds. They can be handled late (the
/// session waits while an app opens), so they are judged by when they happened.
pub fn clock() -> f64 {
    static START: std::sync::OnceLock<std::time::Instant> = std::sync::OnceLock::new();
    START.get_or_init(std::time::Instant::now).elapsed().as_secs_f64()
}

/// Echo: the hand that just started the task (a click on a button, a note sent from the box)
/// is still moving away. That is not the user taking over: moves count again once the mouse
/// has rested, or after `HAND_MAX_S`.
#[derive(Debug, Clone, Copy)]
pub struct Hand {
    began: f64,
    moved: f64,
}

const HAND_FREE_S: f64 = 1.5;
const HAND_REST_S: f64 = 0.4;
const HAND_MAX_S: f64 = 5.0;

impl Hand {
    pub fn started(t: f64) -> Hand {
        Hand { began: t, moved: t + HAND_FREE_S }
    }

    /// The mouse moved at `t`: is it still that same movement?
    pub fn still_moving(&mut self, t: f64) -> bool {
        if t - self.began > HAND_MAX_S || t - self.moved > HAND_REST_S {
            self.began = f64::NEG_INFINITY; // over: from now on every move counts
            return false;
        }
        self.moved = self.moved.max(t);
        true
    }
}

#[derive(Debug, Clone, Copy, PartialEq)]
pub struct UserEvent {
    pub kind: UserEventKind,
    /// The tag the OS reports for the event (`EVENT_TAG` for agent input).
    pub tag: i64,
    pub t: f64,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Decision {
    Ignore,
    /// The user took over: NACK pending commands, release held input.
    Interrupt,
    /// Esc twice: stop everything, end Live, release everything.
    KillAll,
}

#[derive(Debug, Clone, Default)]
pub struct InputArbiter {
    pub kill: KillSwitch,
    moves: Vec<f64>,
}

impl InputArbiter {
    pub fn new() -> Self {
        InputArbiter {
            kill: KillSwitch::new(),
            moves: Vec::new(),
        }
    }
    pub fn observe(&mut self, e: UserEvent, agent_busy: bool) -> Decision {
        if e.tag == EVENT_TAG {
            return Decision::Ignore;
        }
        if let UserEventKind::KeyDown { escape: true } = e.kind {
            if self.kill.on_escape(e.t) {
                return Decision::KillAll;
            }
            return if agent_busy {
                Decision::Interrupt
            } else {
                Decision::Ignore
            };
        }
        if !agent_busy {
            return Decision::Ignore;
        }
        match e.kind {
            UserEventKind::KeyDown { .. } | UserEventKind::MouseDown | UserEventKind::Scroll => Decision::Interrupt,
            UserEventKind::MouseMove => {
                self.moves.retain(|t| e.t - t <= 0.25);
                self.moves.push(e.t);
                if self.moves.len() >= 3 {
                    Decision::Interrupt
                } else {
                    Decision::Ignore
                }
            }
            UserEventKind::KeyUp | UserEventKind::MouseUp => Decision::Ignore,
        }
    }
}

/// Echo: a confirmation the user answers on screen (a dialog on Windows),
/// as the macOS companion's Cancel / Now pill. Non-blocking: the session
/// keeps pumping (Esc twice, frames, an answer from the phone) and sends
/// `confirm.reply` once [`PendingConfirm::answer`] has one.
pub trait Confirmer {
    /// Show `summary` with a countdown of `seconds`; running out answers no.
    fn ask(&mut self, summary: &str, seconds: f64) -> Result<Box<dyn PendingConfirm>, String>;
}

/// How a question on screen was settled.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ConfirmAnswer {
    Approved,
    Denied,
    /// The countdown ran out: no.
    TimedOut,
}

/// One open question on screen.
pub trait PendingConfirm {
    /// The user's answer once given, else None.
    fn answer(&mut self) -> Option<ConfirmAnswer>;
    /// Take it off the screen without its own answer (answered elsewhere,
    /// or the session stopped).
    fn close(&mut self);
}

/// How long a confirmation waits, as the macOS client (confirmWait): the
/// brain's request, capped at `limit` (10 s by default there); a missing
/// or bad value takes the cap.
pub fn confirm_wait(requested: f64, limit: f64) -> f64 {
    let cap = if limit.is_finite() && limit > 0.0 { limit } else { 10.0 };
    let asked = if requested.is_finite() && requested > 0.0 {
        requested
    } else {
        cap
    };
    asked.min(cap)
}

/// The macOS default for [`confirm_wait`]'s limit.
pub const CONFIRM_LIMIT_S: f64 = 10.0;

/// What a client without UI answers to `confirm.request`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum ConfirmPolicy {
    #[default]
    Deny,
    Approve,
}

/// May a command with `cmd_mode` run in a session in `session_mode`?
/// Err is the `bad_command` reason sent back.
pub fn check_mode(session_mode: Mode, cmd_mode: Option<Mode>, drive_consent: bool, bound: bool) -> Result<(), String> {
    if let Some(m) = cmd_mode
        && m != session_mode
    {
        return Err(format!(
            "bad_command: mode {} in a {} session",
            m.as_str(),
            session_mode.as_str()
        ));
    }
    match session_mode {
        Mode::DryRun => Ok(()),
        // Defense in depth: the brain never sends acting lines in guide, and
        // the client refuses them anyway (like the Swift Executor).
        Mode::Guide => Err("bad_command: guide mode never acts".into()),
        Mode::Background if !bound => Err("no_target_app".into()),
        Mode::Background => Ok(()),
        Mode::Drive if !drive_consent => Err("bad_command: drive needs consent".into()),
        Mode::Drive => Ok(()),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_hand_that_started_the_task_is_not_a_takeover() {
        // Clicked the button and moves away for two seconds, then rests.
        let mut h = Hand::started(10.0);
        for i in 0..20 {
            assert!(h.still_moving(10.0 + f64::from(i) * 0.1));
        }
        assert!(!h.still_moving(12.6), "a new move after a rest takes over");
        assert!(!h.still_moving(12.7), "and so does the rest of it");
        // Never stops moving: it counts after five seconds.
        let mut h = Hand::started(0.0);
        assert!((0..50).all(|i| h.still_moving(f64::from(i) * 0.1)));
        assert!(!h.still_moving(5.1));
        // No move at first, one later: a takeover.
        assert!(!Hand::started(0.0).still_moving(2.5));
    }

    fn key(escape: bool, t: f64) -> UserEvent {
        UserEvent {
            kind: UserEventKind::KeyDown { escape },
            tag: 0,
            t,
        }
    }

    #[test]
    fn escape_twice_within_a_second_kills() {
        let mut a = InputArbiter::new();
        assert_eq!(a.observe(key(true, 0.0), false), Decision::Ignore);
        assert_eq!(a.observe(key(true, 1.5), false), Decision::Ignore); // too slow: starts again
        assert_eq!(a.observe(key(true, 2.2), true), Decision::KillAll);
        assert!(a.kill.stopped());
    }

    #[test]
    fn agent_input_is_ignored_and_user_input_interrupts() {
        let mut a = InputArbiter::new();
        let ours = UserEvent {
            kind: UserEventKind::MouseDown,
            tag: EVENT_TAG,
            t: 0.0,
        };
        assert_eq!(a.observe(ours, true), Decision::Ignore);
        assert_eq!(
            a.observe(
                UserEvent {
                    kind: UserEventKind::MouseDown,
                    tag: 0,
                    t: 0.1
                },
                true
            ),
            Decision::Interrupt
        );
        assert_eq!(a.observe(key(false, 0.2), false), Decision::Ignore);
        let mv = |t| UserEvent {
            kind: UserEventKind::MouseMove,
            tag: 0,
            t,
        };
        assert_eq!(a.observe(mv(1.0), true), Decision::Ignore);
        assert_eq!(a.observe(mv(1.1), true), Decision::Ignore);
        assert_eq!(a.observe(mv(1.2), true), Decision::Interrupt);
    }

    #[test]
    fn modes_gate_commands() {
        assert!(check_mode(Mode::DryRun, Some(Mode::DryRun), false, false).is_ok());
        assert!(check_mode(Mode::DryRun, Some(Mode::Drive), true, true).is_err());
        assert_eq!(
            check_mode(Mode::Background, None, false, false),
            Err("no_target_app".into())
        );
        assert!(check_mode(Mode::Drive, None, false, true).is_err());
        assert!(check_mode(Mode::Drive, None, true, false).is_ok());
        assert!(
            check_mode(Mode::Guide, None, true, true).is_err(),
            "guide never acts, even bound and consented"
        );
        assert!(check_mode(Mode::Guide, Some(Mode::Guide), true, true).is_err());
        assert_eq!(ConfirmPolicy::default(), ConfirmPolicy::Deny);
    }
}
