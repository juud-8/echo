"use strict";
const $ = (id) => document.getElementById(id);
const KEY = "echo.key";
let ws = null, opened = false, retry = 0, timer = 0, alive = 0;
let showScreen = true, confirmId = null, confirmFor = "", frameUrl = null, live = false, busy = false, paused = false;
let audio = null; // {ctx, stream, node, playing:Set, at}
let micWanted = false;
let undo = 0, asks = false, asked = "", asksTimer = 0, confirmTimer = 0; // edits to take back; Echo waits for an answer

// The key arrives after "#" so it is never sent in a web request. It stays in
// the address in Safari so "Add to Home Screen" carries it into the installed app.
const store = { get() { try { return localStorage.getItem(KEY) || ""; } catch { return ""; } },
                set(v) { try { v ? localStorage.setItem(KEY, v) : localStorage.removeItem(KEY); } catch {} } };
function keyFromLink() { return new URLSearchParams(location.hash.slice(1)).get("key") || ""; }
let key = keyFromLink() || store.get();
if (key) store.set(key);
if (navigator.standalone && location.hash) history.replaceState(null, "", "/");
addEventListener("hashchange", () => { const k = keyFromLink(); if (k) { key = k; store.set(k); connect(); } });

const send = (m) => {
  if (ws && ws.readyState === 1) { ws.send(JSON.stringify(m)); return true; }
  return false;
};
function say(text, cls) {
  if (!text) return;
  const last = $("log").lastElementChild;
  if (last && last.textContent === text && cls !== "me") {  // the reply, and then the end of its task
    if (cls) last.className = cls;
    return;
  }
  const p = document.createElement("p");
  p.textContent = text; p.className = cls || "";
  $("log").append(p);
  while ($("log").childElementCount > 200) $("log").firstChild.remove();
  $("log").scrollTop = $("log").scrollHeight;
}
function render() {
  const on = opened, waits = on && (confirmId || asks);
  $("dot").className = "dot" + (on ? (waits ? " asks" : busy || live ? " busy" : " ok") : "");
  document.title = waits ? "Echo needs your answer" : "Echo";
  $("after").hidden = !on || !undo || busy || paused || !!confirmId;
  keepAwake(on && (busy || waits));
  $("state").textContent = !on ? "Can't reach your PC. Retrying…" : waits ? "Needs your answer" : paused ? "Paused" : busy ? "Working" : live ? "Live" : "Ready";
  $("working").hidden = !on || !(busy || paused || live);
  $("resume").hidden = !paused;
  $("send").disabled = $("mic").disabled = !on;
  $("mic").setAttribute("aria-pressed", String(!!audio));
  $("mic").setAttribute("aria-label", audio ? "Stop talking to Echo" : "Talk to Echo");
}
// The phone must not lock while Echo works or waits for an answer.
let awake = null;
async function keepAwake(on) {
  if (!navigator.wakeLock || on === !!awake) return;
  if (!on) { const w = awake; awake = null; w.release && w.release().catch(() => {}); return; }
  if (document.hidden) return;
  awake = {}; // asked for
  try {
    const w = await navigator.wakeLock.request("screen");
    if (!awake) { w.release().catch(() => {}); return; } // over in the meantime
    awake = w; w.onrelease = () => { if (awake === w) awake = null; };
  } catch { awake = null; }
}
// Two short tones and a buzz. Browsers allow sound only after a tap on the page.
let chime = null;
addEventListener("click", () => {
  if (!chime && window.AudioContext) { chime = new AudioContext(); chime.resume().catch(() => {}); }
}, { once: true });
function alertMe() {
  if (navigator.vibrate) navigator.vibrate([120, 80, 120]);
  if (!chime || chime.state !== "running") return;
  [660, 880].forEach((hz, i) => {
    const at = chime.currentTime + i * 0.16, o = chime.createOscillator(), g = chime.createGain();
    o.frequency.value = hz; g.gain.setValueAtTime(0.0001, at);
    g.gain.exponentialRampToValueAtTime(0.18, at + 0.02); g.gain.exponentialRampToValueAtTime(0.0001, at + 0.15);
    o.connect(g).connect(chime.destination); o.start(at); o.stop(at + 0.16);
  });
}
function subscribe() {
  if (showScreen && !document.hidden) {
    const zoom = $("screen").classList.contains("zoom");
    send(zoom ? { type: "screen.subscribe", fps: 2, quality: "high", max_width: 1920 }
              : { type: "screen.subscribe", fps: 2, max_width: 1080 });
  } else send({ type: "screen.unsubscribe" });
}
function askPair(error) {
  $("pair").hidden = false; $("pairError").textContent = error || ""; $("key").focus();
}

function connect() {
  clearTimeout(timer);
  if (ws) { ws.onclose = ws.onmessage = null; ws.close(); ws = null; }
  opened = false;
  if (!/^[\w-]{32,}$/.test(key)) { askPair(key ? "That key doesn't look right." : ""); return; }
  $("pair").hidden = true;
  const s = ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/v1`,
                               ["echo.v1", "bearer." + key]);
  s.binaryType = "arraybuffer";
  s.onopen = () => { opened = true; retry = 0; alive = Date.now(); send({ type: "hello" }); subscribe(); render(); };
  s.onmessage = (e) => { alive = Date.now(); typeof e.data === "string" ? onMessage(JSON.parse(e.data)) : onBinary(e.data); };
  s.onclose = async () => {
    const was = opened;
    opened = busy = paused = live = asks = false; undo = 0; closeConfirm(); $("choices").hidden = true; stopMic(false); render();
    // A browser can't see why a socket was refused: ask whether the key is the reason.
    if (!was) {
      try {
        const r = await fetch("/pair-check", { headers: { Authorization: "Bearer " + key }, cache: "no-store" });
        if (s !== ws) return;
        if (r.status === 401) { askPair("Your PC didn't accept that key. Scan the code again."); return; }
      } catch {}
    }
    if (s !== ws) return;
    timer = setTimeout(connect, Math.min(10000, 500 * 2 ** retry++));
  };
}
setInterval(() => {
  if (!opened || document.hidden) return;
  if (Date.now() - alive > 25000) connect(); // the network changed under us
  else send({ type: "ping" });
}, 10000);
document.addEventListener("visibilitychange", () => {
  if (document.hidden) { stopMic(true); subscribe(); }
  else if (!opened || Date.now() - alive > 15000) { retry = 0; connect(); }
  else subscribe();
});

function closeConfirm() { confirmId = null; clearInterval(confirmTimer); $("confirm").hidden = true; showTarget({}); }
let targetUrl = "";
function showTarget(m) { // the button Echo asks about, cut out of the PC screen
  if (targetUrl) URL.revokeObjectURL(targetUrl);
  targetUrl = ""; $("confirmPic").hidden = true; $("confirmImg").removeAttribute("src");
  if (typeof m.picture !== "string" || !Array.isArray(m.at)) return;
  try { targetUrl = URL.createObjectURL(new Blob([Uint8Array.from(atob(m.picture), (c) => c.charCodeAt(0))], { type: "image/jpeg" })); } catch { return; }
  $("confirmImg").onerror = () => { $("confirmPic").hidden = true; };
  $("confirmImg").src = targetUrl;
  $("confirmAt").style.left = m.at[0] * 100 + "%"; $("confirmAt").style.top = m.at[1] * 100 + "%";
  $("confirmPic").hidden = false;
}
function answered() {
  asks = false; asked = ""; clearTimeout(asksTimer); $("choices").hidden = true;
  document.querySelectorAll("#log .asks").forEach((p) => { p.className = ""; });
}
function openConfirm(m) {
  const again = m.confirm_id === confirmId; // the same one, after the connection came back
  closeConfirm();
  confirmId = m.confirm_id; confirmFor = m.id || ""; $("confirmText").textContent = m.summary;
  showTarget(m);
  if (!$("panel").hidden) closePanel();
  const end = Date.now() + (m.countdown_s || 0) * 1000, left = () => {
    const s = Math.max(0, Math.ceil((end - Date.now()) / 1000));
    $("confirmLeft").textContent = `Without an answer it won't happen. ${s < 60 ? s + " s" : Math.ceil(s / 60) + " min"} left.`;
  };
  $("confirmLeft").hidden = !m.countdown_s;
  if (m.countdown_s) { left(); confirmTimer = setInterval(left, 1000); }
  $("confirm").hidden = false; $("confirm").focus({ preventScroll: true });
  // A tap that was meant for what was here a moment ago is not an answer.
  $("allow").disabled = true; setTimeout(() => { $("allow").disabled = false; }, 700);
  if (!again) alertMe();
}
function onMessage(m) {
  switch (m.type) {
    case "hello": $("pc").textContent = m.name || "Echo"; busy = !!m.busy; break;
    case "status":
      busy = !!m.busy; live = !!m.live; undo = m.undo || 0;
      break;
    case "task.update":
      $("label").textContent = m.label || "";
      if (m.state === "paused") paused = true;
      else if (m.state === "running") { busy = true; paused = false; undo = 0; }
      break;
    case "task.paused": paused = !!m.paused; if (m.detail) $("label").textContent = m.detail; break;
    case "task.done":
      busy = paused = false; $("label").textContent = ""; $("choices").hidden = true;
      if (!/^(job|project)-/.test(String(confirmFor))) closeConfirm(); // a saved job or a project in the background still waits
      say(m.summary || (m.ok ? "Done." : "That didn't work."), m.ok ? "" : "bad");
      break;
    case "say": say(m.text); break;
    case "live.transcript":
      if (m.role === "user") answered();
      say(m.text, m.role === "user" ? "me" : ""); break;
    case "live.state":
      live = !!m.on;
      if (m.error) say(m.error, "bad");
      if (!live && !micWanted) stopMic(false);
      if (!live && m.error) stopMic(false);
      if (live) micWanted = false;
      $("label").textContent = live ? (audio ? "Listening on your phone" : "Listening on the PC") : "";
      break;
    case "live.interrupted": silence(); break;
    case "confirm.request":
      openConfirm(m);
      break;
    case "confirm.resolved":
      if (m.confirm_id === confirmId) closeConfirm();
      say(m.by === "timeout" ? "No answer in time." : m.by === "stop" ? "Stopped before you answered." : `${m.approved ? "Allowed" : "Not allowed"} on the ${m.by === "phone" ? "phone" : "PC"}.`, "note");
      break;
    case "ask":
      $("choices").replaceChildren(...(m.choices || []).map((c) => {
        const b = document.createElement("button");
        b.textContent = c; b.onclick = () => request(c);
        return b;
      }));
      $("choices").hidden = !(m.choices || []).length;
      say(m.text, "asks"); asks = true;
      if (m.text !== asked) alertMe(); // not again when only the connection came back
      asked = m.text; clearTimeout(asksTimer);
      asksTimer = setTimeout(() => { answered(); render(); }, 180000); // Echo stops waiting then too
      if (!$("panel").hidden) closePanel();
      break;
    case "action.point": pulse(m); break;
    case "note": say(m.text, "note"); break;
    case "panel": showPanel(m); break;
    case "panel.changed": if (!$("panel").hidden && m.tab === tab) send({ type: "panel.get", tab }); break;
    case "key.needed": say("Echo needs an API key. Add it from the Echo menu on the PC.", "bad"); break;
    case "error": say(m.message === "busy" ? "Echo is still working on the last request." : m.message, "bad"); break;
  }
  render();
}
function onBinary(buf) {
  const kind = new Uint8Array(buf, 0, 1)[0];
  if (kind === 1) {
    if (!showScreen) return;
    const old = frameUrl;
    frameUrl = URL.createObjectURL(new Blob([new Uint8Array(buf, 1)], { type: "image/jpeg" }));
    $("frame").onload = () => { if (old) URL.revokeObjectURL(old); };
    $("frame").src = frameUrl; $("frame").hidden = false; $("noframe").hidden = true;
  } else if (kind === 3) play(buf.slice(1));
}
let pulseTimer = 0;
function pulse(m) {
  const f = $("frame"), p = $("pulse");
  if (f.hidden) return;
  p.style.left = (m.x / m.screen_w) * f.clientWidth + "px";
  p.style.top = (m.y / m.screen_h) * f.clientHeight + "px";
  p.hidden = false; clearTimeout(pulseTimer); pulseTimer = setTimeout(() => { p.hidden = true; }, 700);
}

// --- voice ---------------------------------------------------------------
async function startMic() {
  if (!navigator.mediaDevices || !window.AudioWorkletNode) { say("The microphone needs the https link from phone.ps1.", "bad"); return; }
  const ctx = new (window.AudioContext || window.webkitAudioContext)();
  const mine = audio = { ctx, stream: null, node: null, playing: new Set(), at: 0 };
  micWanted = true; render();
  try {
    await ctx.resume();
    const stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, channelCount: 1 } });
    if (audio !== mine) { stream.getTracks().forEach((t) => t.stop()); return; }
    mine.stream = stream;
    await ctx.audioWorklet.addModule("/mic.js");
    if (audio !== mine) return;
    mine.node = new AudioWorkletNode(ctx, "mic");
    mine.node.port.onmessage = (e) => {
      if (audio !== mine || !live || !ws || ws.readyState !== 1 || ws.bufferedAmount > 96000) return;
      const out = new Uint8Array(1 + e.data.byteLength);
      out[0] = 2; out.set(new Uint8Array(e.data), 1); ws.send(out);
    };
    const mute = ctx.createGain(); mute.gain.value = 0;
    ctx.createMediaStreamSource(stream).connect(mine.node).connect(mute).connect(ctx.destination);
    if (!send({ type: "live.start", source: "phone", speak: true })) stopMic(false);
  } catch (e) {
    if (audio !== mine) return;
    stopMic(false);
    say(e.name === "NotAllowedError" ? "Allow the microphone for this page in iPhone Settings to talk to Echo." : "The microphone didn't start.", "bad");
  }
}
function stopMic(tell) {
  micWanted = false;
  if (!audio) return;
  const a = audio; audio = null;
  if (a.stream) a.stream.getTracks().forEach((t) => t.stop());
  a.ctx.close().catch(() => {});
  if (tell) send({ type: "live.stop" });
  render();
}
function silence() {
  if (!audio) return;
  audio.playing.forEach((s) => s.stop()); audio.playing.clear(); audio.at = 0;
}
function play(buf) {
  if (!audio || buf.byteLength < 2) return;
  const a = audio, pcm = new Int16Array(buf, 0, buf.byteLength >> 1);
  const b = a.ctx.createBuffer(1, pcm.length, 24000), d = b.getChannelData(0);
  for (let i = 0; i < pcm.length; i++) d[i] = pcm[i] / 32768;
  const s = a.ctx.createBufferSource();
  s.buffer = b; s.connect(a.ctx.destination); s.onended = () => a.playing.delete(s);
  a.at = Math.max(a.at, a.ctx.currentTime + 0.06); s.start(a.at); a.at += b.duration; a.playing.add(s);
}

// --- the panel: bridge/panel.py says what is in it and what each button sends ---
let tab = "activity";
function panelButton(b, cls) {
  const el = document.createElement("button");
  el.textContent = b.label; el.className = b.on ? "primary" : cls || "";
  if ("on" in b) el.setAttribute("aria-pressed", String(!!b.on));
  let asked = !b.sure;
  el.onclick = () => {
    if (asked) { send(b.send); return; }
    asked = true; el.textContent = b.sure; el.classList.add("sure");
    setTimeout(() => { asked = false; el.textContent = b.label; el.classList.remove("sure"); }, 4000);
  };
  return el;
}
function showPanel(m) {
  if ($("panel").hidden) return;
  const top = m.tab === tab ? $("panelBody").scrollTop : 0;
  tab = m.tab;
  $("tabs").replaceChildren(...m.tabs.map((t) => {
    const el = panelButton({ label: t.label, send: { type: "panel.get", tab: t.id } });
    if (t.id === tab) el.setAttribute("aria-current", "page");
    return el;
  }));
  $("panelHead").textContent = m.head || ""; $("panelHead").className = m.alert ? "alert" : "";
  $("panelNote").textContent = m.note || "";
  const chips = m.chips ? m.chips.options : [];
  $("chips").replaceChildren(...chips.map((c) => panelButton(c)));
  if (chips.length) {
    const label = document.createElement("span");
    label.textContent = m.chips.label; $("chips").prepend(label); $("chips").setAttribute("aria-label", m.chips.label);
  }
  $("rows").replaceChildren(...m.rows.map((r) => {
    const li = document.createElement("li"); li.className = r.tone || "";
    const add = (tag, text) => { if (text) { const e = document.createElement(tag); e.textContent = text; li.append(e); } };
    add("strong", r.text); add("p", r.sub); add("small", r.about);
    if ((r.buttons || []).length) {
      const row = document.createElement("div"); row.className = "row";
      row.append(...r.buttons.map((b) => panelButton(b))); li.append(row);
    }
    return li;
  }));
  $("panelEmpty").textContent = m.rows.length ? "" : m.empty || "";
  $("panelButtons").replaceChildren(...(m.buttons || []).map((b) => panelButton(b)));
  $("panelBody").scrollTop = top;
}
function openPanel(which) {
  if (!send({ type: "panel.get", tab: which })) return;
  $("panel").hidden = false; $("panelHead").textContent = "One moment…"; $("panelHead").focus();
}
function closePanel() { $("panel").hidden = true; $("moreBtn").focus(); }

// --- controls ------------------------------------------------------------
$("moreBtn").onclick = () => openPanel(tab);
$("panelClose").onclick = closePanel;
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !$("panel").hidden) closePanel(); });
function request(text) {
  text = text.trim();
  if (!text) return false;
  if (!send({ type: "task.start", id: "ph-" + Date.now().toString(36), text })) return false;
  if (!live) say(text, "me");
  answered(); undo = 0; render();
  return true;
}
function answer(ok) {
  if (confirmId && send({ type: "confirm.reply", confirm_id: confirmId, approved: ok })) closeConfirm();
}
$("ask").onsubmit = (e) => { e.preventDefault(); if (request($("text").value)) $("text").value = ""; };
$("allow").onclick = () => answer(true);
$("deny").onclick = () => answer(false);
$("undo").onclick = () => { if (send({ type: "live.undo" })) { undo = 0; render(); } };
$("resume").onclick = () => send({ type: "task.resume" });
$("stop").onclick = () => {
  if (busy || paused || !live) send({ type: "task.stop" });
  if (live) { stopMic(false); send({ type: "live.stop" }); }
};
$("mic").onclick = () => (audio ? stopMic(true) : startMic());
$("screenBtn").onclick = () => {
  showScreen = !showScreen; $("screen").hidden = !showScreen;
  $("screenBtn").textContent = showScreen ? "Hide screen" : "Show screen";
  $("screenBtn").setAttribute("aria-pressed", String(showScreen)); subscribe();
};
$("frame").onclick = () => { $("screen").classList.toggle("zoom"); subscribe(); };
$("pairForm").onsubmit = (e) => {
  e.preventDefault(); const v = $("key").value.trim();
  key = v.includes("key=") ? v.split("key=").pop() : v;
  if (location.hash) history.replaceState(null, "", "#key=" + key);
  store.set(key); $("key").value = ""; retry = 0; connect();
};
render(); connect();
