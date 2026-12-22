# Echo phone â†” PC bridge: protocol notes

The base protocol (WS :8791 `/v1`, Bearer token, hello / task.start / task.stop /
confirm.reply / screen.subscribe / ping; task.update / say / confirm.request /
task.done / error / pong; binary frames byte0=1 + JPEG) is fixed.

## Live controls (2026-12-17)

Check `hello.features` for `live.cancel_turn` and `live.undo`. Both require
`status.live` even when `busy` is false. Neither disconnects audio or ends Live.

- Send `{"type":"live.cancel_turn"}` to stop work and wait for a new instruction.
- Send `{"type":"live.undo","steps":2}` to stop work and request up to two
  Ctrl+Z presses in the edited app. The optional integer defaults to 1 and
  ranges from 1 to 5. Only recorded edits in the latest edit batch count.
  Focus checks, confirmations and the normal safety gate still apply.
  The app determines its undo units. Sending the request cannot guarantee reversal.
- Off, malformed count and unavailable service errors use `type: "error"`.
  There is no separate success acknowledgement. Do not retry automatically.
  `live.stop` still disconnects and `task.stop` still targets planner tasks.

## Additions agreed with the iPhone side

### confirm.resolved (2026-12-16) â€” "first answer wins"

A risky action asks on both the PC (native Allow/Deny dialog) and the phone.

- PC â†’ phone: `{type: "confirm.resolved", id, confirm_id, approved: bool, by: "pc" | "phone" | "timeout"}`.
  The bridge sends it whenever a confirm.request is settled, whichever side answered first.
  The phone removes its buttons and logs "Approved/Declined on the PC" or "No answer in time".
- A phone `confirm.reply` that arrives after the request is already settled is ignored, and
  `confirm.resolved` is sent again.
- When the phone answers first, the PC closes its native dialog.
- The iPhone side already implements this.

### Freefall engine, Live mode, status (2026-12-16, PC side built)

Tasks now run through Freefall on the PC (brain + Windows client in a long
`--serve` session). The base messages are unchanged; additions:

- `hello` reply gains `engine: "freefall"` and `features: ["confirm.resolved", "live", "status", "voice"]`.
- `status` (PC â†’ phone, after hello and on every change; the phone may send `{type: "status"}` to ask):
  `{type: "status", engine, busy: bool, live: bool, voice: bool, task_id: string|null}`.
- Tasks typed on the PC (tray icon) also reach the phone: `task.update` / `task.done` with ids `pc-xxxxxxxx`.
- `task.done.summary` carries the task's result (e.g. "12 Ã— 34 = 408"), not just "Done".
- `confirm.request` / `confirm.resolved` now come from Freefall: the PC shows its Allow / Deny pill and the
  phone gets the request; first answer wins; `by` is `pc`, `phone`, `timeout` or `stop` (Esc twice).
- Live mode (the PC's microphone and screen stream to Gemini Live, which acts as you talk):
  phone â†’ PC `{type: "live.start", speak?: bool}` / `{type: "live.stop"}`;
  PC â†’ phone `{type: "live.state", on: bool, error: string|null}`,
  `{type: "live.transcript", role: "user"|"agent", text}` (final lines only).
- Voice commands on the PC mic (local Parakeet speech-to-text, off by default):
  phone â†’ PC `{type: "voice.set", on: bool}`; state in `status.voice`.
- Live through the glasses (built 2026-12-16; `features` includes `live.phone`):
  phone â†’ PC `{type: "live.start", source: "phone", speak: true}`, then binary frames
  byte0=2 + PCM16 LE mono 24 kHz (40 ms = 1920 bytes each) until `live.stop`;
  PC â†’ that phone only: binary byte0=3 + PCM16 LE mono 24 kHz (the agent's voice) and
  `{type: "live.interrupted"}` (drop unplayed agent audio). The PC mic stays closed and
  nothing plays on the PC. If the phone disconnects, Live ends. A `live.start` with the
  other source while Live is on switches the microphone (Live restarts).

### Screen quality and pointer pulses

Send {"type":"screen.subscribe","fps":2,"quality":"high","max_width":2048}
for landscape or zoom. Repeat to change options. The next frame is forced even
on a static screen. FPS stays at 1-8 (default 2). Optional quality defaults to
"normal" (JPEG 60, width 800, cap 1600). "high" uses JPEG 88, width 1920,
cap 3840. Optional integer max_width overrides the default within those limits
(minimum 320, never upscale). Binary frames still start with byte 1 then JPEG.

With the updated Freefall Windows --serve client, authenticated phones receive
{"type":"action.point","x":430,"y":250,"w":1,"h":1,"screen_w":1920,"screen_h":1080}
after successful drive pointer commands (move, click, double, scroll, drag end).
Coordinates are primary-screen pixels from the top left. The point covers one
pixel. Scale x and y by displayed image width/screen_w and height/screen_h
and add the displayed image origin including any letterboxing. Ignore unknown
events. Older clients do not emit points. No subscription is needed for pulses.


### Release Additions (2026-12-20): `screen.quality`, `ask`, and `task.pause`

- `hello.features` advertises `"screen.quality"`, `"ask"`, and `"task.pause"` alongside the existing features.
- `screen.subscribe` honors `quality: "high" | "normal"` (already documented above).
- When the planner or agent asks the user a question (or presents choices), the bridge broadcasts `{type: "ask", id, text, choices?: [...]}` in addition to the existing `live.transcript` line.
- User takeover pauses instead of exiting:
  - PC -> phone/bar: `{type: "task.update", id, state: "paused", label: "Paused · say continue"}` (plus `{type: "task.paused", paused: true, detail}` for the desktop bar).
  - Phone/bar -> PC: `{type: "task.resume"}` (or spoken/typed `"continue"` / `"resume"` / `"keep going"`) resumes the task with a normal `{type: "task.update", id, state: "running", label: "Resuming…"}`.
  - If a paused task is not resumed within 10 minutes (600 s), it expires and broadcasts `{type: "task.done", id, ok: false, summary: "Paused task expired"}`.

## Phone page (2026-12-21)

The bridge serves `phone/` at `/` on :8791 (no key needed for the files). Browsers
can't set an Authorization header on a WebSocket, so the page offers the subprotocols
`echo.v1` and `bearer.<token>`; the bridge selects `echo.v1` and never echoes the token.
Header clients are unchanged. `GET /pair-check` with the Bearer header answers 200 or 401.
`phone_link.py` puts `tailscale serve` (HTTPS, tailnet only) in front of :8791, never :8792.

## Panel: activity and saved jobs (2026-12-22)

`hello.features` has `panel`. The bridge describes a tab once and both the bar and the phone page draw it.

- Send `{"type":"panel.get","tab":"activity"}` (or `"jobs"`, `"tools"`). Answer: `{"type":"panel","tab","tabs":[{id,label}],"head","note","alert","chips","rows":[{text,sub,about,tone,buttons}],"empty","buttons"}`.
- A button is `{label, send, sure?, on?}`: send its `send` object as it is. With `sure`, show that text and wait for a second tap.
- `{"type":"panel.changed","tab"}` goes to everybody when a tab changed; ask again if it is open.
- Messages the buttons send: `limit.set {usd}`, `activity.clear`, `job.run`, `job.skip`, `job.on {on}`, `job.remove` (each with `id`), `job.save {t}`.
  Tools: `tool.add` (PC only, no fields: the bridge reads the clipboard itself), `tool.on {id, on}`, `tool.remove {id}`. A phone gets no Add button.
- A typed or spoken schedule ("every weekday at 8, ...") is answered with `task.done` and a text that starts with "Saved."; nothing runs then.

## Questions and undo for a phone that comes and goes (2026-12-22)

- `confirm.request` has `countdown_s` (seconds left) when the PC's dialog has a limit. After `hello`, a client gets the question that is still
  open (`confirm.request` with the time left, or `ask`) once more. Same `confirm_id`: the same question.
- `status.undo` is how many edits of the last request can still be taken back (0 for none, or after 10 minutes).
- `live.undo` works with Live off too: Echo opens a short session for it. The answer comes as `live.transcript` / `task.done`
  ("I pressed undo in Notepad."), or as a `note` that says why not, for example because somebody used the PC since then.
  This replaces "requires `status.live`" and "no acknowledgement" above.

## Pictures, background jobs, skills (2026-12-22)

- `confirm.request` can have `picture` (a JPEG in base64 of 320 x 180 screen points around the place Echo will press, so twice as many pixels on a 4K screen) and `at` (`[x, y]`, where that place is
  in the picture, 0 to 1). Only for clicks, only when the driver has a picture, never written to a log or to the history.
- The question of a job that runs in the background is an ordinary `confirm.request`; the Saved jobs tab has its buttons too.
- Panel tab `"skills"`. Its buttons send `task.start` (Run, Done, Cancel), `skill.when {id}`, `skill.schedule {id, at}` (`at`: the number of the choice, -1 for no time) and `skill.forget {id}`.

Between the brain and the driver:

- `user.watch {on, task?}` (capability `user.watch`): from now on the driver tells what the user does. It ends with Live, with Esc twice and with `on: false`.
- `user.did {did: "click" | "keys" | "typed", role?, title?, keys?, right?, double?, secure?, program?}`: names of controls and shortcuts. There is no field for typed
  text, and a password field has no title. The brain drops every other field.
- `window.front {app}` (capability `window.front`, Drive with the whole screen shared): a window of an app that is running comes forward. It starts nothing.
- `ink.draw` shape `note` takes `box: [x, y, w, h]`: an outline around the control, with the arrow going to its edge.
