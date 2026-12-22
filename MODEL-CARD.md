---
license: apache-2.0
base_model: openbmb/MiniCPM-o-4_5
tags:
  - vision
  - gui-grounding
  - computer-use
  - gguf
  - llama.cpp
  - multimodal
  - windows
language:
  - en
  - es
pipeline_tag: image-text-to-text
---

# Echo Vision 1

**Echo Vision 1** is a single-file merged GGUF vision-language model built for **fast, local desktop UI grounding and general screen understanding** in Echo on Windows. It merges Echo's desktop-grounding LoRA adapter (rank 32, 252 merged attention & FFN tensors) directly into [`openbmb/MiniCPM-o-4_5`](https://huggingface.co/openbmb/MiniCPM-o-4_5), so users load **one GGUF + one vision projector (`mmproj`)** in `llama.cpp` with no separate LoRA adapter configuration required.

## Available Files

| File | Size | Estimated VRAM (`-c 8192 -np 2 -ctk q8_0 -ctv q8_0`) | Recommended Hardware |
|---|---:|---:|---|
| `echo-vision-1-Q8_0.gguf` | 8.11 GB | ~10.6 GB (with `mmproj-F16`) | GPUs with **>= 12 GB VRAM** (default on 16 GB RX 7800 XT / RTX 4070 Ti+ / 4080 / 4090) |
| `echo-vision-1-Q4_K_M.gguf` | 4.68 GB | ~7.1 GB (with `mmproj-F16`) | GPUs with **8–10 GB VRAM** (fast, compact) |
| `echo-vision-1-mmproj-F16.gguf` | 1.02 GB | Included above | Required multimodal vision projector for both quantizations |

## Benchmark Results (72 Real Windows 11 Desktop Targets)

Evaluated locally on an **AMD Radeon RX 7800 XT (16 GB VRAM)** using `llama.cpp` Vulkan (`-dev Vulkan0 -ngl 99 -fa on -ctk q8_0 -ctv q8_0 -c 8192 -np 2`), zero-temperature deterministic decoding, hitting inside the element's ground-truth bounding box (±4 px tolerance):

| Model Variant | File Size | Load Time | Single-Pass Accuracy (72 targets) | Single-Pass Median Latency | Echo Zoom-Pass Accuracy (72 targets) | Zoom-Pass Median Latency | General Vision / Caption Integrity |
|---|---:|---:|---:|---:|---:|---:|---|
| **Echo Vision 1 (`Q8_0`)** | 8.11 GB | 5.16 s | **56 / 72 (77.8%)** | 345 ms (p90 365 ms) | **60 / 72 (83.3%)** | 1,142 ms (p90 1,286 ms) | Preserved (coherent desktop VQA) |
| **Echo Vision 1 (`Q4_K_M`)** | 4.68 GB | 5.23 s | 51 / 72 (70.8%) | **220 ms** (p90 236 ms) | 58 / 72 (80.6%) | **825 ms** (p90 965 ms) | Preserved (coherent desktop VQA) |
| Reference: GUI-Owl-1.5-8B (`Q6_K`, zoom) | 7.34 GB | — | — | — | 57 / 72 (79.2%) | ~1,500 ms | — |

**Key takeaway**: Merging into **`Q8_0`** preserves virtually 100% of the F16 LoRA precision (**+7.0 pp** single-pass over `Q4_K_M`, **+2.7 pp** with Echo's confidence-gated native crop zoom), matching the unmerged F16 LoRA (`83.3%`) while running locally in ~10.6 GB VRAM on consumer 12–16 GB GPUs. `Q4_K_M` remains an excellent compact option for 8 GB GPUs (`80.6%` zoom accuracy at `825 ms` median).

### Watching the screen as a live stream

The same file also answers questions about a live screen stream (one 1024 px frame a second, kept in its own server slot), so Echo runs one copy of the model for clicks and stream. 32 yes/no questions about real recorded screens, same PC:

| Model | Right answers | Time per frame | Time per answer | VRAM with clicks + stream (`-c 16384 -np 3`) |
|---|---:|---:|---:|---:|
| Echo Vision 1 `Q8_0` | 28 / 32 | 0.77 s | 0.29 s | 10.1 GB |
| Echo Vision 1 `Q4_K_M` | 29 / 32 | 0.72 s | 0.23 s | 6.9 GB |
| MiniCPM-o 4.5 `Q8_0` (not fine-tuned) | 29 / 32 | 0.75 s | 0.28 s | - |

## Usage with `llama.cpp`

Start `llama-server` (Vulkan or CUDA):

```bash
llama-server \
  -m echo-vision-1-Q8_0.gguf \
  -mm echo-vision-1-mmproj-F16.gguf \
  -ngl 99 -fa on -ctk q8_0 -ctv q8_0 -c 8192 -np 2 \
  --jinja --host 127.0.0.1 --port 8081
```

### Click Grounding Prompt Format

Echo Vision 1 expects a `000`–`999` normalized coordinate grid prompt (input image resized to 1280 px wide, JPEG q90):

- **User**: `<image>` + `Click point for: <element description>`
- **Assistant**: `XXX YYY` (two 3-digit integers in `000..999`, representing `(x / width * 1000, y / height * 1000)`).

For tiny controls or low-confidence first passes, crop a native-resolution window around the first prediction and re-query with the same prompt.

### General Vision / Screen Understanding

Send standard OpenAI-compatible `/v1/chat/completions` image + text messages with `"chat_template_kwargs": {"enable_thinking": false}` for fast single-sentence screen descriptions and visual Q&A.

## License, Base Model & Training Data Provenance

- **Echo Vision 1 Checkpoint License**: **Apache-2.0**, the same as its base model.
- **Base Model License (Verified from Official HF Repo)**: [`openbmb/MiniCPM-o-4_5`](https://huggingface.co/openbmb/MiniCPM-o-4_5) (commit `fb09628e`) explicitly states in its official `README.md`: *"The MiniCPM-o/V model weights and code are open-sourced under the [Apache-2.0](https://github.com/OpenBMB/MiniCPM-V/blob/main/LICENSE) license."* (Note: unlike earlier MiniCPM-V releases that used a separate MiniCPM Model License with commercial registration, `MiniCPM-o-4_5` itself lists Apache-2.0 for both weights and code; users should still review the upstream repo statement & license directly.)
- **Fine-Tuning Datasets & Licenses**:
  - `GroundCUA` — **MIT**
  - `VideoCUA` — **MIT**
  - `GroundGUI_RL` — **MIT**
  - `GUI-360` — **MIT**
  - `OmniAct` — **MIT**
  - `Roboflow UI` — **MIT**
  - `Aria-UI` — **Apache-2.0**
  - `OS-Atlas` — **Apache-2.0**
  - `Multimodal-Mind2Web` — **CC-BY-4.0**
  - Own Windows UI Automation (`win` / `pc_*`) synthetic & desktop grounding pairs — **MIT**
  - `agentsea/wave-ui` (including `js0nwu/webui` samples)

## Intended Use & Limitations

- **Intended Use**: Local desktop GUI element localization and visual screen grounding inside Echo and compatible `llama.cpp` clients on Windows/macOS/Linux.
- **Limitations**:
  - Trained primarily on 1080p–1440p desktop interfaces; very dense 4K pro-app toolbars (e.g., ScreenSpot-Pro) benefit from native-resolution crop zoom or accessibility-tree (UIA) resolution first.
  - Outputs point coordinates only; never executes OS input directly. Always pair with application-level safety gates and human confirmation for destructive or irreversible actions.
  - Not intended for high-stakes medical, legal, or safety-critical visual decisions.
