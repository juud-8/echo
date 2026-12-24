"""The Echo part of `freefall doctor`: speech, keys, ports, driver, clicks, phone.

Reads only. A key is reported by its name, never its value. Every line that is not
right carries the one thing to do about it.
"""

from __future__ import annotations

import csv
import importlib.util
import io
import json
import os
import subprocess
import sys
import urllib.request
from dataclasses import dataclass
from pathlib import Path

NOWIN = 0x08000000
PORTS = {8791: "phone and app link", 8792: "Echo bar", 8767: "brain", 8793: "speech", 8081: "local vision model"}
PLANNERS = {"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY", "deepseek": "DEEPSEEK_API_KEY",
            "gemini": "GEMINI_API_KEY"}
KEY_MENU = "right-click the Echo cloud, open API keys and paste it"


@dataclass(frozen=True)
class Line:
    name: str
    status: str
    fix: str | None = None  # None: nothing to do


def echo_root() -> Path | None:
    """The Echo folder this Freefall belongs to; None for a plain Freefall."""
    places = [Path(os.environ["ECHO_HOME"])] if os.environ.get("ECHO_HOME") else []
    places += list(Path(__file__).resolve().parents)[1:4]
    return next((p for p in places if (p / "bridge" / "bridge.py").is_file()), None)


def _module(path: Path):
    """One of Echo's own scripts, which import their neighbours by name."""
    if str(path.parent) not in sys.path:
        sys.path.append(str(path.parent))
    spec = importlib.util.spec_from_file_location(f"echo_doctor_{path.stem}", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _run(*cmd: str) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=10, creationflags=NOWIN, errors="replace",
                              stdin=subprocess.DEVNULL).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def get_json(url: str) -> dict | None:
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(url, timeout=2) as r:
            got = json.loads(r.read(65536))
        return got if isinstance(got, dict) else None
    except (OSError, ValueError):
        return None


def speech_model() -> Line:
    from .audio import local_speech as ls

    why = ls.problem("parakeet:v3")
    if why is None:
        return Line("speech model", "Parakeet v3 is ready")
    if ls.runtime_available() and ls.python_supported():
        return Line("speech model", "not downloaded, so Echo cannot hear you",
                    "Start Echo and leave it on: it downloads by itself (about 640 MB).")
    return Line("speech model", "cannot run here", why)


def voice(root: Path) -> Line:
    from .audio import kokoro, local_speech

    folder = root / "local-ai" / "voices" / "kokoro"
    if not all((folder / f).is_file() for f in ("kokoro-v1.0.onnx", "voices-v1.0.bin")):
        return Line("spoken replies", "the voice files are not downloaded, so replies are text only",
                    "Start Echo and leave it on: it downloads by itself (about 340 MB).")
    if not kokoro.dictionary_installed() or not local_speech.runtime_available():
        return Line("spoken replies", "a Python package is missing, so replies are text only",
                    r'In the Echo folder, run: .\.venv\Scripts\python.exe -m pip install -e ".[local-stt]"')
    return Line("spoken replies", "Kokoro is ready")


def keys(root: Path, provider: str) -> Line:
    """The key the chosen planner needs, by name. Values never leave the key store."""
    names = {n for n in PLANNERS.values() if os.environ.get(n)}
    try:
        store = _module(root / "installer" / "echo_keys.py")
        names |= {n for n, v in store.load_keys().items() if v}
    except Exception:  # noqa: BLE001 - no store, or saved by another Windows user
        pass
    if sys.platform == "win32":
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
                for n in PLANNERS.values():
                    try:
                        if winreg.QueryValueEx(k, n)[0]:
                            names.add(n)
                    except OSError:
                        pass
        except OSError:
            pass
    need = PLANNERS.get(provider.split(":", 1)[0])
    saved = ", ".join(sorted(names)) or "none"
    if need and need not in names:
        return Line("API key", f"{need} is missing (saved: {saved})", f"Start Echo, {KEY_MENU}.")
    return Line("API key", f"{need or provider} found (saved: {saved})")


def _owners() -> dict[int, str]:
    """Which program listens on each of Echo's ports."""
    pids: dict[int, str] = {}
    for row in _run("netstat", "-ano", "-p", "TCP").splitlines():
        cols = row.split()
        if len(cols) == 5 and cols[2].endswith(":0") and cols[4].isdigit():  # a listener, in any language
            port = cols[1].rpartition(":")[2]
            if port.isdigit() and int(port) in PORTS:
                pids[int(port)] = cols[4]
    names = {}
    for row in csv.reader(io.StringIO(_run("tasklist", "/FO", "CSV", "/NH") if pids else "")):
        if len(row) > 1:
            names[row[1]] = row[0]
    return {port: f"{names.get(pid, 'a program')} (process {pid})" for port, pid in pids.items()}


def ports(owners: dict[int, str], echo_up: bool) -> Line:
    if echo_up:
        return Line("ports", "Echo is running")
    if not owners:
        return Line("ports", "free (Echo is not running)")
    who = "; ".join(f"{p} for the {PORTS[p]} is used by {o}" for p, o in sorted(owners.items()))
    return Line("ports", who, "Echo is not running, but something holds its ports. Close that program, or restart the PC "
                "if it is left over from Echo.")


def driver(root: Path) -> Line:
    client = [Path(os.environ["ECHO_CLIENT"])] if os.environ.get("ECHO_CLIENT") else []
    client += [root / "bin" / "freefall-windows.exe", root / "clients/target/release/freefall-windows.exe",
               Path(r"C:\ft\release\freefall-windows.exe")]
    bar = [root / "app" / "Echo.exe", root / "clients/target/release/echo.exe"]
    missing = [n for n, places in (("the mouse and keyboard driver", client), ("the Echo bar", bar))
               if not any(p.is_file() for p in places)]
    if missing:
        return Line("programs", f"{' and '.join(missing)} not found",
                    "Reinstall Echo, or in the clients folder run: cargo build --release --locked -p freefall-windows")
    return Line("programs", "the bar and the driver are here")


def clicks(root: Path, key_ok: bool) -> Line:
    """How Echo finds a button that has no name in Windows."""
    try:
        setup = _module(root / "installer" / "echo_setup_wizard.py")
        name, vram = setup.detect_gpu_adapter_name() or "graphics", setup.detect_gpu_vram_gb()
        small = setup.is_integrated_gpu(vram, name)
    except Exception:  # noqa: BLE001
        return Line("clicking", "could not check the graphics chip")
    models = root / "local-ai" / "models" / "echo-vision-1"
    local = any(models.glob("*.gguf")) if models.is_dir() else False
    if local and not small:
        return Line("clicking", f"{name}: the local vision model is here")
    why = "is too small for the local vision model" if small else "can run the local vision model, which is not downloaded"
    if key_ok:
        return Line("clicking", f"{name} {why}, so the cloud planner finds buttons that Windows cannot name",
                    None if small else "Start Echo and wait for its download.")
    return Line("clicking", f"{name} {why}, and the cloud planner has no key",
                f"Add the API key above, or Echo can only click things Windows can name: {KEY_MENU}.")


def phone(root: Path, echo_up: bool) -> Line:
    """Optional, so not being set up is not a fault."""
    try:
        link = _module(root / "bridge" / "phone_link.py")
    except Exception:  # noqa: BLE001
        return Line("phone link", "not part of this copy")
    off = r"not set up (optional: .\phone.ps1)"
    if not link.TAILSCALE.is_file():
        return Line("phone link", off)
    try:
        me = json.loads(_run(str(link.TAILSCALE), "status", "--json") or "{}")
        serve = json.loads(_run(str(link.TAILSCALE), "serve", "status", "--json") or "{}")
    except ValueError:
        return Line("phone link", "Tailscale did not answer", "Open Tailscale and check that it is running.")
    host = str(me.get("Self", {}).get("DNSName", "")).rstrip(".")
    target = link.current_target(serve, host)
    if target is None:
        return Line("phone link", off)
    if target != link.TARGET:
        return Line("phone link", f"port {link.HTTPS_PORT} is used for something else",
                    "Set ECHO_PHONE_PORT to a free port and run .\\phone.ps1 again.")
    if me.get("BackendState") != "Running":
        return Line("phone link", "Tailscale is not connected", "Open Tailscale and sign in.")
    return Line("phone link", "shared with your tailnet" + ("" if echo_up else ", works while Echo is running"))


def extras(root: Path) -> list[Line]:
    """New Echo subsystems: mode preset, remote GPU endpoint, memory/Obsidian, curator, runs hygiene."""
    out: list[Line] = []
    try:
        from . import curator, memory, modes, remote_gpu, tidy

        store = modes.ModeStore()
        state = store.load()
        mode = modes.resolve_mode(state["active"])
        out.append(Line("mode", f"{mode.label} (auto-tidy: {'on' if state.get('auto_tidy') else 'off'})"))
        if gpu_url := state.get("remote_gpu_url"):
            ok, msg, _ = remote_gpu.probe_endpoint(gpu_url, timeout_s=1.5)
            out.append(Line("remote GPU", msg, None if ok else "Check that llama-server/vLLM is running and reachable over Tailscale or HTTPS."))
        mem_dir = memory.default_folder(state.get("obsidian_vault", ""))
        mem = memory.MemoryStore(mem_dir)
        q_count = len(mem.quarantined(50))
        vault_note = "Obsidian vault linked" if state.get("obsidian_vault") else "local markdown"
        out.append(Line("memory", f"{vault_note} ({len(mem.recent(100))} notes, {q_count} quarantined)"))
        cur = curator.Curator()
        pending = len(cur.list_drafts(status="pending"))
        out.append(Line("curator", f"{pending} pending self-improvement draft{'s' if pending != 1 else ''}"))
        runs_dir = root / "runs"
        empty = sum(1 for p in runs_dir.glob("*.jsonl") if p.stat().st_size == 0) if runs_dir.is_dir() else 0
        if empty:
            out.append(Line("runs clutter", f"{empty} empty log file(s) in runs/", "Say 'tidy up' or tap Tidy up in the Modes tab."))
    except Exception:  # noqa: BLE001
        pass
    return out


def check(provider: str) -> list[Line]:
    root = echo_root()
    if root is None or sys.platform != "win32":
        return []
    health = get_json("http://127.0.0.1:8792/health")
    echo_up = bool(health and health.get("ok"))
    key = keys(root, provider)
    lines = [key, speech_model(), voice(root), driver(root), clicks(root, key.fix is None), ports(_owners(), echo_up),
             phone(root, echo_up)]
    speech = get_json("http://127.0.0.1:8793/health") if echo_up else None
    for problem in (speech or {}).get("problems", []):  # what the running server found, if that is something else
        if all(line.fix is None for line in lines[1:3]):
            lines.append(Line("speech server", "running, with a problem", str(problem)[:300]))
    lines.extend(extras(root))
    return lines
