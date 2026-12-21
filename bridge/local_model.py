"""Echo's local click model (GUI-Owl-1.5-8B, llama.cpp Vulkan) on demand.

Started when Live turns on, stopped after Live has been off for IDLE_STOP_S
(renders and games get the GPU back). Freefall reaches it as
`grounder` = owl:http://127.0.0.1:8081/v1.
Measured 2026-12-17 on the RX 7800 XT, 72 real click targets, a fresh frame
each: GUI-Owl Q6_K + native crop zoom 79% at 1.5 s, ~8 GB VRAM, all on GPU;
Holo4-35B-A3B IQ3_XXS was 78% at 2.85 s with 10 expert layers on the CPU
(its args are kept in HOLO4_ARGS to switch back).
"""
from __future__ import annotations

import asyncio
import functools
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

log = logging.getLogger("echo.local_model")

ROOT = Path(__file__).resolve().parent.parent / "local-ai"


def _existing(*candidates: Path | None) -> Path:
    last: Path | None = None
    for p in candidates:
        if p is None:
            continue
        last = p
        if p.is_file():
            return p
    return last or Path()


def _llama_server() -> Path:
    bundled = ROOT / "llama-vk2" / "llama-server.exe"
    if bundled.is_file():
        return bundled
    which = shutil.which("llama-server")
    return Path(which) if which else bundled


def _stt_python() -> Path:
    env_py = Path(os.environ["ECHO_PYTHON"]) if os.environ.get("ECHO_PYTHON") else None
    return _existing(
        env_py,
        ROOT.parent / ".venv" / "Scripts" / "python.exe",
        ROOT.parent / "brain" / "python" / "python.exe",
        Path(sys.executable),
    )


def _cpu_threads() -> int:
    """Never oversubscribe a 4-core/4-thread Kaby Lake CPU; bigger CPUs keep the previous 6."""
    return max(1, min(6, os.cpu_count() or 4))


@functools.lru_cache(maxsize=1)
def _dedicated_vram_gb() -> float:
    """Dedicated GPU memory in GB, or 0.0 for integrated / undetectable adapters."""
    try:
        out = subprocess.check_output(
            [
                "powershell", "-NoProfile", "-Command",
                "(Get-CimInstance Win32_VideoController | Measure-Object AdapterRAM -Maximum).Maximum",
            ],
            text=True, timeout=5, creationflags=0x08000000,
        ).strip()
        val = int(out) / (1024 ** 3) if out.isdigit() else 0.0
        # AdapterRAM is a 32-bit field that caps at 4 GB: read the driver's 64-bit size too,
        # or every dedicated GPU over 4 GB would look integrated.
        reg = subprocess.check_output(
            [
                "powershell", "-NoProfile", "-Command",
                "(Get-ItemProperty 'HKLM:\\SYSTEM\\ControlSet001\\Control\\Class\\"
                "{4d36e968-e325-11ce-bfc1-08002be10318}\\0*' -Name 'HardwareInformation.qwMemorySize' "
                "-ErrorAction SilentlyContinue | Measure-Object 'HardwareInformation.qwMemorySize' -Maximum).Maximum",
            ],
            text=True, timeout=5, creationflags=0x08000000,
        ).strip()
        if reg.isdigit():
            val = max(val, int(reg) / (1024 ** 3))
        name = subprocess.check_output(
            [
                "powershell", "-NoProfile", "-Command",
                "(Get-CimInstance Win32_VideoController | Sort-Object AdapterRAM -Descending | Select-Object -First 1).Name",
            ],
            text=True, timeout=5, creationflags=0x08000000,
        ).strip().lower()
        igpu = any(h in name for h in ("intel hd", "intel uhd", "intel iris", "hd graphics", "uhd graphics"))
        if igpu or val < 6.0:
            return 0.0
        return val
    except Exception:
        return 0.0


SERVER = _llama_server()
# 2026-12-20: our own MiniCPM-o 4.5 + LoRA (clicks, step check, next step; vast 5090 run) replaces
# GUI-Owl: 83% on the 72 real targets at ~1 s with Echo's zoom pass (GUI-Owl 79% at 1.5 s).
# ECHO_LOCAL_MODEL=GUI-Owl-1.5-8B-GGUF switches back (no LoRA then).
# 2026-12-20: Echo Vision 1 single merged GGUF (Q8_0 default on >=12 GB VRAM: 83.3% zoom /
# 77.8% single-pass on 72 real targets, ~10.6 GB VRAM on 16 GB RX 7800 XT), falling back to
# base MiniCPM-o 4.5 Q4_K_M + F16 click LoRA if the merged release artifact is not present.
_MERGED_DIR = ROOT / "models" / "echo-vision-1"
if (_MERGED_DIR / "echo-vision-1-Q8_0.gguf").is_file() and (_MERGED_DIR / "echo-vision-1-mmproj-F16.gguf").is_file():
    MODEL_DIR = _MERGED_DIR
    MODEL = _MERGED_DIR / "echo-vision-1-Q8_0.gguf"
    MMPROJ = _MERGED_DIR / "echo-vision-1-mmproj-F16.gguf"
    LORA = None
elif (_MERGED_DIR / "echo-vision-1-Q4_K_M.gguf").is_file() and (_MERGED_DIR / "echo-vision-1-mmproj-F16.gguf").is_file():
    MODEL_DIR = _MERGED_DIR
    MODEL = _MERGED_DIR / "echo-vision-1-Q4_K_M.gguf"
    MMPROJ = _MERGED_DIR / "echo-vision-1-mmproj-F16.gguf"
    LORA = None
else:
    MODEL_DIR = ROOT / "models" / "MiniCPM-o-4.5-GGUF"
    MODEL = MODEL_DIR / "MiniCPM-o-4_5-Q4_K_M.gguf"
    MMPROJ = MODEL_DIR / "MiniCPM-o-4_5-vision-F16.gguf"
    LORA = ROOT / "models" / "echo-lora" / "echo-minicpm-lora-2026-12-20-f16.gguf"
# Echo: ECHO_LOCAL_MODEL = a folder name under local-ai\models (one model .gguf
# and one *mmproj*.gguf in it) picks another local model for A/B tests.
_pick = os.environ.get("ECHO_LOCAL_MODEL", "").strip()
if _pick and "/" not in _pick and "\\" not in _pick and ".." not in _pick and (ROOT / "models" / _pick).is_dir():
    MODEL_DIR = ROOT / "models" / _pick
    _ggufs = sorted(MODEL_DIR.glob("*.gguf"))
    MMPROJ = next((g for g in _ggufs if "mmproj" in g.name.lower()), MMPROJ)
    MODEL = next((g for g in _ggufs if "mmproj" not in g.name.lower()), MODEL)
    LORA = None
PORT = 8081
IDLE_STOP_S = 600
_THREADS = _cpu_threads()
ARGS = [
    "-m", str(MODEL), "-mm", str(MMPROJ),
    "-dev", "Vulkan0", "-ngl", "99", "-fa", "on", "-ctk", "q8_0", "-ctv", "q8_0", "-c", "8192", "-np", "2",
    "-b", "2048", "-ub", "512", "-t", str(_THREADS), "-tb", str(_THREADS), "--cache-ram", "4096",
    "--jinja", "--host", "127.0.0.1", "--port", str(PORT),
]
if LORA is not None and LORA.exists():
    # Echo's requests turn it on per request ("lora": [{"id": 0, "scale": 1}]). This llama.cpp build ignores
    # --lora-init-without-apply (requests without "lora" still got it), so start() also sets the
    # server-wide scale to 0: anything else on this server gets the original model.
    ARGS += ["--lora", str(LORA), "--lora-init-without-apply"]
elif "GUI-Owl" in MODEL_DIR.name:
    ARGS += ["--image-min-tokens", "256", "--image-max-tokens", "1600"]
HOLO4 = ROOT / "models" / "Holo4-35B-A3B-GGUF"
HOLO4_ARGS = [
    "-m", str(HOLO4 / "Holo4-35B-A3B.i1-IQ3_XXS.gguf"), "-mm", str(HOLO4 / "mmproj.f16.gguf"),
    "--chat-template-file", str(HOLO4 / "chat_template.jinja"),
    "-dev", "Vulkan0", "-ngl", "99", "--n-cpu-moe", "10", "-c", "8192", "-fa", "on", "-np", "1", "--jinja",
    "--host", "127.0.0.1", "--port", str(PORT),
]
NOWIN = 0x08000000
# Echo: on-device speech for local Live (Parakeet v3 on the CPU, port 8793).
STT_PY = _stt_python()
STT_SCRIPT = ROOT / "stt_server.py"


class LocalModel:
    def __init__(self) -> None:
        self.proc: subprocess.Popen | None = None
        self.stt: subprocess.Popen | None = None
        self.off_since: float | None = None

    @property
    def available(self) -> bool:
        return SERVER.exists() and MODEL.exists() and MMPROJ.exists()

    def healthy(self) -> bool:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/health", timeout=1) as r:
                return b'"ok"' in r.read()
        except Exception:
            return False

    def start_stt(self) -> None:
        if not (STT_PY.exists() and STT_SCRIPT.exists()) or (self.stt is not None and self.stt.poll() is None):
            return
        logf = open(ROOT / "stt-server.log", "ab")
        self.stt = subprocess.Popen([str(STT_PY), "-I", str(STT_SCRIPT)], stdout=logf, stderr=subprocess.STDOUT,
                                    creationflags=NOWIN, cwd=str(ROOT))
        log.info("Local speech starting (pid %s)", self.stt.pid)

    def start(self) -> None:
        self.off_since = None
        self.start_stt()
        if not self.available or (self.proc is not None and self.proc.poll() is None) or self.healthy():
            return
        env = dict(os.environ)
        # Dedicated VRAM: keep weights in device memory. Integrated GPUs (HD 630)
        # only have host-visible shared memory, so this flag would fail allocate.
        if _dedicated_vram_gb() >= 6.0:
            env["GGML_VK_DISABLE_HOST_VISIBLE_VIDMEM"] = "1"
        logf = open(ROOT / "local-model-server.log", "ab")
        self.proc = subprocess.Popen([str(SERVER), *ARGS], stdout=logf, stderr=subprocess.STDOUT, env=env,
                                     creationflags=NOWIN)
        log.info("Local model starting (pid %s)", self.proc.pid)
        if LORA is not None and LORA.exists():
            threading.Thread(target=self._lora_off_by_default, args=(self.proc,), daemon=True).start()

    def _lora_off_by_default(self, proc: subprocess.Popen) -> None:
        for _ in range(240):
            if proc.poll() is not None:
                return
            if self.healthy():
                try:
                    req = urllib.request.Request(f"http://127.0.0.1:{PORT}/lora-adapters", method="POST",
                                                 data=b'[{"id": 0, "scale": 0.0}]', headers={"Content-Type": "application/json"})
                    urllib.request.urlopen(req, timeout=5).read()
                    log.info("Click LoRA loaded, off unless a request asks for it")
                except Exception:
                    log.exception("Could not set the LoRA default scale")
                return
            time.sleep(0.5)

    def stop(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
            log.info("Local model stopped")
        self.proc = None
        if self.stt is not None and self.stt.poll() is None:
            self.stt.terminate()
        self.stt = None

    def live_changed(self, on: bool) -> None:
        if on:
            self.start()
        elif self.off_since is None:
            self.off_since = time.monotonic()

    async def watch(self, live_on) -> None:
        """Stop the model once Live has been off long enough."""
        while True:
            await asyncio.sleep(30)
            if live_on():
                self.off_since = None
            elif self.proc is not None:
                if self.off_since is None:
                    self.off_since = time.monotonic()
                elif time.monotonic() - self.off_since > IDLE_STOP_S:
                    self.stop()
