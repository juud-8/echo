//! The OS seams. Each client implements these for its platform; `fakes`
//! implements them for tests on any OS.

use crate::plan::PlannedEvent;
use crate::privacy::{AxNode, CapturePlan, ProcessProbe, TargetBinding, WindowInfo};
use crate::protocol::{AxElement, DisplayInfo, Mode};

/// One encoded frame.
#[derive(Debug, Clone)]
pub struct Frame {
    pub jpeg: Vec<u8>,
    pub width: u32,
    pub height: u32,
    /// The process the pixels came from: Some(binding) for a Private-mode
    /// frame built only from that process's windows, None for full screen.
    pub owner: Option<TargetBinding>,
    /// Echo: where this frame differs from the previous one of the same
    /// area, in frame pixels [x, y, w, h]; [] = nothing changed; None =
    /// unknown (first frame, another area, or a backend that does not say).
    /// The brain's small-change rule reads it (frame.meta changed_rect).
    pub changed_rect: Option<Vec<i64>>,
    /// Echo: exact count of pixels whose color changed beyond tolerance.
    /// Used for settle detection so sparse noise (e.g. two tiny indicators on
    /// opposite sides of the desktop whose bounding box spans 35% of the
    /// frame) never forces every action to hit SETTLE_MAX_S.
    pub changed_pixels: Option<u64>,
}

/// Echo: the microphone, as PCM16 mono at 24 kHz (protocol media kind 2).
/// Opened only while Live mode is on; closed when it ends.
pub trait Microphone {
    fn start(&mut self) -> Result<(), String>;
    /// Everything captured since the last read (empty: nothing yet).
    fn read(&mut self) -> Vec<u8>;
    fn stop(&mut self);
    /// Optional local duplex output, PCM16 mono 24 kHz. Never called for phone audio.
    fn play_voice(&mut self, _pcm: &[u8]) {}
    fn flush_voice(&mut self) {}
}

/// Echo: tells which control the user clicked and which shortcut they pressed,
/// while Echo guides them or watches a task. Off, it reads nothing at all.
pub trait Watcher {
    fn set(&mut self, on: bool);
    /// What the user did since the last call, in order.
    fn drain(&mut self) -> Vec<crate::protocol::UserDid>;
}

pub struct NativeCrop {
    pub jpeg: Vec<u8>,
    pub rect: [u32; 4],
    pub size: [u32; 2],
}

pub trait Capture {
    /// Optional Live foreground identity, including owner instance and geometry.
    fn window_stamp(&self) -> Option<String> {
        None
    }
    fn supports_crop(&self) -> bool {
        false
    }
    /// Bind only a sent image to a sequence, never a skipped grab.
    fn sent(&mut self, _display: u32, _seq: u32, _windows: &[WindowInfo]) {}
    fn crop(&self, _display: u32, _seq: u32, _rect: [u32; 4]) -> Option<NativeCrop> {
        None
    }

    /// Re-read the display layout before bounds are used for a frame
    /// (#748). Default: no-op for backends that already read live
    /// coordinates (X11) or cannot change (portal snapshots). The session
    /// calls this at the top of every capture cycle.
    fn refresh(&mut self) {}
    fn displays(&self) -> Vec<DisplayInfo>;
    /// `[x, y, w, h]` of a display in global points.
    fn display_bounds(&self, display: u32) -> Option<[f64; 4]>;
    /// Top-level windows with their owning process (for Private mode).
    fn windows(&self) -> Vec<WindowInfo>;
    /// Capture what `plan` allows: its region, masked to `plan.keep` when set.
    /// Windows: Windows.Graphics.Capture (per window in Private mode).
    /// Linux: X11 per-window capture, or the ScreenCast portal on Wayland.
    fn grab(&mut self, display: u32, plan: &CapturePlan) -> Result<Frame, String>;
    /// Echo: encode the next grab even when nothing changed (a backend that
    /// skips unchanged pictures), for the settled frame.
    fn force_next(&mut self) {}
    /// Echo: stop capturing until the next grab (an idle service: no
    /// capture, so no border around the screen).
    fn pause(&mut self) {}
}

#[derive(Debug, Clone, PartialEq)]
pub enum AxAction {
    Press,
    Focus,
    Insert(String),
}

pub trait Accessibility {
    /// The bound target's accessibility tree, rects in pixels of the frame
    /// that shows `region` at `frame` size. Reads only that process.
    /// Windows: UI Automation. Linux: AT-SPI.
    fn tree(&mut self, target: TargetBinding, region: [f64; 4], frame: [u32; 2]) -> Result<Vec<AxNode>, String>;
    /// Act on an element without the pointer (invoke, focus, set value).
    /// Returns the `observed.via` value: ax-press, ax-focus, ax-insert, ax-value.
    fn act(&mut self, target: TargetBinding, element: &AxElement, action: &AxAction) -> Result<&'static str, String>;
    /// Echo: the bound target's focused element (what Space or Return would
    /// press), for client.state `ax_focus`. Role and name only, never a
    /// value; a password field reports its role and no name. None when the
    /// backend cannot tell (the default): the brain then asks before a Space
    /// or Return, as before.
    fn focus(&mut self, _target: TargetBinding) -> Option<FocusInfo> {
        None
    }

    /// Echo: wait (bounded) until the app in front has processed every
    /// input posted so far. True when it answered; false when unsupported,
    /// hung, or nothing is in front.
    fn settle_input(&mut self) -> bool {
        false
    }
}

/// The focused element as a backend reads it (see `Accessibility::focus`).
#[derive(Debug, Clone, PartialEq, Default)]
pub struct FocusInfo {
    /// The brain's role names: field, document, button, …
    pub role: String,
    /// Its name, else its nearest named ancestor's; empty when none.
    pub title: String,
    /// The title of the dialog around it, if it is in one.
    pub context: Option<String>,
}

pub trait Input {
    /// `input_backend` in session.create.
    fn name(&self) -> &'static str;
    /// Post events. Background mode delivers to `target` only (no pointer
    /// takeover); drive mode posts system input. Returns `observed.via`.
    fn post(
        &mut self,
        events: &[PlannedEvent],
        mode: Mode,
        target: Option<TargetBinding>,
    ) -> Result<&'static str, String>;
    /// Keys and buttons the agent holds down now (`plan::Held::names`). A
    /// backend that posts system input tracks them, leaves them out of its
    /// "user holds a modifier" check, and lets go of them in `release_all`.
    fn held(&self) -> Vec<String> {
        Vec::new()
    }
    /// Let go of everything the agent holds; returns what was released. The
    /// session calls it on Esc twice, user takeover, a failed post, `release
    /// all` and exit. A backend whose post fails part way through also
    /// releases before returning the error.
    fn release_all(&mut self) -> Result<Vec<String>, String> {
        Ok(Vec::new())
    }
    /// Let go as a stop does (Esc twice, takeover, a failed post, exit): a
    /// held mouse button first goes back to where it went down
    /// (`Held::let_go_events`), so the control it was dragged onto does not
    /// fire. Backends that hold a button override it.
    fn let_go(&mut self) -> Result<Vec<String>, String> {
        self.release_all()
    }
    /// Echo: where the system pointer is now, for client.state. None when
    /// the backend cannot tell (the default).
    fn pointer(&self) -> Option<(f64, f64)> {
        None
    }
    /// Echo: `open "Name"` (crate::open): an app, a folder or a link, with
    /// no input events. The session has already refused what Private mode
    /// and dry-run do not allow. Backends without a launcher keep the default.
    fn open(&mut self, _req: &crate::open::OpenRequest) -> Result<crate::open::OpenResult, String> {
        Err("bad_command: this client cannot open apps or folders yet".into())
    }
    /// Echo: whether [`Input::open`] works here (capability `open`).
    fn can_open(&self) -> bool {
        false
    }
    /// Echo: `window.front`: bring a window of the running app `app` to the front, starting
    /// nothing. False when it has no window.
    fn front(&mut self, _app: &str) -> bool {
        false
    }
    /// Echo: whether [`Input::front`] works here (capability `window.front`).
    fn can_front(&self) -> bool {
        false
    }
}

/// Every OS seam a client needs, boxed so the session is OS-neutral.
pub struct Backends {
    pub capture: Box<dyn Capture>,
    pub ax: Box<dyn Accessibility>,
    pub input: Box<dyn Input>,
    pub probe: Box<dyn ProcessProbe>,
}
