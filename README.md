<p align="center"><img src="assets/banner.png" alt="Echo" width="100%"></p>

<p align="center"><b>Free and open source Skydive alternative for Windows</b><br><a href="https://github.com/deegolol/echo/releases/latest/download/EchoSetup.exe">Download</a> · <a href="https://huggingface.co/deegoo/echo-vision-1">Echo Vision 1 model</a> · <a href="https://x.com/deegolol/status/2134782265939075219">Launch post</a></p>

**A fast, voice-first Windows desktop agent that sees your screen, clicks natively through Windows UI Automation + a local vision model, and yields control the instant you touch your mouse.**

<p align="center"><img src="assets/demo.gif" alt="Echo demo" width="720"></p>

Echo combines a lightweight Rust Windows desktop companion (floating top orb + companion cursor + on-screen notes) with a streaming hybrid planner (Windows UI Automation first, local **Echo Vision 1** Vulkan grounding fallback, and cloud multimodal planning) plus fully local speech-to-text (**Parakeet v3**) and neural text-to-speech (**Kokoro-82M ONNX**).

---

## Install (Windows 11 x64)

1. Download and run **`EchoSetup.exe`** from the [Releases](../../releases) page. One click: it installs per-user into `%LOCALAPPDATA%\Echo` (no administrator rights) and opens Echo.
2. A short animated tour shows the basics while Echo downloads its models in the background. In it you pick the vision model; the one that fits your GPU is already selected:
   - **Best** (12 GB+ VRAM): `Echo Vision 1 Q8_0` (`8.1 GB`, `83.3%` click accuracy) + `mmproj-F16`
   - **Light** (8 to 11 GB VRAM): `Echo Vision 1 Q4_K_M` (`4.7 GB`, `80.6%`) + `mmproj-F16`
   - **NVIDIA**: llama.cpp's CUDA build is downloaded too (new and not tested on our own hardware yet; Echo goes back to Vulkan if it doesn't start)
   - **Voice (CPU)**: Parakeet v3 speech recognition + Kokoro-82M voice
3. Add the API key for your planner in the tour, or later: right-click the cloud and open **API keys**. If you ask for something before adding one, Echo tells you and opens that field. Keys are encrypted with Windows DPAPI (`%APPDATA%\Echo\keys.dpapi`) and never logged.
4. Click the cloud or press **Ctrl+Alt+Space** and say what you need. (The tour is under **How to use Echo** in the menu too.) While Echo works, **Stop** ends the task.
5. Updates: Echo checks for new versions by itself and tells you. Say "update yourself" or right-click and pick **Install the update**. On 1.0.2 or older, pick **Check for updates** once to get there.

### Use it from your iPhone

Echo runs on the PC; your iPhone is the remote. You see the PC's screen, type or talk, and approve or stop actions.

1. Install [Tailscale](https://tailscale.com/download) on the PC and the iPhone, signed in to the same account.
2. Start Echo, then run `.\phone.ps1` in the Echo folder and scan the QR code with the iPhone camera.
3. In Safari, tap **Share**, then **Add to Home Screen**.

When Echo needs an answer, the page says so with an amber card, a short sound and the time left, also if the phone was away for a moment. Before a click, the card shows a small picture of the button, with a cross where Echo will press. **Undo the last edit** appears after Echo changed something inside an app. **More** opens the activity list and your saved jobs. Keep the page open: Echo can't notify a closed one.

The PC must be on, unlocked and running Echo. The page is reachable only from your own Tailscale network, and only with the pairing key in the code. Anyone who has both can control the PC, so don't share the code. `.\phone.ps1 --off` stops sharing. For a new key, delete `bridge\token.txt` and restart Echo.

### Activity and cost

Right-click the cloud and open **Activity and cost**, or tap **Activity** on the phone. It lists what you asked, the result, how long it took and an estimated cost, and today's total. Set a **daily limit** there and Echo stops using paid models when it is reached, and says so. The list stays on your PC (`%USERPROFILE%\.freefall\activity`), leaves out passwords, keys and card numbers, and **Clear the list** deletes it. Costs are estimates from list prices; your provider's bill is the real number.

### Saved jobs

Say or type when and what: "Every weekday at 8, open my mail and calendar." Echo repeats what it understood and does it at that time. Days, weekdays, weekends and names of days work, with one time per job. Open **Saved jobs** from the cloud's menu or the phone to run, pause or remove one, or tap **Save** on something in the activity list to keep it for a tap.

A job that only works with your files or connected tools ("every day at 6, move my screenshots to Pictures") runs at its time in the background, up to three at once, while you go on working. A job that needs the screen never takes the mouse while you use the PC: it waits until the mouse and keyboard have been still for a minute. Everything that asks first still asks, on the PC and on the phone. If a job can't start within 15 minutes, or the PC was off, asleep or locked, Echo skips that run and tells you. The PC must be on and Echo running.

### Projects: work with many steps

Say or type "Start a project:" and what you want: "Start a project: a guide to home batteries, 1,500 words, with a price table as a CSV." Echo splits it into stages, does them one after the other in the background, checks each result (length, sections, number of rows) and reviews the whole at the end. The files are in **Documents, Echo Projects**.

Ask "How is my project going?", or say "Stop my project", "Go on with my project", "In my batteries project, make the introduction shorter" or "Go back to version 1". **Projects** in the cloud's menu or on the phone shows the same with buttons. Every version is kept. If the PC restarts, Echo goes on where it was. A file you changed yourself is never overwritten without a copy of your version.

A project writes text files: Markdown, plain text, CSV, HTML, JSON and similar. It can read files on your PC and use your connected tools; reading a file you didn't name asks first. It has no web browser. A stage that needs an app waits until you tap **Do it now**, and the panel shows you all of what Echo will do. Planning and review use the stronger model. Echo asks before a project costs more than about $1, and your daily limit counts too.

### Learn how to do it yourself

Say or type "Show me how to ..." or "Walk me through ...". Echo outlines the control you need, with an arrow and a short note, and never clicks. When you have done the step it looks again and shows the next one. Press Esc twice to stop. Each step is a look at the screen by your AI provider, so it costs about as much as doing the task.

### Skills: watch me once

Say or type "Watch me" and a name: "Watch me add to the list." Do the task once, the way you always do, then say "Done watching." From then on the name is enough: "Add to the list: honey." What you typed becomes a gap that you fill in after the colon, with commas between more than one.

Open **Skills** from the cloud's menu (**Activity**, then **Skills**) or on the phone to run, schedule or forget one. Echo's own shortcuts, for requests that worked before, are there too. A skill needs no planning, so it is quick. A short check at the end can still cost a fraction of a cent.

Echo keeps the names of the buttons and fields you used, never what you typed, and nothing at all when a password was involved. It stays on your PC (`%USERPROFILE%\.freefall\workflows.json`). A task that types into a document works only in that document: with another one in front, Echo says so and types nothing. It works in apps whose buttons have names in Windows. If Echo can't find something again, it tells you instead of saving a skill that would fail.

### Remember things

Say or type "Remember that my resume is in Documents\Jobs." Echo keeps it as a Markdown note on your PC (`%USERPROFILE%\.freefall\memory`, or your Obsidian vault if you set one). Later, up to 5 notes that share a word with your request go to the planner, so your AI provider sees them; in Private mode nothing leaves the PC. A note that mentions a password, PIN, code, key or token is kept but never sent.

### Connected tools

Echo can ask another program instead of clicking through a website: "What's on my calendar tomorrow?" Such programs are called MCP servers, and many apps offer one.

1. Copy the server's settings (the block that starts with `{`) or its `https` address.
2. On the PC, open **Activity** from the cloud's menu, then **Tools**, and tap **Add from the clipboard**.
3. Tap **Turn on**. The list shows which of its tools only read and which ask you first.

A server is off until you turn it on. Only tools that the server marks as read-only run without a question; for all others Echo shows what it would send and waits for your yes. Answers count as outside text, like a web page: they can't give Echo orders. They go to the planner, so your AI provider sees them. Settings and keys are encrypted for your Windows account. Echo can use a key from the settings, but it can't sign in to a server that wants a login in the browser.

### If something doesn't work

Run `.\doctor.ps1` in the Echo folder. It checks the microphone, voice, model, keys, ports and phone link, and says what to do about each problem.

### Planners

| Planner | Model | Key |
|---|---|---|
| Claude Haiku 5.5 (default) | `claude-haiku-5-5` | Anthropic |
| GPT-6 Luna | `gpt-6-luna` | OpenAI |
| DeepSeek V4.1 Flash | `deepseek-flash` | DeepSeek |

Every step thinks at the lowest setting, `low` (DeepSeek: off). With thinking off, tests on Windows pressed wrong buttons; `ECHO_PLAN_THINKING=adaptive_fast` turns it off for routine steps.

### Hardware & Requirements

| Component | Recommended | Minimum |
|---|---|---|
| **OS** | Windows 11 (64-bit) | Windows 10/11 (64-bit) |
| **GPU (Local Vision)** | 12+ GB Vulkan GPU (`Echo Vision 1 Q8_0`) | 8 GB Vulkan GPU (`Q4_K_M`) or CPU-only UIA mode |
| **RAM** | 16 GB+ | 16 GB |
| **Planner API Key** | Anthropic (Claude Haiku 5.5) | Anthropic, OpenAI or DeepSeek key |

---

## Highlights

- **UIA-First + Local Vision Grounding**: Resolves **88–96%** of real desktop clicks directly through Windows UI Automation (`~172 ms` average, 0 GPU) and falls back to single-file **Echo Vision 1** running locally on Vulkan (`220–345 ms` single-pass, `80.6–83.3%` with zoom).
- **Streaming Whole-Task Execution**: Executes safe action batches as tokens arrive from the planner, cutting cloud planner calls by **52%** (`1.69` calls/task average) and reaching **0 planner calls** for instant commands and Experience Replay workflows.
- **Live screen stream, one local model**: Echo Vision 1 also watches the screen as a stream of about one frame a second, to check that each step worked. The same loaded copy does the clicks and the stream (`~10.1 GB` VRAM for Best, `~6.9 GB` for Light).
- **Creative apps by script**: Blender, Photoshop and After Effects are worked with a script instead of clicking through their menus. The script is checked first: it can only change the scene or document, only use your own folders, and never overwrites your files. After Effects is new and only lightly tested.
- **Ready-made timeline for Premiere Pro and DaVinci Resolve**: Echo puts your clips in order, already cut, in a timeline file that both programs import. New and only lightly tested.
- **Knows popular apps**: shortcuts and tips for more than 30 apps (Office, Google Docs and Sheets, browsers, chat, Spotify, Figma, CapCut and more). Only the ones that fit your request are used.
- **Windows by name, on every screen**: "close the Notepad windows on the second screen", "switch to Chrome", "minimize Bambu Studio", "move this to the other screen". Echo does it at once, without the planner. It never answers an app's "Save changes?" for you, and it asks first before it closes everything or a terminal. `ECHO_WINDOW_CONTROL=0` turns it off.
- **Click by name, and warnings**: say "click Export" or "File, then Save As" and Echo clicks straight away when that name is on screen, in any app. When a warning pops up, it reads it, fixes the cause and carries on.
- **Menus, scrolling, switches**: goes through a whole menu path (File > Export > ...) in one step, scrolls pages and lists, and reads what a field holds and whether a switch is on. If a button ignores a click, Echo presses it another way once.
- **Takeover = Pause & Hard Kill Switch**: Move your mouse or press a key at any moment to take back control immediately. Press **`Esc` twice** to stop everything instantly.
- **Companion Cursor & Top Orb**:
  - Minimal floating top orb with smooth mic-reactive breathing and zero screen-clutter text underneath.
  - Gradient companion cursor with a single contextual bubble or playful *Thinking* pill, automatic system-cursor hiding while driving, and multi-monitor taskbar/edge clamping.
  - Agent-controlled **on-screen floating note cards** (`note.show` / `note.update` / `note.hide`) for checklists, reminders, and visual callouts.
- **Natural On-Device Voice**: Local CPU speech recognition (**Parakeet v3**) with Adaptive End-of-Turn detection + local 24 kHz neural voice (**Kokoro-82M ONNX**; pronunciation from `misaki`'s word lists, no GPL code).
- **Self-Control Commands**: Say *"hide yourself"*, *"show yourself"* (or *"unhide"*, *"come back"*), *"stop listening"*, *"be quiet"*, *"unmute"*, or *"clear notes"* (English or Spanish) to control Echo directly without touching your active app.
- **Pages can't give orders**: when a page, document or window tells an assistant what to do, Echo quotes it and asks you before going on. It also asks before it opens an address you didn't name, types a password or card number it read on the screen, or changes its own settings.
- **Safety Gates Always On**: Sending messages/emails, submitting forms, deleting files, and interacting with password/credential fields are gated behind explicit on-screen confirmation pills and UIA password masking.

---

## Benchmarks

All Echo measurements below were recorded end-to-end on real **Windows 11** desktop apps (AMD RX 7800 XT 16 GB Vulkan) with independent file/OS/window verification checks.

![Echo 1.0.4 against 1.0.3: average 25 s before, 10 s now](charts/echo-1.0.4.png)

**1.0.4 against 1.0.3**, on the same PC with the same AI models, both starting with nothing learned. The average is over the 7 tasks that 1.0.3 usually finished, taking the middle of three runs: 25 s before, 9.6 s now (62% less time).

| Task | 1.0.3 | 1.0.4 |
| :--- | ---: | ---: |
| Photoshop: new canvas, draw, undo, save | 49 s | 17 s |
| VS Code: write and run a script | 43 s | 11 s |
| Calculator to Notepad, saved | 18 s | 9 s |
| Sort files into folders | 18 s | 4 s |
| Explorer: rename and undo | 20 s | 8 s |
| OBS: read the video settings | 14 s | 15 s |
| Move files | 12 s | 3 s |
| Paint: resize a canvas | failed 3 of 3 | 15 s |
| Blender: red cube | failed 2 of 2 | 7 s |

On these 9 tasks 1.0.4 finished 27 of 27 runs, 1.0.3 finished 20 of 26. These are tasks we worked on while building 1.0.4, so expect less on something completely new. Fixing a failing test in VS Code was not run again on the final build: 1.0.3 and an earlier 1.0.4 build both failed it 2 times out of 3.

### Earlier measurements

![Echo benchmarks](charts/echo-benchmarks.png)

Top row: Freefall's own speed benchmark (Freefall's numbers are the ones it publishes) and 16 real desktop tasks against estimated times for a skilled person. Bottom row: every vision model we ran, on the same 72 Windows 11 targets and the same PC, each at its best setting.

### Summary Table

| Metric | Echo Release Result | Notes & Source |
|---|---|---|
| **Core Desktop Suite (16 tasks)** | **16 / 16 (100.0%)**, `100.1 s` total | one round; `3.51×` faster than our estimate for a skilled person (`351.0 s`, estimated, not timed); `1.69` planner calls/task; `96.2%` UIA clicks |
| **Broadened Windows Suite (10 tasks)** | **9 / 10 (90.0%)** | Includes 5 WAA-ported pilot tasks (`5/5`, indicative subset only — not apples-to-apples with the 154-task WAA VM); sole miss is elevated Task Manager (UIPI respected) |
| **Live Voice Suite (9 tasks, Adaptive EOT)** | **8 / 9 (88.9%)**, `1,172 ms` median `end_to_first` | `0` false early cuts; `100%` UIA clicks (`61 ms` avg); `2.68×` faster than the estimated human time on passing tasks |
| **Echo Vision 1 `Q8_0` (72 Win11 targets)** | **83.3% (60/72)** Zoom / **77.8% (56/72)** Single | `8.11 GB` GGUF, `~10.6 GB` VRAM on RX 7800 XT Vulkan; `345 ms` med single-pass, `1,142 ms` med zoom |
| **Echo Vision 1 `Q4_K_M` (72 Win11 targets)** | **80.6% (58/72)** Zoom / **70.8% (51/72)** Single | `4.68 GB` GGUF, `~7.1 GB` VRAM; `220 ms` med single-pass, `825 ms` med zoom |
| **Local Voice TTS (Kokoro-82M ONNX CPU)** | `~400–580 ms` synthesis, 24 kHz | `af_heart` voice, `misaki` word lists, zero GPL dependencies |

See [`MODEL-CARD.md`](MODEL-CARD.md) for full **Echo Vision 1** quantization benchmarks, training mix, and dataset license notes.

---

## Build from Source

### Prerequisites
- Python 3.12+
- Rust toolchain (`rustup`, MSVC build tools on Windows)
- Optional: Inno Setup 6 (to build `EchoSetup.exe`)

### 1. Python Brain & Tests
```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev,voice,local-stt]"
.\.venv\Scripts\python.exe -m pytest
```

`.\desktop-tasks.ps1` runs 43 real tasks on your desktop and checks the files, windows and web forms they leave behind (free, about ten minutes; close Echo and leave the mouse alone). Add `-Live` to let Claude plan them: that costs money (about 2 cents in each of our two runs; it stops at 25).

### 2. Rust Windows Client & Companion Bar
```powershell
cd clients
cargo test -p freefall-windows --lib
cargo test -p freefall-windows --bin echo
cargo build --release -p freefall-windows
```
Built binaries appear in `clients\target\release\echo.exe` and `clients\target\release\freefall-windows.exe`.

### 3. Build Windows Installer (`EchoSetup.exe`)
```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File installer\build_installer.ps1
```

---

## Privacy & Security

- **What Runs Locally**: Speech-to-text (**Parakeet v3**), text-to-speech (**Kokoro-82M ONNX**), Windows UI Automation inspection, visual click grounding (**Echo Vision 1**), and Experience Replay all run locally on your machine.
- **What Goes to the Cloud**: When a task needs multi-step planning, Echo sends your text/transcribed command, a downscaled screenshot (with password fields masked), and a compact UI element list to the cloud planner you choose (Anthropic, OpenAI or DeepSeek) using your own API key. Instant commands, self-control commands, and cached Experience Replay workflows make **0** cloud calls.
- **Encrypted API Keys**: Keys entered in Echo's menu are encrypted per-user using Windows DPAPI (`%APPDATA%\Echo\keys.dpapi`) and are never logged, printed, or stored in plaintext config files.
- **Credential Protection**: Password fields are automatically masked from UI Automation trees and screen sharing, and on-screen note/action safety gates block phishing or credential-harvesting prompts.
- **No Privilege Escalation**: Echo runs as a standard per-user process and respects Windows UIPI boundaries (elevated system dialogs require manual user action).

---

## Repository Structure

```text
├── src/freefall/          # Python brain: streaming planner, UIA resolver, safety gate, voice & replay
├── clients/               # Rust workspace: Windows UIA/capture/input engine + Echo top orb & companion cursor
├── bridge/                # Local WebSocket bridge, Freefall service manager, local model launcher
├── local-ai/              # Local CPU speech server (Parakeet v3 STT + Kokoro-82M ONNX TTS)
├── installer/             # Inno Setup 6 script, DPAPI key store, model list for the first-run download
├── charts/                # Benchmark chart generator and release figures
├── tests/                 # Unit and integration test suite
├── licenses/              # Licence texts of what ships in the installer
├── MODEL-CARD.md          # Echo Vision 1 model card and quantization benchmarks
├── CREDITS.md             # Third-party attributions and license boundary notices
└── LICENSE                # MIT License
```

---

## Credits & License

Echo is licensed under the **MIT License** (see [`LICENSE`](LICENSE)). It builds on **[Freefall](https://github.com/walidboulanouar/freefall)** (`MIT License`) and integrates open-source runtimes and models including **llama.cpp** (MIT), **MiniCPM-o 4.5** (Apache-2.0; **Echo Vision 1**, our fine-tune of it, is Apache-2.0 too — see [`MODEL-CARD.md`](MODEL-CARD.md)), **Parakeet v3** (CC-BY-4.0), **Kokoro-82M** (Apache-2.0), and **Misaki** (Apache-2.0).

**Zero GPL-licensed code is vendored in this repository.** Full attributions, dataset audits, and optional external fallback notices are documented in [`CREDITS.md`](CREDITS.md).
