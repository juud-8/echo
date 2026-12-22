//! Low-level keyboard and mouse hook data to the core's user events, pure.
//! The real monitor (`win::monitor`) installs WH_KEYBOARD_LL and WH_MOUSE_LL
//! on a thread of its own, never swallows an event (always CallNextHookEx),
//! and feeds these to the session: Esc twice stops everything, other user
//! input while the agent works takes over.
//!
//! The agent's own SendInput records carry `EVENT_TAG` in dwExtraInfo, so the
//! arbiter ignores them. Input injected by any other program has another tag
//! and counts as the user's, which is the safe side. Background mode posts
//! window messages that never pass through these hooks.

use freefall_client_core::safety::{UserEvent, UserEventKind};

pub const WM_KEYDOWN: u32 = 0x0100;
pub const WM_KEYUP: u32 = 0x0101;
pub const WM_SYSKEYDOWN: u32 = 0x0104;
pub const WM_SYSKEYUP: u32 = 0x0105;
pub const WM_MOUSEMOVE: u32 = 0x0200;
pub const WM_LBUTTONDOWN: u32 = 0x0201;
pub const WM_LBUTTONUP: u32 = 0x0202;
pub const WM_RBUTTONDOWN: u32 = 0x0204;
pub const WM_RBUTTONUP: u32 = 0x0205;
pub const WM_MBUTTONDOWN: u32 = 0x0207;
pub const WM_MBUTTONUP: u32 = 0x0208;
pub const WM_MOUSEWHEEL: u32 = 0x020A;
pub const WM_XBUTTONDOWN: u32 = 0x020B;
pub const WM_XBUTTONUP: u32 = 0x020C;
pub const WM_MOUSEHWHEEL: u32 = 0x020E;
pub const VK_ESCAPE: u32 = 0x1B;

/// What a GetMessageW return value means for a message loop: a message to
/// dispatch (non-zero), WM_QUIT (0), or an error (-1). Treating -1 as a
/// message, as `BOOL::as_bool` does, spins the loop forever.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Pumped {
    Message,
    Quit,
    Failed,
}

pub fn pumped(get_message: i32) -> Pumped {
    match get_message {
        0 => Pumped::Quit,
        -1 => Pumped::Failed,
        _ => Pumped::Message,
    }
}

/// When the hook thread dies, Esc twice can no longer be seen: the session
/// stops as if the user pressed it (fail-safe), and the run ends.
pub fn hooks_lost(t: f64) -> [UserEvent; 2] {
    let esc = |t| UserEvent {
        kind: UserEventKind::KeyDown { escape: true },
        tag: 0,
        t,
    };
    [esc(t), esc(t + 0.01)]
}

/// Input that stops a typed line in drive mode: a key or button press or a
/// scroll by the user, not the agent's own tagged input. Releases and plain
/// pointer moves do not count.
pub fn counts_as_user_input(e: &UserEvent) -> bool {
    e.tag != freefall_client_core::safety::EVENT_TAG
        && matches!(
            e.kind,
            UserEventKind::KeyDown { .. } | UserEventKind::MouseDown | UserEventKind::Scroll
        )
}

/// KBDLLHOOKSTRUCT fields to an event. `extra` is dwExtraInfo.
pub fn keyboard(wparam: u32, vk: u32, extra: usize, t: f64) -> Option<UserEvent> {
    let kind = match wparam {
        WM_KEYDOWN | WM_SYSKEYDOWN => UserEventKind::KeyDown {
            escape: vk == VK_ESCAPE,
        },
        WM_KEYUP | WM_SYSKEYUP => UserEventKind::KeyUp,
        _ => return None,
    };
    Some(UserEvent {
        kind,
        tag: extra as i64,
        t,
    })
}

/// MSLLHOOKSTRUCT fields to an event. `extra` is dwExtraInfo.
pub fn mouse(wparam: u32, extra: usize, t: f64) -> Option<UserEvent> {
    let kind = match wparam {
        WM_MOUSEMOVE => UserEventKind::MouseMove,
        WM_LBUTTONDOWN | WM_RBUTTONDOWN | WM_MBUTTONDOWN | WM_XBUTTONDOWN => UserEventKind::MouseDown,
        WM_LBUTTONUP | WM_RBUTTONUP | WM_MBUTTONUP | WM_XBUTTONUP => UserEventKind::MouseUp,
        WM_MOUSEWHEEL | WM_MOUSEHWHEEL => UserEventKind::Scroll,
        _ => return None,
    };
    Some(UserEvent {
        kind,
        tag: extra as i64,
        t,
    })
}

/// Echo: how far the user really moved the mouse. A hand resting on it or a bumped desk
/// moves the pointer a few pixels, and that paused Echo in 14 of 28 pauses (2026-12-21).
/// Only a move this long from where the pointer rested is the user taking over.
pub const TAKEOVER_PX: i32 = 15;
const REST_S: f64 = 0.4;

#[derive(Debug)]
pub struct Travel {
    from: Option<(i32, i32)>,
    last: f64,
}

impl Travel {
    pub const fn new() -> Self {
        Travel { from: None, last: 0.0 }
    }

    /// A pointer move to `at`: does it count? `ours` is Echo's own move, which only sets
    /// where the user's next one starts.
    pub fn counts(&mut self, at: (i32, i32), ours: bool, t: f64) -> bool {
        if ours || t - self.last > REST_S {
            self.from = Some(at);
        }
        self.last = t;
        let (x, y) = *self.from.get_or_insert(at);
        let (dx, dy) = (i64::from(at.0 - x), i64::from(at.1 - y));
        dx * dx + dy * dy >= i64::from(TAKEOVER_PX).pow(2)
    }
}

impl Default for Travel {
    fn default() -> Self {
        Self::new()
    }
}

/// Echo: what the user did, as far as the hooks can tell. An ordinary key is only
/// `Typed`: which one it was is dropped right here and goes nowhere.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Did {
    Click { at: (i32, i32), right: bool, ms: u32 },
    Keys(String),
    Typed,
}

/// Turns key events into shortcuts ("ctrl+s"), named keys ("enter") or `Typed`.
#[derive(Debug, Default)]
pub struct Shortcuts {
    ctrl: bool,
    alt: bool,
    shift: bool,
    win: bool,
    /// The Windows key went down and nothing else since: on release it opens Start.
    win_alone: bool,
}

impl Shortcuts {
    pub const fn new() -> Self {
        Shortcuts {
            ctrl: false,
            alt: false,
            shift: false,
            win: false,
            win_alone: false,
        }
    }

    pub fn key(&mut self, down: bool, vk: u32) -> Option<Did> {
        match vk {
            0x10 | 0xA0 | 0xA1 => self.shift = down,
            0x11 | 0xA2 | 0xA3 => self.ctrl = down,
            0x12 | 0xA4 | 0xA5 => self.alt = down,
            0x5B | 0x5C => {
                let alone = !down && self.win_alone;
                self.win_alone = down;
                self.win = down;
                return alone.then(|| Did::Keys("win".into()));
            }
            // Lock, browser, volume and media keys change nothing in the task.
            0x14 | 0x90 | 0x91 | 0xA6..=0xB7 | 0xFF => return None,
            _ if !down => return None,
            _ => {
                self.win_alone = false;
                return self.pressed(vk);
            }
        }
        None
    }

    fn pressed(&self, vk: u32) -> Option<Did> {
        let named = match vk {
            0x09 => Some("tab".to_string()),
            0x0D => Some("enter".into()),
            0x1B => Some("escape".into()),
            0x21 => Some("pageup".into()),
            0x22 => Some("pagedown".into()),
            0x23 => Some("end".into()),
            0x24 => Some("home".into()),
            0x25 => Some("left".into()),
            0x26 => Some("up".into()),
            0x27 => Some("right".into()),
            0x28 => Some("down".into()),
            0x2E => Some("delete".into()),
            0x70..=0x7B => Some(format!("f{}", vk - 0x6F)),
            _ => None,
        };
        // Ctrl+Alt is AltGr on many keyboards: it types a character. With the space
        // bar it is Echo's own hotkey.
        let altgr = self.ctrl && self.alt;
        if named.is_none() && altgr {
            return (vk != 0x20).then_some(Did::Typed);
        }
        let name = match (named, self.ctrl || self.alt || self.win) {
            (Some(n), _) => n,
            (None, false) => return Some(Did::Typed),
            (None, true) => match vk {
                0x08 => "backspace".into(),
                0x20 => "space".into(),
                0x30..=0x39 | 0x41..=0x5A => char::from(vk as u8).to_ascii_lowercase().to_string(),
                0xBB => "plus".into(),
                0xBC => "comma".into(),
                0xBD => "minus".into(),
                0xBE => "period".into(),
                _ => return Some(Did::Keys("?".into())),
            },
        };
        let mut keys = String::new();
        for (on, m) in [(self.ctrl, "ctrl+"), (self.alt, "alt+"), (self.shift, "shift+"), (self.win, "win+")] {
            if on {
                keys.push_str(m);
            }
        }
        Some(Did::Keys(keys + &name))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::keys::EXTRA_INFO;

    #[test]
    fn typing_never_says_which_key_it_was() {
        let mut s = Shortcuts::new();
        // Every key that puts a character somewhere, with and without Shift or AltGr.
        let chars: Vec<u32> = (0x30..=0x39).chain(0x41..=0x5A).chain(0x60..=0x6F).chain(0xBA..=0xC0).chain(0xDB..=0xDF).chain([0x08, 0x20, 0xE2, 0xE7]).collect();
        for &vk in &chars {
            assert_eq!(s.key(true, vk), Some(Did::Typed), "{vk:#x}");
            assert_eq!(s.key(false, vk), None);
        }
        s.key(true, 0xA0);
        for &vk in &chars {
            assert_eq!(s.key(true, vk), Some(Did::Typed), "shift {vk:#x}");
        }
        s.key(false, 0xA0);
        s.key(true, 0xA2);
        s.key(true, 0xA5);
        for vk in chars.iter().copied().filter(|vk| *vk != 0x20) {
            assert_eq!(s.key(true, vk), Some(Did::Typed), "altgr {vk:#x}");
        }
        assert_eq!(s.key(true, 0x20), None, "Ctrl+Alt+Space is Echo's own hotkey");
    }

    #[test]
    fn shortcuts_and_named_keys_are_told() {
        let mut s = Shortcuts::new();
        let keys = |k: &str| Some(Did::Keys(k.into()));
        assert_eq!(s.key(true, 0x0D), keys("enter"));
        assert_eq!(s.key(true, 0x73), keys("f4"));
        s.key(true, 0xA2);
        assert_eq!(s.key(true, 0x53), keys("ctrl+s"));
        s.key(true, 0xA0);
        assert_eq!(s.key(true, 0x53), keys("ctrl+shift+s"));
        assert_eq!(s.key(true, 0xBA), keys("?"), "no name that is the same on every keyboard");
        s.key(false, 0xA2);
        assert_eq!(s.key(true, 0x09), keys("shift+tab"));
        s.key(false, 0xA0);
        // The Windows key alone opens Start; with another key it is a shortcut.
        assert_eq!(s.key(true, 0x5B), None);
        assert_eq!(s.key(false, 0x5B), keys("win"));
        s.key(true, 0x5B);
        assert_eq!(s.key(true, 0x45), keys("win+e"));
        assert_eq!(s.key(false, 0x5B), None);
        assert_eq!(s.key(true, 0xAF), None, "volume");
    }

    #[test]
    fn only_a_real_mouse_move_takes_over() {
        let mut m = Travel::new();
        // A resting hand: a few pixels back and forth, for a long time.
        for i in 0..200 {
            assert!(!m.counts((500 + i % 4, 300 - i % 3), false, f64::from(i) * 0.01));
        }
        // A real move.
        assert!(!m.counts((506, 300), false, 2.01));
        assert!(m.counts((520, 306), false, 2.02));
        // Echo flies the pointer far away: the next bump there is still a bump.
        assert!(!m.counts((1900, 900), true, 2.03));
        assert!(!m.counts((1902, 901), false, 2.04));
        assert!(m.counts((1880, 890), false, 2.05));
        // After a rest, counting starts again from there.
        assert!(!m.counts((1870, 890), false, 3.0));
    }
    use freefall_client_core::safety::{Decision, InputArbiter};

    #[test]
    fn user_escape_twice_kills_and_agent_input_is_ignored() {
        let mut a = InputArbiter::new();
        let esc = |t| keyboard(WM_KEYDOWN, VK_ESCAPE, 0, t).unwrap();
        assert_eq!(a.observe(esc(0.0), true), Decision::Interrupt);
        assert_eq!(a.observe(esc(0.4), true), Decision::KillAll);
        // The agent's own Esc (tagged) never counts toward Esc twice.
        let mut a = InputArbiter::new();
        let ours = |t| keyboard(WM_KEYDOWN, VK_ESCAPE, EXTRA_INFO, t).unwrap();
        assert_eq!(a.observe(ours(0.0), true), Decision::Ignore);
        assert_eq!(a.observe(ours(0.1), true), Decision::Ignore);
        assert!(!a.kill.stopped());
    }

    #[test]
    fn a_failed_message_loop_stops_instead_of_spinning() {
        assert_eq!(pumped(1), Pumped::Message);
        assert_eq!(pumped(0), Pumped::Quit);
        assert_eq!(pumped(-1), Pumped::Failed, "-1 is an error, not a message");
        let mut a = InputArbiter::new();
        let d: Vec<Decision> = hooks_lost(5.0).into_iter().map(|e| a.observe(e, false)).collect();
        assert_eq!(d.last(), Some(&Decision::KillAll), "losing the hooks stops the session");
    }

    #[test]
    fn user_clicks_take_over_and_unknown_messages_are_skipped() {
        let mut a = InputArbiter::new();
        assert_eq!(
            a.observe(mouse(WM_LBUTTONDOWN, 0, 1.0).unwrap(), true),
            Decision::Interrupt
        );
        assert_eq!(
            a.observe(mouse(WM_LBUTTONDOWN, EXTRA_INFO, 1.1).unwrap(), true),
            Decision::Ignore
        );
        assert_eq!(
            keyboard(WM_SYSKEYDOWN, 0x12, 0, 0.0).unwrap().kind,
            UserEventKind::KeyDown { escape: false }
        );
        assert_eq!(mouse(WM_MOUSEHWHEEL, 0, 0.0).unwrap().kind, UserEventKind::Scroll);
        assert!(mouse(0x0999, 0, 0.0).is_none());
        assert!(keyboard(0x0999, VK_ESCAPE, 0, 0.0).is_none());
    }

    #[test]
    fn only_the_users_presses_and_scrolls_stop_a_typed_line() {
        let user = |e: Option<UserEvent>| counts_as_user_input(&e.unwrap());
        assert!(user(keyboard(WM_KEYDOWN, VK_ESCAPE, 0, 0.0)));
        assert!(user(keyboard(WM_SYSKEYDOWN, 0x12, 0, 0.0)));
        assert!(user(mouse(WM_RBUTTONDOWN, 0, 0.0)));
        assert!(user(mouse(WM_MOUSEWHEEL, 0, 0.0)));
        // The agent's own typing is tagged and never stops itself.
        assert!(!user(keyboard(WM_KEYDOWN, 0x41, EXTRA_INFO, 0.0)));
        assert!(!user(mouse(WM_LBUTTONDOWN, EXTRA_INFO, 0.0)));
        // Releases and a bumped mouse do not count.
        assert!(!user(keyboard(WM_KEYUP, 0x10, 0, 0.0)));
        assert!(!user(mouse(WM_LBUTTONUP, 0, 0.0)));
        assert!(!user(mouse(WM_MOUSEMOVE, 0, 0.0)));
    }
}
