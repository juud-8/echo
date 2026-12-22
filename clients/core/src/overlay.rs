//! Echo: what the on-screen companion shows, as on macOS: the Drop flies to
//! each pointer target and the click waits for it to land (at most ~0.2 s:
//! the real pointer must not get there first), its pill shows the brain's label, `say` text shows in a bubble,
//! and the end of the task shows a check or a stop.

/// The on-screen companion. Every call returns at once; drawing happens on
/// the companion's own thread.
pub trait Overlay {
    fn supports_draw(&self) -> bool {
        false
    }
    fn draw(&mut self, _ink: Ink) -> Result<(), String> {
        Err("drawing unavailable".into())
    }
    fn clear(&mut self) {}
    /// The brain's label ("Thinking", "Working", "Waiting for you", ...).
    fn label(&mut self, label: &str, detail: Option<&str>);
    /// Fly to the pointer target of the next line, in global points. Returns how
    /// long the flight takes: the line runs when it lands.
    fn fly_to(&mut self, x: f64, y: f64) -> std::time::Duration;
    /// Text the agent says to the user.
    fn say(&mut self, text: &str);
    /// The task ended: done (true), or stopped or failed (false).
    fn finish(&mut self, ok: bool);
}

/// Validated frame coordinates stay tied to the command's original capture.
#[derive(Clone, Debug)]
pub struct Ink {
    pub shape: String,
    pub args: serde_json::Value,
    pub mapping: crate::plan::Mapping,
    pub ttl_ms: u64,
}
