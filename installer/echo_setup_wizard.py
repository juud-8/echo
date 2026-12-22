"""Echo First-Run Setup Wizard (Echo dark-glass & peach-pink-purple style).

Guides a new Windows user through:
  1. Entering their own Anthropic API key (required) and optional OpenAI /
     Gemini API keys — encrypted immediately with Windows DPAPI (never plain text).
  2. Checking available free disk space (>= 10 GB recommended).
  3. Downloading the local vision/click models (MiniCPM-o 4.5 Q4_K_M + vision
     mmproj + configurable Echo LoRA from models.json) and Parakeet v3 STT
     with a live progress bar and HTTP Range resume for interrupted downloads.

Can be run with `--check-only` to verify prerequisites non-interactively.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

from echo_keys import load_keys, save_keys

HERE = Path(__file__).resolve().parent


def load_manifest(manifest_path: Path | None = None) -> dict:
    p = manifest_path or (HERE / "models.json")
    return json.loads(p.read_text(encoding="utf-8"))


def detect_gpu_adapter_name() -> str:
    """Best-effort Windows GPU name (empty string if undetectable)."""
    try:
        import subprocess
        out = subprocess.check_output(
            [
                "powershell", "-NoProfile", "-Command",
                "(Get-CimInstance Win32_VideoController | Sort-Object AdapterRAM -Descending | Select-Object -First 1).Name",
            ],
            text=True, timeout=5, creationflags=0x08000000,
        ).strip()
        return out
    except Exception:
        return ""


def detect_gpu_vram_gb() -> float:
    """Best-effort Windows GPU VRAM query (returns 0.0 if undetectable)."""
    try:
        import subprocess
        out = subprocess.check_output(
            [
                "powershell", "-NoProfile", "-Command",
                "(Get-CimInstance Win32_VideoController | Measure-Object AdapterRAM -Maximum).Maximum",
            ],
            text=True, timeout=5, creationflags=0x08000000,
        ).strip()
        # Win32_VideoController AdapterRAM caps at 4 GB on 32-bit uint; check registry qwMemorySize too
        val = int(out) / (1024 ** 3) if out.isdigit() else 0.0
        reg = subprocess.check_output(
            [
                "powershell", "-NoProfile", "-Command",
                "(Get-ItemProperty 'HKLM:\\SYSTEM\\ControlSet001\\Control\\Class\\{4d36e968-e325-11ce-bfc1-08002be10318}\\0*' -Name 'HardwareInformation.qwMemorySize' -ErrorAction SilentlyContinue | Measure-Object 'HardwareInformation.qwMemorySize' -Maximum).Maximum",
            ],
            text=True, timeout=5, creationflags=0x08000000,
        ).strip()
        if reg.isdigit():
            val = max(val, int(reg) / (1024 ** 3))
        return round(val, 1)
    except Exception:
        return 0.0


def is_integrated_gpu(vram_gb: float | None = None, name: str | None = None) -> bool:
    """True for Intel HD/UHD/Iris and other adapters with < 6 GB dedicated VRAM.

    Pass `vram_gb`/`name` to avoid probing this machine (tests and explicit
    hardware selection). When both are omitted, this PC's adapter is queried.
    """
    probe = vram_gb is None and name is None
    vram = detect_gpu_vram_gb() if vram_gb is None else vram_gb
    if vram < 6.0:
        return True
    n = detect_gpu_adapter_name() if probe else (name or "")
    return any(h in n.lower() for h in ("intel hd", "intel uhd", "intel iris", "hd graphics", "uhd graphics"))


def detect_nvidia() -> bool:
    """True when an NVIDIA GPU is installed (then Echo can use llama.cpp's CUDA build)."""
    try:
        import subprocess
        out = subprocess.check_output(
            ["powershell", "-NoProfile", "-Command", "(Get-CimInstance Win32_VideoController).Name -join ';'"],
            text=True, timeout=5, creationflags=0x08000000,
        )
        return "nvidia" in out.lower()
    except Exception:
        return False


def install_cuda_build(manifest: dict, install_root: Path, *, on_progress=None, cancel_event=None) -> Path | None:
    """Download and unzip the CUDA llama-server for NVIDIA GPUs (best effort: Vulkan stays as fallback)."""
    import zipfile
    spec = manifest.get("nvidia_cuda") or {}
    zips = spec.get("zips") or []
    if not zips:
        return None
    dest = install_root / spec.get("dest_rel", "local-ai/llama-cuda")
    if (dest / "llama-server.exe").is_file():
        return dest
    tmp = dest.parent / (dest.name + ".download")
    new = tmp / "unpacked"  # moved into place only when both zips are in: a half install would count as installed
    for item in zips:
        url = item["url"]
        z = download_resumable(url, tmp / url.rsplit("/", 1)[-1], on_progress=on_progress, cancel_event=cancel_event,
                               size=item.get("bytes"), sha256=item.get("sha256"))
        with zipfile.ZipFile(z) as zf:
            for info in zf.infolist():
                name = Path(info.filename).name  # flat: the release zips keep everything at the top level
                if info.is_dir() or not name:
                    continue
                new.mkdir(parents=True, exist_ok=True)
                with zf.open(info) as src, open(new / name, "wb") as out:
                    shutil.copyfileobj(src, out)
    shutil.rmtree(dest, ignore_errors=True)
    new.rename(dest)
    shutil.rmtree(tmp, ignore_errors=True)
    return dest


def recommended_quality(manifest: dict, vram_gb: float) -> str:
    """"best" (Q8_0) on GPUs with >= 12 GB VRAM, "light" (Q4_K_M) below."""
    return "best" if vram_gb >= float(manifest.get("vram_q8_threshold_gb", 12.0)) else "light"


def select_models_for_hardware(manifest: dict, vram_gb: float | None = None, quality: str | None = None) -> list[dict]:
    """Q8_0 ("best") or Q4_K_M ("light"): the user's pick, else the one recommended for the GPU.

    Integrated GPUs (< 6 GB dedicated VRAM, or Intel HD/UHD/Iris) skip the Echo Vision 1 files
    and keep on-device speech only: names from Windows first, then the cloud model, find the clicks.
    """
    vram = detect_gpu_vram_gb() if vram_gb is None else vram_gb
    quality = quality if quality in ("best", "light") else recommended_quality(manifest, vram)
    # Explicit vram_gb (tests, manual pick): never probe this PC. Otherwise check the adapter name too.
    igpu = is_integrated_gpu(vram, "" if vram_gb is not None else detect_gpu_adapter_name())
    chosen = []
    for m in manifest.get("models", []):
        tier = m.get("tier")
        dest = str(m.get("dest_rel", "")).replace("\\", "/")
        vision = str(m.get("id", "")).startswith("echo_vision_1") or "echo-vision-1" in dest
        if igpu and (vision or tier in ("high_vram", "standard_vram")):
            continue
        if tier == "high_vram" and quality != "best":
            continue
        if tier == "standard_vram" and quality != "light":
            continue
        chosen.append(m)
    return chosen


def with_speech_files(models: list[dict]) -> list[dict]:
    """The list with the speech model as its single files, each an ordinary download. They go where
    Freefall looks for them (audio/local_speech.py), outside the Echo folder."""
    root = Path(os.environ.get("FREEFALL_MODELS_DIR") or Path.home() / ".freefall" / "models").expanduser()
    out = []
    for m in models:
        if m.get("speech_folder"):
            out += [{**f, "id": m["id"], "name": m["name"], "dest_rel": str(root / m["speech_folder"] / f["name"])}
                    for f in m["files"]]
        else:
            out.append(m)
    return out


def check_free_disk_gb(target_dir: Path) -> float:
    target_dir.mkdir(parents=True, exist_ok=True)
    usage = shutil.disk_usage(target_dir)
    return usage.free / (1024 ** 3)


def download_resumable(
    url: str,
    dest: Path,
    *,
    on_progress=None,
    cancel_event: threading.Event | None = None,
    chunk_bytes: int = 1024 * 512,
    size: int | None = None,
    sha256: str | None = None,
) -> Path:
    """Download `url` to `dest` with `.part` staging and HTTP Range resume. With `size` and
    `sha256`, only the complete and exact file ever gets its final name."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    if size and dest.is_file() and dest.stat().st_size < size:
        os.replace(dest, dest.with_suffix(dest.suffix + ".part"))  # cut short by an older Echo: finish it
    if dest.is_file() and dest.stat().st_size > 0:
        if on_progress:
            sz = dest.stat().st_size
            on_progress(sz, sz)
        return dest

    part = dest.with_suffix(dest.suffix + ".part")
    existing = part.stat().st_size if part.is_file() else 0
    headers = {"User-Agent": "EchoSetup/1.0"}
    if existing > 0:
        headers["Range"] = f"bytes={existing}-"

    req = urllib.request.Request(url, headers=headers)
    try:
        resp = urllib.request.urlopen(req, timeout=30)
    except urllib.error.HTTPError as exc:
        if exc.code == 416 and existing > 0:
            return _finish(part, dest, size, sha256)
        raise

    with resp:
        status = getattr(resp, "status", 200)
        if status == 206:
            mode = "ab"
            total = existing + int(resp.headers.get("Content-Length", "0") or 0)
            done = existing
        else:
            mode = "wb"
            total = int(resp.headers.get("Content-Length", "0") or 0)
            done = 0
        with open(part, mode) as f:
            while True:
                if cancel_event and cancel_event.is_set():
                    raise RuntimeError("Download paused by user")
                buf = resp.read(chunk_bytes)
                if not buf:
                    break
                f.write(buf)
                done += len(buf)
                if on_progress:
                    on_progress(done, total)
    if total and done < total:
        raise RuntimeError("the connection dropped")  # the .part stays: the next try goes on from here
    return _finish(part, dest, size, sha256)


def _finish(part: Path, dest: Path, size: int | None, sha256: str | None) -> Path:
    got = part.stat().st_size
    if size and got < size:
        raise RuntimeError("the connection dropped")
    if sha256:
        with open(part, "rb") as f:
            right = hashlib.file_digest(f, "sha256").hexdigest() == sha256
        if not right:
            part.unlink()
            raise RuntimeError("the file arrived damaged; it will be downloaded again")
    os.replace(part, dest)
    return dest


def run_gui(install_root: Path) -> int:
    import tkinter as tk
    from tkinter import messagebox, ttk

    manifest = load_manifest()
    min_gb = float(manifest.get("min_free_disk_gb", 10.0))
    free_gb = check_free_disk_gb(install_root)
    existing = load_keys()

    root = tk.Tk()
    root.title("Echo Setup")
    root.geometry("560x540")
    root.resizable(False, False)
    root.configure(bg="#14151B")
    for ico in (Path(__file__).resolve().parent.parent / "bridge" / "echo.ico",
                Path(__file__).resolve().parent.parent.parent / "bridge" / "echo.ico"):
        if ico.exists():
            try:
                root.iconbitmap(default=str(ico))
            except Exception:
                pass
            break

    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure(
        "Echo.Horizontal.TProgressbar",
        troughcolor="#232531",
        background="#EB6EA3",
        bordercolor="#232531",
        lightcolor="#FFB088",
        darkcolor="#9D6BE0",
        thickness=12,
    )

    # Header banner
    hdr = tk.Frame(root, bg="#1C1D26", padx=24, pady=18)
    hdr.pack(fill="x")
    tk.Label(hdr, text="Welcome to Echo", font=("Segoe UI Semibold", 20), fg="#FFFFFF", bg="#1C1D26").pack(anchor="w")
    tk.Label(
        hdr,
        text="Voice-controlled Windows assistant  •  Local vision & speech, private by design",
        font=("Segoe UI", 10),
        fg="#B6B9C8",
        bg="#1C1D26",
    ).pack(anchor="w", pady=(3, 0))

    body = tk.Frame(root, bg="#14151B", padx=24, pady=16)
    body.pack(fill="both", expand=True)

    tk.Label(
        body,
        text="1. API Keys (encrypted locally with Windows DPAPI — never stored in plain text)",
        font=("Segoe UI Semibold", 10),
        fg="#FFB088",
        bg="#14151B",
    ).pack(anchor="w", pady=(0, 8))

    entries: dict[str, tk.Entry] = {}
    for key_name, label_txt in (
        ("ANTHROPIC_API_KEY", "Anthropic API Key (required for Claude Haiku 5.5 planner):"),
        ("OPENAI_API_KEY", "OpenAI API Key (optional):"),
        ("GEMINI_API_KEY", "Gemini API Key (optional):"),
    ):
        tk.Label(body, text=label_txt, font=("Segoe UI", 9), fg="#D8DBE6", bg="#14151B").pack(anchor="w")
        ent = tk.Entry(
            body,
            show="•",
            font=("Consolas", 10),
            bg="#1F212B",
            fg="#FFFFFF",
            insertbackground="#EB6EA3",
            relief="flat",
            highlightthickness=1,
            highlightbackground="#323544",
            highlightcolor="#EB6EA3",
        )
        if existing.get(key_name):
            ent.insert(0, existing[key_name])
        ent.pack(fill="x", ipady=6, pady=(3, 10))
        entries[key_name] = ent

    disk_color = "#6EE7B7" if free_gb >= min_gb else "#FF6B84"
    tk.Label(
        body,
        text=f"2. Local Models  •  Free disk space: {free_gb:.1f} GB (recommended >= {min_gb:.0f} GB)",
        font=("Segoe UI Semibold", 10),
        fg=disk_color,
        bg="#14151B",
    ).pack(anchor="w", pady=(6, 4))

    vram_now = detect_gpu_vram_gb()
    rec = recommended_quality(manifest, vram_now)
    quality_var = tk.StringVar(value=rec)
    gpu_txt = f"your {vram_now:.0f} GB GPU" if vram_now > 0 else "your GPU"
    qrow = tk.Frame(body, bg="#14151B")
    qrow.pack(fill="x", pady=(0, 8))
    # No local vision model fits an integrated GPU, so there is nothing to pick there.
    no_vision = not any(m.get("tier") for m in select_models_for_hardware(manifest, vram_now))
    if no_vision:
        tk.Label(
            qrow, text="This graphics chip can't run Echo's vision model. Echo finds buttons by their Windows names,\n"
                       "and asks your cloud planner when it needs to look.",
            font=("Segoe UI", 9), fg="#D8DBE6", bg="#14151B", justify="left",
        ).pack(anchor="w")
    for val, title, detail in () if no_vision else (
        ("best", "Best accuracy (Q8)", "about 10.5 GB of video memory while Echo is in use"),
        ("light", "Light (Q4)", "about 6.5 GB of video memory, a few more missed clicks"),
    ):
        tag = f"  •  Recommended for {gpu_txt}" if val == rec else ""
        tk.Radiobutton(
            qrow, text=f"{title}: {detail}{tag}", variable=quality_var, value=val,
            font=("Segoe UI", 9), fg="#D8DBE6", bg="#14151B", selectcolor="#1F212B",
            activebackground="#14151B", activeforeground="#FFFFFF", highlightthickness=0, cursor="hand2",
        ).pack(anchor="w")

    status_var = tk.StringVar(value="Ready. Interrupted downloads resume automatically.")
    tk.Label(body, textvariable=status_var, font=("Segoe UI", 9), fg="#B6B9C8", bg="#14151B", wraplength=500, justify="left").pack(anchor="w", pady=(0, 8))

    pbar = ttk.Progressbar(body, style="Echo.Horizontal.TProgressbar", mode="determinate", maximum=100)
    pbar.pack(fill="x", pady=(0, 14))

    cancel_ev = threading.Event()
    finished_ok = [False]

    def on_save_and_download():
        ant = entries["ANTHROPIC_API_KEY"].get().strip()
        if not ant:
            messagebox.showerror("Anthropic API Key Required", "Please enter your Anthropic API key to continue.")
            return
        if check_free_disk_gb(install_root) < min_gb:
            if not messagebox.askyesno(
                "Low Disk Space",
                f"Only {check_free_disk_gb(install_root):.1f} GB free (recommended {min_gb:.0f} GB). Continue anyway?",
            ):
                return
        save_keys({k: e.get().strip() for k, e in entries.items()})
        btn_go.configure(state="disabled")

        def worker():
            try:
                models = with_speech_files(select_models_for_hardware(manifest, vram_now, quality_var.get()))
                for idx, m in enumerate(models, 1):
                    if m.get("placeholder") or "YOUR_HF_USERNAME" in str(m.get("url", "")):
                        root.after(0, status_var.set, f"Skipping placeholder optional model: {m['name']}")
                        continue
                    dest = install_root / m["dest_rel"]

                    def prog(done: int, total: int, _name=m["name"], _i=idx, _n=len(models)):
                        pct = (done / total * 100.0) if total > 0 else 0.0
                        mb_d = done / (1024 * 1024)
                        mb_t = total / (1024 * 1024)
                        root.after(0, lambda: (pbar.configure(value=pct), status_var.set(f"[{_i}/{_n}] {_name}: {mb_d:.1f} / {mb_t:.1f} MB ({pct:.0f}%)")))

                    download_resumable(m["url"], dest, on_progress=prog, cancel_event=cancel_ev,
                                       size=m.get("bytes"), sha256=m.get("sha256"))
                if detect_nvidia():
                    def cprog(done: int, total: int):
                        pct = (done / total * 100.0) if total > 0 else 0.0
                        root.after(0, lambda: (pbar.configure(value=pct), status_var.set(f"NVIDIA GPU: CUDA speed-up {done / 1048576:.0f} / {total / 1048576:.0f} MB")))
                    try:
                        install_cuda_build(manifest, install_root, on_progress=cprog, cancel_event=cancel_ev)
                    except Exception as exc:  # Vulkan works on NVIDIA too
                        root.after(0, status_var.set, f"CUDA download skipped ({exc}); Echo will use Vulkan.")
                finished_ok[0] = True
                root.after(0, lambda: (pbar.configure(value=100), status_var.set("Setup complete! Launching Echo…"), root.after(900, root.destroy)))
            except Exception as exc:
                # Bind now: Python deletes `exc` when the except block ends, before Tk runs the lambda.
                msg = f"Paused / error: {exc}"
                root.after(0, lambda: (status_var.set(msg), btn_go.configure(state="normal")))

        threading.Thread(target=worker, daemon=True).start()

    btn_row = tk.Frame(body, bg="#14151B")
    btn_row.pack(fill="x", pady=(6, 0))
    btn_go = tk.Button(
        btn_row,
        text="Save Keys & Download Models",
        command=on_save_and_download,
        font=("Segoe UI Semibold", 10),
        bg="#EB6EA3",
        fg="#FFFFFF",
        activebackground="#D9578E",
        activeforeground="#FFFFFF",
        relief="flat",
        padx=18,
        pady=9,
        cursor="hand2",
    )
    btn_go.pack(side="right")

    def on_skip_models():
        ant = entries["ANTHROPIC_API_KEY"].get().strip()
        if not ant:
            messagebox.showerror("Anthropic API Key Required", "Please enter your Anthropic API key first.")
            return
        save_keys({k: e.get().strip() for k, e in entries.items()})
        finished_ok[0] = True
        root.destroy()

    tk.Button(
        btn_row,
        text="Save Keys Only",
        command=on_skip_models,
        font=("Segoe UI", 9),
        bg="#262835",
        fg="#D8DBE6",
        relief="flat",
        padx=14,
        pady=9,
        cursor="hand2",
    ).pack(side="right", padx=(0, 10))

    root.protocol("WM_DELETE_WINDOW", lambda: (cancel_ev.set(), root.destroy()))
    root.mainloop()
    return 0 if finished_ok[0] else 1


if __name__ == "__main__":
    root_dir = Path(os.environ.get("ECHO_INSTALL_DIR") or HERE.parent)
    if "--check-only" in sys.argv:
        m = load_manifest()
        free = check_free_disk_gb(root_dir)
        vram = detect_gpu_vram_gb()
        picked = [x["id"] for x in select_models_for_hardware(m, vram)]
        print(json.dumps({"free_gb": round(free, 2), "min_gb": m.get("min_free_disk_gb", 12.0), "vram_gb": vram,
                          "nvidia": detect_nvidia(), "selected_models": picked}))
        raise SystemExit(0)
    raise SystemExit(run_gui(root_dir))
