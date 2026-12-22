//! Fake OS backends: a fixture frame, a scripted accessibility tree, an input
//! recorder. They run on any OS and never touch the real screen, pointer or
//! keyboard, so the whole client is testable on a Mac.

use std::cell::{Cell, RefCell};
use std::collections::HashMap;
use std::rc::Rc;

use crate::backend::{Accessibility, AxAction, Backends, Capture, FocusInfo, Frame, Input, NativeCrop};
use crate::plan::{Held, PlannedEvent};
use crate::privacy::{AxNode, CapturePlan, ProcessProbe, TargetBinding, WindowInfo};
use crate::protocol::{AxElement, DisplayInfo, Mode};

/// 1280x800 JPEG: white, a blue button-sized block in the middle.
pub const FIXTURE_JPEG: &[u8] = include_bytes!("../fixtures/frame.jpg");
pub const FIXTURE_SIZE: [u32; 2] = [1280, 800];

pub struct FakeCapture {
    pub display: DisplayInfo,
    pub windows: Vec<WindowInfo>,
    /// The owner the next frames report (Private mode). None = full screen.
    pub owner: Option<TargetBinding>,
    pub grabs: Rc<RefCell<u32>>,
    /// Echo: the changed_rect each next grab reports (then None).
    pub changes: Rc<RefCell<std::collections::VecDeque<Vec<i64>>>>,
    /// Echo: whether a part of the frame can still be cut out (no by default).
    pub crops: Rc<Cell<bool>>,
}

impl FakeCapture {
    pub fn new() -> Self {
        FakeCapture {
            display: DisplayInfo {
                id: 1,
                width_pt: 1280.0,
                height_pt: 800.0,
                scale: 1.0,
                origin: [0.0, 0.0],
            },
            windows: Vec::new(),
            owner: None,
            grabs: Rc::new(RefCell::new(0)),
            changes: Rc::default(),
            crops: Rc::default(),
        }
    }
}

impl Default for FakeCapture {
    fn default() -> Self {
        Self::new()
    }
}

impl Capture for FakeCapture {
    fn crop(&self, _display: u32, _seq: u32, rect: [u32; 4]) -> Option<NativeCrop> {
        self.crops.get().then(|| NativeCrop {
            jpeg: FIXTURE_JPEG.to_vec(),
            rect,
            size: FIXTURE_SIZE,
        })
    }
    fn displays(&self) -> Vec<DisplayInfo> {
        vec![self.display.clone()]
    }
    fn display_bounds(&self, display: u32) -> Option<[f64; 4]> {
        (display == self.display.id).then_some([
            self.display.origin[0],
            self.display.origin[1],
            self.display.width_pt,
            self.display.height_pt,
        ])
    }
    fn windows(&self) -> Vec<WindowInfo> {
        self.windows.clone()
    }
    fn grab(&mut self, _display: u32, plan: &CapturePlan) -> Result<Frame, String> {
        *self.grabs.borrow_mut() += 1;
        // The fixture stands in for whatever the plan allows; Private-mode
        // frames report the owner the test set.
        let owner = if plan.keep.is_some() { self.owner } else { None };
        Ok(Frame {
            jpeg: FIXTURE_JPEG.to_vec(),
            width: FIXTURE_SIZE[0],
            height: FIXTURE_SIZE[1],
            owner,
            changed_rect: self.changes.borrow_mut().pop_front(),
            changed_pixels: None,
        })
    }
}

#[derive(Default)]
pub struct FakeAccessibility {
    pub tree: Rc<RefCell<Vec<AxNode>>>,
    pub acted: Rc<RefCell<Vec<(String, AxAction)>>>,
    pub reads: Rc<RefCell<Vec<TargetBinding>>>,
    /// What `focus` reports (Echo): None by default, as before.
    pub focus: Rc<RefCell<Option<FocusInfo>>>,
}

impl Accessibility for FakeAccessibility {
    fn focus(&mut self, _target: TargetBinding) -> Option<FocusInfo> {
        self.focus.borrow().clone()
    }
    fn tree(&mut self, target: TargetBinding, _region: [f64; 4], _frame: [u32; 2]) -> Result<Vec<AxNode>, String> {
        self.reads.borrow_mut().push(target);
        Ok(self.tree.borrow().clone())
    }
    fn act(&mut self, _target: TargetBinding, element: &AxElement, action: &AxAction) -> Result<&'static str, String> {
        let name = element.title.clone().or(element.label.clone()).unwrap_or_default();
        self.acted.borrow_mut().push((name, action.clone()));
        Ok(match action {
            AxAction::Press => "ax-press",
            AxAction::Focus => "ax-focus",
            AxAction::Insert(_) => "ax-insert",
        })
    }
}

/// Records what would be posted and what the agent would hold. `fail_after`
/// makes the next post stop after that many events, like a SendInput call
/// that Windows cuts short; the fake then releases, as a real backend must.
#[derive(Default)]
pub struct FakeInput {
    pub posted: Rc<RefCell<Vec<(Mode, PlannedEvent)>>>,
    pub held: Rc<RefCell<Held>>,
    /// Every release, with what it let go of.
    pub released: Rc<RefCell<Vec<Vec<String>>>>,
    pub fail_after: Rc<RefCell<Option<usize>>>,
    /// Echo: every `open` request the session passed on.
    pub opened: Rc<RefCell<Vec<crate::open::OpenRequest>>>,
    /// Echo: whether this fake opens (false: like a client without a launcher).
    pub open_works: Rc<RefCell<bool>>,
}

impl Input for FakeInput {
    fn name(&self) -> &'static str {
        "fake"
    }
    fn post(
        &mut self,
        events: &[PlannedEvent],
        mode: Mode,
        target: Option<TargetBinding>,
    ) -> Result<&'static str, String> {
        assert!(
            !mode.posts_nothing(),
            "dry-run and guide must never reach an input backend"
        );
        let cut = self.fail_after.borrow_mut().take();
        for e in events.iter().take(cut.unwrap_or(usize::MAX)) {
            self.posted.borrow_mut().push((mode, e.clone()));
            self.held.borrow_mut().apply(e);
        }
        if cut.is_some_and(|n| n < events.len()) {
            self.release_all()?;
            return Err("input: blocked part way (fake)".into());
        }
        Ok(if mode == Mode::Background && target.is_some() {
            "pid-events"
        } else {
            "hid-events"
        })
    }
    fn open(&mut self, req: &crate::open::OpenRequest) -> Result<crate::open::OpenResult, String> {
        if !*self.open_works.borrow() {
            return Err("bad_command: this client cannot open apps or folders yet".into());
        }
        self.opened.borrow_mut().push(req.clone());
        let link = crate::open::link_url(&req.name).ok().flatten();
        Ok(crate::open::OpenResult {
            kind: match &link {
                Some(l) if l.starts_with("mailto:") => "draft",
                Some(_) => "url",
                None => "app",
            },
            opened_app: (req.activate && link.is_none()).then(|| req.name.clone()),
        })
    }
    fn front(&mut self, app: &str) -> bool {
        self.opened.borrow_mut().push(crate::open::OpenRequest {
            name: format!("front {app}"),
            activate: true,
            target: None,
            target_name: None,
        });
        true
    }
    fn can_front(&self) -> bool {
        true
    }
    fn can_open(&self) -> bool {
        *self.open_works.borrow()
    }
    fn held(&self) -> Vec<String> {
        self.held.borrow().names()
    }
    fn release_all(&mut self) -> Result<Vec<String>, String> {
        let ups = self.held.borrow().release_events();
        self.release_with(ups)
    }
    fn let_go(&mut self) -> Result<Vec<String>, String> {
        let ups = self.held.borrow().let_go_events();
        self.release_with(ups)
    }
}

impl FakeInput {
    fn release_with(&mut self, ups: Vec<PlannedEvent>) -> Result<Vec<String>, String> {
        let names = self.held.borrow().names();
        let mode = self.posted.borrow().last().map(|(m, _)| *m).unwrap_or(Mode::Drive);
        self.posted.borrow_mut().extend(ups.into_iter().map(|e| (mode, e)));
        self.held.borrow_mut().clear();
        self.released.borrow_mut().push(names.clone());
        Ok(names)
    }
}

#[derive(Default, Clone)]
pub struct FakeProbe {
    pub alive: Rc<RefCell<HashMap<u32, u64>>>,
    /// Echo: the app in front (None: unknown, the default).
    pub front: Rc<RefCell<Option<TargetBinding>>>,
}

impl ProcessProbe for FakeProbe {
    fn start_time(&self, pid: u32) -> Option<u64> {
        self.alive.borrow().get(&pid).copied()
    }
    fn frontmost(&self) -> Option<TargetBinding> {
        *self.front.borrow()
    }
}

/// Handles to inspect the fakes after they are boxed into `Backends`.
pub struct FakeHandles {
    pub grabs: Rc<RefCell<u32>>,
    pub changes: Rc<RefCell<std::collections::VecDeque<Vec<i64>>>>,
    pub crops: Rc<Cell<bool>>,
    pub tree: Rc<RefCell<Vec<AxNode>>>,
    pub acted: Rc<RefCell<Vec<(String, AxAction)>>>,
    pub ax_reads: Rc<RefCell<Vec<TargetBinding>>>,
    pub posted: Rc<RefCell<Vec<(Mode, PlannedEvent)>>>,
    pub held: Rc<RefCell<Held>>,
    pub released: Rc<RefCell<Vec<Vec<String>>>>,
    pub fail_after: Rc<RefCell<Option<usize>>>,
    pub alive: Rc<RefCell<HashMap<u32, u64>>>,
    /// The fake accessibility's focus report (Echo).
    pub focus: Rc<RefCell<Option<FocusInfo>>>,
    /// Echo: `open` requests, and whether the fake opens at all.
    pub opened: Rc<RefCell<Vec<crate::open::OpenRequest>>>,
    pub open_works: Rc<RefCell<bool>>,
    /// Echo: the fake probe's front app.
    pub front: Rc<RefCell<Option<TargetBinding>>>,
}

/// Fake backends. `target` makes the fake capture report frames from that
/// app instance and lists one window for it; it is also alive in the probe.
pub fn backends(target: Option<TargetBinding>) -> (Backends, FakeHandles) {
    let mut capture = FakeCapture::new();
    let probe = FakeProbe::default();
    if let Some(t) = target {
        capture.owner = Some(t);
        capture.windows.push(WindowInfo {
            owner: t,
            rect: [100.0, 100.0, 800.0, 500.0],
            on_screen: true,
        });
        probe.alive.borrow_mut().insert(t.pid, t.start_time);
    }
    let ax = FakeAccessibility::default();
    let input = FakeInput::default();
    let handles = FakeHandles {
        grabs: capture.grabs.clone(),
        changes: capture.changes.clone(),
        crops: capture.crops.clone(),
        tree: ax.tree.clone(),
        acted: ax.acted.clone(),
        ax_reads: ax.reads.clone(),
        focus: ax.focus.clone(),
        posted: input.posted.clone(),
        held: input.held.clone(),
        released: input.released.clone(),
        fail_after: input.fail_after.clone(),
        alive: probe.alive.clone(),
        opened: input.opened.clone(),
        open_works: input.open_works.clone(),
        front: probe.front.clone(),
    };
    (
        Backends {
            capture: Box::new(capture),
            ax: Box::new(ax),
            input: Box::new(input),
            probe: Box::new(probe),
        },
        handles,
    )
}

/// Echo: a confirmation dialog for tests. Each question gets the next
/// scripted answer (None: never answers on its own); `asked` records the
/// summaries and waits, `closed` how many were taken off the screen.
#[derive(Default, Clone)]
pub struct FakeConfirmer {
    pub script: Rc<RefCell<Vec<Option<crate::safety::ConfirmAnswer>>>>,
    pub asked: Rc<RefCell<Vec<(String, f64)>>>,
    pub closed: Rc<RefCell<u32>>,
}

struct FakePending {
    answer: Option<crate::safety::ConfirmAnswer>,
    closed: Rc<RefCell<u32>>,
}

impl crate::safety::PendingConfirm for FakePending {
    fn answer(&mut self) -> Option<crate::safety::ConfirmAnswer> {
        self.answer
    }
    fn close(&mut self) {
        *self.closed.borrow_mut() += 1;
    }
}

impl crate::safety::Confirmer for FakeConfirmer {
    fn ask(&mut self, summary: &str, seconds: f64) -> Result<Box<dyn crate::safety::PendingConfirm>, String> {
        self.asked.borrow_mut().push((summary.to_string(), seconds));
        let mut script = self.script.borrow_mut();
        let answer = if script.is_empty() { None } else { script.remove(0) };
        Ok(Box::new(FakePending {
            answer,
            closed: self.closed.clone(),
        }))
    }
}

/// Echo: an on-screen companion that records what it was asked to show.
#[derive(Default, Clone)]
pub struct FakeOverlay {
    pub shown: Rc<RefCell<Vec<String>>>,
    /// How long each flight takes (zero: nothing waits).
    pub flight: std::time::Duration,
}

impl crate::overlay::Overlay for FakeOverlay {
    fn label(&mut self, label: &str, detail: Option<&str>) {
        self.shown
            .borrow_mut()
            .push(format!("label {label} {}", detail.unwrap_or("-")));
    }
    fn fly_to(&mut self, x: f64, y: f64) -> std::time::Duration {
        self.shown.borrow_mut().push(format!("fly {x:.0} {y:.0}"));
        self.flight
    }
    fn say(&mut self, text: &str) {
        self.shown.borrow_mut().push(format!("say {text}"));
    }
    fn finish(&mut self, ok: bool) {
        self.shown.borrow_mut().push(format!("finish {ok}"));
    }
}

/// Echo: a microphone for tests: hands out `chunks` one per read once
/// started, and records whether it is open.
#[derive(Default)]
pub struct FakeMic {
    pub chunks: Rc<RefCell<std::collections::VecDeque<Vec<u8>>>>,
    pub open: Rc<RefCell<bool>>,
    pub opened: Rc<RefCell<u32>>,
}

impl crate::backend::Microphone for FakeMic {
    fn start(&mut self) -> Result<(), String> {
        *self.open.borrow_mut() = true;
        *self.opened.borrow_mut() += 1;
        Ok(())
    }
    fn read(&mut self) -> Vec<u8> {
        if *self.open.borrow() {
            self.chunks.borrow_mut().pop_front().unwrap_or_default()
        } else {
            Vec::new()
        }
    }
    fn stop(&mut self) {
        *self.open.borrow_mut() = false;
    }
}
