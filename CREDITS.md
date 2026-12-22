# Credits, Licenses, and Third-Party Notices

Echo is released under the **MIT License** (see [`LICENSE`](LICENSE)). Licence texts of what ships with it are in [`licenses/`](licenses).

**Built on [Freefall](https://github.com/walidboulanouar/freefall)** (`MIT License`, Copyright (c) 2026 Freefall contributors).

---

## Core Codebase & Runtimes

| Component | Upstream Project / Author | License | Notes |
|---|---|---|---|
| **Freefall** | [`walidboulanouar/freefall`](https://github.com/walidboulanouar/freefall) | **MIT** | Core session protocol, brain architecture, safety gate, and client foundation (`LICENSE` preserved verbatim). |
| **Windows SendInput & Key Map** | [`aievolutionpl/Voice-control-agent`](https://github.com/aievolutionpl/Voice-control-agent) | **MIT** | Virtual-key table, extended keys, 65536-unit absolute pointer mapping, UTF-16 Unicode typing, and wheel range checks ported into `clients/windows/src/keys.rs`. |
| **llama.cpp** | [`ggml-org/llama.cpp`](https://github.com/ggml-org/llama.cpp) | **MIT** | Local GGUF multimodal inference runtime (`llama-server`, Vulkan & CPU backends). Ships LLVM OpenMP runtime (`Apache-2.0 with LLVM Exception`). |
| **sonora** | [`dignifiedquire/sonora`](https://github.com/dignifiedquire/sonora) (a Rust port of WebRTC audio processing) | **BSD-3-Clause** | Echo cancellation: takes the sound the PC plays out of the microphone. |
| **onnx-asr / Parakeet v3** | NVIDIA (`nvidia/parakeet-tdt-0.6b-v3`) & [`istupakov/onnx-asr`](https://github.com/istupakov/onnx-asr) | **CC-BY-4.0** (model) / **MIT** (wrapper) | On-device CPU speech-to-text. |
| **Kokoro-82M & kokoro-onnx** | Hexgrad (`hexgrad/Kokoro-82M`) & [`thewh1teagle/kokoro-onnx`](https://github.com/thewh1teagle/kokoro-onnx) | **Apache-2.0** (weights) / **MIT** (ONNX export) | Natural local English neural TTS on CPU (`onnxruntime`). Echo runs the exported model itself (`src/freefall/audio/kokoro.py`); the `kokoro-onnx` Python package is not used, because it needs GPL `phonemizer`/`espeak-ng`. |
| **Misaki** | Hexgrad (`hexgrad/misaki`) | **Apache-2.0** | English pronunciation word lists. Installed without its `[en]` extra, which pulls in GPL `espeak-ng` packages. |
| **ONNX Runtime** | Microsoft (`microsoft/onnxruntime`) | **MIT** | Local CPU inference engine for STT & TTS. |
| **Inno Setup** | Jordan Russell / Martijn Laan | **Inno Setup License** | Windows per-user installer builder (`EchoSetup.exe`). |

### Optional External Fallback Notice (GPL-3.0 Boundary)

- **Zero GPL-licensed code is vendored in this repository or in `EchoSetup.exe`.**
- English speech synthesis uses **Kokoro-82M (`Apache-2.0`) + the word lists of `misaki` (`Apache-2.0`)**, which requires **no** `espeak-ng` dependency.
- If a user optionally installs **Piper** (`piper-tts` / `piper-phonemize`, which uses `espeak-ng` under **GPL-3.0**) or enables an `espeak-ng` G2P fallback for additional languages (such as Spanish), those components are installed and run strictly as separate, unmodified external packages under their own licenses (GPL-3.0 for `espeak-ng`, MIT for Piper).

---

## Adapted Patterns & Architectural References

Specific real-time desktop-agent design patterns in `src/freefall/` were adapted from or inspired by the following open-source projects (written for Python/Rust; no non-redistributable code copied):

- **`MiG-NJU/MiniSkydive`** (MIT) — partial-ASR instant prep, early-safe verbs, duplicate suppression, deferred irreversible execution (`early_start.py`, `instant.py`).
- **`Steelman-Labs/open-skydive`** — sentence/clause boundary early dispatch and lookahead frame preparation (`early_start.py`, `lookahead.py`).
- **`saadkamal/opensky`** (MIT, notice in `licenses/opensky-MIT.txt`) — generation-gated speculative execution, focus/frame-fence sync, and preview prewarming (`early_start.py`, `lookahead.py`, `agent.py`).
- **`sgl-project/sglang-omni`** (Apache-2.0) — fast-path routing and cancel-on-revision (`early_start.py`).
- **`lymvista/DeskDive`** (MIT) — content-hashed visual grounding LRU cache and privacy/secret scrubbing for replay memory (`resolve.py`, `workflows.py`).
- **`browser-use/workflow-use`** (MIT) — deterministic zero-LLM replay workflow conversion (`workflows.py`).
- **`KoljaB/RealtimeSTT`** (MIT) — early silence preview before full end-of-turn (`local.py`).
- **Benson** (MIT) — never type after a click that changed nothing (`agent.py`).
- **localdive** (Apache-2.0) — counting "done" claims that are not true in benchmarks.
- **`web-casa/divemakeup`** — `same_patch` pixel-drift tolerance check (`resolve.py`).
- **Microsoft Windows Agent Arena** (MIT), **Microsoft UFO / UFO 2** (MIT), **Simular Agent S** (Apache-2.0), and **Mediar Terminator** (MIT) — benchmark references and hybrid UIA-first architectural inspiration.

---

## Echo Vision 1 Model & Training Datasets

- **Echo Vision 1 Checkpoint License**: **Apache-2.0**, the same as its base model.
- **Base Model**: [`openbmb/MiniCPM-o-4_5`](https://huggingface.co/openbmb/MiniCPM-o-4_5) (HF rev `fb09628e`) — official repo `README.md` states both weights and code are open-sourced under **Apache-2.0** (`OpenBMB/MiniCPM-V/blob/main/LICENSE`).
- **Training Datasets**:
  - `GroundCUA`, `VideoCUA`, `GroundGUI_RL`, `GUI-360`, `OmniAct`, `Roboflow UI` — **MIT**
  - `Aria-UI`, `OS-Atlas` — **Apache-2.0**
  - `Multimodal-Mind2Web` — **CC-BY-4.0**
  - Own Windows UI Automation (`win` / `pc_*`) synthetic grounding pairs — **MIT**
  - `agentsea/wave-ui` (including `js0nwu/webui` samples)
