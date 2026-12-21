//! The bar's connection to the Echo bridge (ws://127.0.0.1:8792/v1, the
//! loopback-only port, with the bridge's token from bridge\token.txt). It
//! starts the bridge when nothing answers, reconnects, and hands each message
//! to the bar's window.

use std::collections::VecDeque;
use std::io::ErrorKind;
use std::net::{SocketAddr, TcpStream};
use std::sync::mpsc::{Receiver, Sender, TryRecvError, channel};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use serde_json::{Value, json};
use tungstenite::client::IntoClientRequest;
use tungstenite::{Message, WebSocket};
use windows::Win32::Foundation::{HWND, LPARAM, WPARAM};
use windows::Win32::UI::WindowsAndMessaging::PostMessageW;

use crate::store;

/// The bridge's loopback-only port (ECHO_LOCAL_PORT, as the bridge reads it).
pub fn local_port() -> u16 {
    std::env::var("ECHO_LOCAL_PORT")
        .ok()
        .and_then(|v| v.parse().ok())
        .unwrap_or(8792)
}

/// Messages from the bridge (and the link's own `_link` states) wait here;
/// the window is told with `notify` each time.
pub struct Link {
    pub inbox: Arc<Mutex<VecDeque<Value>>>,
    out: Sender<String>,
}

impl Link {
    pub fn start(hwnd: HWND, notify: u32) -> Link {
        let inbox = Arc::new(Mutex::new(VecDeque::new()));
        let (out, rx) = channel();
        let shared = inbox.clone();
        let h = hwnd.0 as usize;
        std::thread::Builder::new()
            .name("echo-link".into())
            .spawn(move || run(rx, shared, h, notify))
            .expect("link thread");
        Link { inbox, out }
    }

    pub fn send(&self, msg: Value) {
        let _ = self.out.send(msg.to_string());
    }

    pub fn take(&self) -> Vec<Value> {
        self.inbox.lock().map(|mut q| q.drain(..).collect()).unwrap_or_default()
    }
}

fn push(inbox: &Mutex<VecDeque<Value>>, hwnd: usize, notify: u32, v: Value) {
    if let Ok(mut q) = inbox.lock() {
        q.push_back(v);
    }
    // SAFETY: posting to the bar's own window (a no-op if it is gone).
    unsafe {
        let _ = PostMessageW(Some(HWND(hwnd as *mut _)), notify, WPARAM(0), LPARAM(0));
    }
}

fn connect() -> Result<WebSocket<TcpStream>, String> {
    let token = std::fs::read_to_string(store::home().join("bridge").join("token.txt"))
        .map_err(|_| "no token yet".to_string())?;
    let addr = SocketAddr::from(([127, 0, 0, 1], local_port()));
    let stream =
        TcpStream::connect_timeout(&addr, Duration::from_millis(300)).map_err(|e| format!("not running: {e}"))?;
    stream.set_nodelay(true).ok();
    stream.set_read_timeout(Some(Duration::from_secs(3))).ok();
    let mut req = format!("ws://127.0.0.1:{}/v1", local_port())
        .into_client_request()
        .map_err(|e| e.to_string())?;
    let value = format!("Bearer {}", token.trim())
        .parse()
        .map_err(|_| "bad token".to_string())?;
    req.headers_mut().insert("Authorization", value);
    let (ws, _) = tungstenite::client::client(req, stream).map_err(|e| format!("handshake: {e}"))?;
    Ok(ws)
}

fn python_for_bridge(home: &std::path::Path) -> std::path::PathBuf {
    let candidates = [
        home.join(".venv").join("Scripts").join("pythonw.exe"),
        home.join(".venv").join("Scripts").join("python.exe"),
        home.join("bridge").join(".venv").join("Scripts").join("pythonw.exe"),
        home.join("brain").join("python").join("pythonw.exe"),
        home.join("brain").join("python").join("python.exe"),
    ];
    candidates
        .into_iter()
        .find(|p| p.is_file())
        .unwrap_or_else(|| home.join("brain").join("python").join("pythonw.exe"))
}

/// Starts the bridge (it runs the brain and the client) without a window.
fn start_bridge() -> bool {
    use std::os::windows::process::CommandExt;
    let home = store::home();
    let bridge = home.join("bridge");
    let pythonw = python_for_bridge(&home);
    const CREATE_NO_WINDOW: u32 = 0x0800_0000;
    const DETACHED_PROCESS: u32 = 0x0000_0008;
    let started = std::process::Command::new(&pythonw)
        .arg(bridge.join("bridge.py"))
        .current_dir(&bridge)
        .creation_flags(CREATE_NO_WINDOW | DETACHED_PROCESS)
        .spawn();
    match started {
        Ok(_) => true,
        Err(e) => {
            store::log(&format!("could not start the bridge ({}): {e}", pythonw.display()));
            false
        }
    }
}

fn run(rx: Receiver<String>, inbox: Arc<Mutex<VecDeque<Value>>>, hwnd: usize, notify: u32) {
    let mut started_at: Option<Instant> = None;
    let mut was_up = false;
    loop {
        match connect() {
            Ok(mut ws) => {
                was_up = true;
                started_at = None;
                push(&inbox, hwnd, notify, json!({"type": "_link", "state": "up"}));
                for m in [json!({"type": "hello"}), json!({"type": "settings.get"})] {
                    let _ = ws.send(Message::text(m.to_string()));
                }
                let _ = ws.get_mut().set_read_timeout(Some(Duration::from_millis(50)));
                let why = serve(&mut ws, &rx, &inbox, hwnd, notify);
                store::log(&format!("link down: {why}"));
                if why == "quit" {
                    return;
                }
                push(&inbox, hwnd, notify, json!({"type": "_link", "state": "down"}));
            }
            Err(_) => {
                // Nothing answers: start Echo (once; it takes a few seconds).
                let waited = started_at.map(|t| t.elapsed());
                match waited {
                    None => {
                        let ok = start_bridge();
                        started_at = Some(Instant::now());
                        let state = if ok { "starting" } else { "failed" };
                        push(&inbox, hwnd, notify, json!({"type": "_link", "state": state}));
                    }
                    Some(w) if w > Duration::from_secs(90) => {
                        push(&inbox, hwnd, notify, json!({"type": "_link", "state": "failed"}));
                        started_at = Some(Instant::now()); // and try again
                        let _ = start_bridge();
                    }
                    Some(_) if was_up => {
                        push(&inbox, hwnd, notify, json!({"type": "_link", "state": "starting"}));
                    }
                    Some(_) => {}
                }
                // Drop requests while there is nothing to send them to,
                // except quitting.
                loop {
                    match rx.try_recv() {
                        Ok(m) if m.contains("\"app.quit\"") => return,
                        Ok(_) => {}
                        Err(TryRecvError::Empty) => break,
                        Err(TryRecvError::Disconnected) => return,
                    }
                }
                std::thread::sleep(Duration::from_millis(400));
            }
        }
    }
}

fn serve(
    ws: &mut WebSocket<TcpStream>,
    rx: &Receiver<String>,
    inbox: &Mutex<VecDeque<Value>>,
    hwnd: usize,
    notify: u32,
) -> String {
    loop {
        loop {
            match rx.try_recv() {
                Ok(m) => {
                    let quit = m.contains("\"app.quit\"");
                    if let Err(e) = ws.send(Message::text(m)) {
                        return e.to_string();
                    }
                    if quit {
                        let _ = ws.flush();
                        return "quit".into();
                    }
                }
                Err(TryRecvError::Empty) => break,
                Err(TryRecvError::Disconnected) => return "quit".into(),
            }
        }
        match ws.read() {
            Ok(Message::Text(t)) => {
                if let Ok(v) = serde_json::from_str::<Value>(t.as_str()) {
                    push(inbox, hwnd, notify, v);
                }
            }
            Ok(Message::Close(_)) => return "closed".into(),
            Ok(_) => {}
            Err(tungstenite::Error::Io(e)) if matches!(e.kind(), ErrorKind::WouldBlock | ErrorKind::TimedOut) => {
                let _ = ws.flush(); // answers pings
            }
            Err(e) => return e.to_string(),
        }
    }
}
