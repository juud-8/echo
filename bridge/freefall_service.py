"""Echo: Freefall as a service for the bridge and the tray icon.

Runs one private Freefall brain and the Windows client in `--serve` mode with
the same fresh owner token (only in these two processes' environments, never
on a command line, on disk or in a log), so the client may drive. The client
speaks JSON lines: requests on its stdin, events on its stdout (see
clients/core/src/runner.rs, run_serve). Esc twice on the PC ends the
client's session; the service then starts a fresh one.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import sys
from collections import deque
from pathlib import Path
from typing import Awaitable, Callable

log = logging.getLogger("echo.freefall")

ROOT = Path(__file__).resolve().parent.parent
SPEECH = ROOT / "speech-deps"
PORT = int(os.environ.get("ECHO_BRAIN_PORT", "8767"))


def _existing(*candidates: Path | None) -> Path:
    """First path that is a file, else the last non-None candidate."""
    last: Path | None = None
    for p in candidates:
        if p is None:
            continue
        last = p
        if p.is_file():
            return p
    return last or Path()


def _brain_python() -> Path:
    env_py = Path(os.environ["ECHO_PYTHON"]) if os.environ.get("ECHO_PYTHON") else None
    return _existing(
        env_py,
        ROOT / ".venv" / "Scripts" / "python.exe",
        ROOT / "brain" / "python" / "python.exe",
        Path(sys.executable),
        Path(r"C:\Program Files\Freefall\brain\python\python.exe"),
    )


def _brain_src() -> Path:
    src = ROOT / "src"
    if (src / "freefall").is_dir():
        return src
    return ROOT / "freefall-src" / "src"


def _client() -> Path:
    env_c = Path(os.environ["ECHO_CLIENT"]) if os.environ.get("ECHO_CLIENT") else None
    return _existing(
        env_c,
        ROOT / "bin" / "freefall-windows.exe",
        ROOT / "clients" / "target" / "release" / "freefall-windows.exe",
        Path(r"C:\ft\release\freefall-windows.exe"),
    )


BRAIN_PY = _brain_python()
BRAIN_SRC = _brain_src()
CLIENT = _client()
KEYS = ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "SUBQ_API_KEY", "GEMINI_API_KEY", "DEEPSEEK_API_KEY")
FOLDERS = {
    "ECHO_ACTIVITY_DIR": str(Path.home() / ".freefall" / "activity"),  # what calls cost, and the daily limit
    "ECHO_JOBS_DIR": str(Path.home() / ".freefall" / "jobs"),  # "every weekday at 8, ..." when it is spoken
    "ECHO_TOOLS_DIR": str(Path.home() / ".freefall" / "tools"),  # other people's tools the user added
    "ECHO_MODE_DIR": str(Path.home() / ".freefall" / "mode"),  # active preset, auto-tidy, remote GPU config
    "ECHO_MEMORY_DIR": str(Path.home() / ".freefall" / "memory"),  # local markdown / Obsidian-compatible memory
    "ECHO_PROJECTS_DIR": str(Path.home() / ".freefall" / "projects"),  # what Echo knows about long work; the results are in Documents
    "ECHO_CURATOR_DIR": str(Path.home() / ".freefall" / "curator"),  # idle-time self-improvement drafts
}
BOOT = (
    "import sys, runpy; sys.path.insert(0, sys.argv.pop(1)); sys.path.append(sys.argv.pop(1)); "
    "sys.argv[0] = 'freefall'; runpy.run_module('freefall.cli', run_name='__main__')"
)

Event = dict
OnEvent = Callable[[Event], Awaitable[None]]


def user_env() -> dict[str, str]:
    """This process's environment plus keys from Windows DPAPI (%APPDATA%\\Echo\\keys.dpapi)
    and HKCU\\Environment (set by hand)."""
    env = dict(os.environ)
    try:
        import ctypes, ctypes.wintypes as wt

        dpapi_file = Path(os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")) / "Echo" / "keys.dpapi"
        if dpapi_file.is_file():
            class _BLOB(ctypes.Structure):
                _fields_ = [("cbData", wt.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]
            raw = dpapi_file.read_bytes()
            in_b = _BLOB(len(raw), ctypes.create_string_buffer(raw, len(raw)))
            out_b = _BLOB()
            if ctypes.windll.crypt32.CryptUnprotectData(ctypes.byref(in_b), None, None, None, None, 0x1, ctypes.byref(out_b)):
                try:
                    data = json.loads(ctypes.string_at(out_b.pbData, out_b.cbData).decode("utf-8"))
                    if isinstance(data, dict):
                        for name in KEYS:
                            val = str(data.get(name) or "").strip()
                            if val:
                                env[name] = val
                finally:
                    ctypes.windll.kernel32.LocalFree(out_b.pbData)
    except Exception:
        pass
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
            for name in KEYS:
                if env.get(name):
                    continue
                try:
                    env[name] = str(winreg.QueryValueEx(k, name)[0])
                except OSError:
                    pass
    except ImportError:
        pass
    return env


class BrainJob:
    """Give the client the sole handle to a kill-on-close job containing its brain."""

    def __init__(self):
        import ctypes as c
        from ctypes import wintypes as w

        class Basic(c.Structure):
            _fields_ = [("times", c.c_int64 * 2), ("flags", w.DWORD),
                        ("min_ws", c.c_size_t), ("max_ws", c.c_size_t),
                        ("process_limit", w.DWORD), ("affinity", c.c_size_t),
                        ("priority", w.DWORD), ("scheduling", w.DWORD)]

        class Extended(c.Structure):
            _fields_ = [("basic", Basic), ("io", c.c_uint64 * 6), ("memory", c.c_size_t * 4)]

        kernel = c.WinDLL("kernel32", use_last_error=True)
        kernel.CreateJobObjectW.argtypes = [c.c_void_p, w.LPCWSTR]
        kernel.CreateJobObjectW.restype = w.HANDLE
        kernel.SetInformationJobObject.argtypes = [w.HANDLE, c.c_int, c.c_void_p, w.DWORD]
        kernel.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
        self.kernel = kernel
        self.handle = kernel.CreateJobObjectW(None, None)
        if not self.handle:
            raise c.WinError(c.get_last_error())
        limits = Extended()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not kernel.SetInformationJobObject(self.handle, 9, c.byref(limits), c.sizeof(limits)):
            error = c.WinError(c.get_last_error())
            self.close()
            raise error

    def assign(self, pid):
        import _winapi
        import ctypes as c
        process = _winapi.OpenProcess(0x101, False, pid)  # SET_QUOTA | TERMINATE
        try:
            if not self.kernel.AssignProcessToJobObject(self.handle, process):
                raise c.WinError(c.get_last_error())
        finally:
            _winapi.CloseHandle(process)

    def transfer(self, pid):
        import _winapi
        process = _winapi.OpenProcess(0x40, False, pid)  # DUP_HANDLE
        try:
            # Non-inheritable, no access rights needed. The handle lives until
            # client exit, including TerminateProcess, without client cleanup.
            _winapi.DuplicateHandle(_winapi.GetCurrentProcess(), self.handle, process, 0, False, 0)
        finally:
            _winapi.CloseHandle(process)
        self.close()

    def close(self):
        import _winapi
        if self.handle:
            _winapi.CloseHandle(self.handle)
            self.handle = None


class FreefallService:
    def __init__(self, on_event: OnEvent, mode: str = "drive"):
        self.on_event = on_event
        self.mode = mode
        self.brain: asyncio.subprocess.Process | None = None
        self.client: asyncio.subprocess.Process | None = None
        self.ready = asyncio.Event()
        self.closing = False
        self.task_running = False
        self.live = False
        self.quiet = False  # Live is on only for a typed request: microphone closed, not shown in the bar
        self.relive = False  # turn Live back on when the next session is up
        self._restarting = asyncio.Lock()
        self.voice = False  # voice commands: off until turned on
        self.recording = False
        self._token = ""
        self._runner: asyncio.Task | None = None
        self._brain_tail: deque[str] = deque(maxlen=25)

    # --- lifecycle ---------------------------------------------------------
    async def start(self) -> None:
        self._token = secrets.token_hex(32)
        self._runner = asyncio.create_task(self._run(), name="freefall-service")

    async def close(self) -> None:
        self.closing = True
        for p in (self.client, self.brain):
            if p is not None and p.returncode is None:
                try:
                    p.kill()
                except ProcessLookupError:
                    pass
        if self._runner:
            self._runner.cancel()

    async def restart(self) -> None:
        """A fresh brain and client (after a settings change). Live comes back on if it was on."""
        async with self._restarting:
            await self._restart()

    async def _restart(self) -> None:
        working = self.live or self.task_running
        self.relive = self.relive or (self.live and not self.quiet)
        await self.close()
        for p in (self.client, self.brain):
            if p is not None:
                try:
                    await asyncio.wait_for(p.wait(), 5)
                except (TimeoutError, ProcessLookupError):
                    pass
        if self._runner is not None:
            try:
                await self._runner
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        self.closing = False
        self.ready.clear()
        self.task_running = self.live = self.recording = False
        if working:  # the runner was cancelled before it could say so
            await self.on_event({"ev": "stopped"})
        await self.start()

    async def _run(self) -> None:
        try:
            while not self.closing:
                job = BrainJob()
                self.client = self.brain = None
                try:
                    await self._start_brain(job)
                    await self._run_client(job)
                finally:
                    self.ready.clear()
                    job.close()
                    for child in (self.client, self.brain):
                        if child is not None and child.returncode is None:
                            try:
                                child.kill()
                            except ProcessLookupError:
                                pass
                            await child.wait()  # release the port before restarting
                if self.closing:
                    break
                await asyncio.sleep(1.0)  # Esc twice or a crash: a fresh session
        except asyncio.CancelledError:
            pass
        except Exception as exc:  # noqa: BLE001
            log.exception("Freefall service failed")
            await self.on_event({"ev": "error", "message": f"Freefall service failed: {exc}"})

    async def _start_brain(self, job: BrainJob) -> None:
        env = user_env()
        env.update(FREEFALL_OWNER_TOKEN=self._token, PYTHONIOENCODING="utf-8")
        # Voice commands: local Parakeet speech-to-text, loaded on first use
        # and freed after 5 idle minutes; Live mode may still be turned on.
        env.update(FREEFALL_STT=os.environ.get("ECHO_STT", "parakeet:v3"), FREEFALL_SPEECH_PRELOAD="0",
                   FREEFALL_SPEECH_IDLE_UNLOAD_S="300", ECHO_LIVE_WITH_LOCAL_VOICE="1")
        # 2026-12-20: the MiniCPM step check stays opt-in (ECHO_STEP_CHECK=local): on real tasks it
        # said "no" after good clicks (3/8 passed with it, 6/7 without), 93% held-out notwithstanding.
        # The local next-step planner stays opt-in (ECHO_PLAN_CLOUD=auto): Claude plans by default.
        # 2026-12-23: close, show and move the windows of this PC by name (live/winctl.py). Set here only,
        # so the tests and other clients of the brain never touch a real window; ECHO_WINDOW_CONTROL=0 turns it off.
        env.setdefault("ECHO_WINDOW_CONTROL", os.environ.get("ECHO_WINDOW_CONTROL", "1"))
        env.setdefault("ECHO_STEP_CHECK", os.environ.get("ECHO_STEP_CHECK", "off"))
        env.setdefault("ECHO_PLAN_CLOUD", os.environ.get("ECHO_PLAN_CLOUD", "always"))
        # 2026-12-21: the live screen stream (local_model.py starts it with the click model).
        try:
            from local_model import STREAM_URL
        except Exception:
            STREAM_URL = ""
        if STREAM_URL:
            env.setdefault("ECHO_STREAM_URL", STREAM_URL)
        # 2026-12-21 (user: accuracy over speed; a flight search could not read prices):
        # the planner sees 1280 px screenshots, not 960, and thinks a little on every step.
        env.setdefault("ECHO_PLAN_CLOUD_WIDTH", "1280")
        env.setdefault("FREEFALL_OPERATOR", "owl:http://127.0.0.1:8081/v1")
        env.setdefault("ECHO_PLAN_THINKING", "low")
        try:
            if str(BRAIN_SRC) not in sys.path:
                sys.path.append(str(BRAIN_SRC))
            from freefall import modes as _modes, remote_gpu as _rgpu

            _mstate = _modes.ModeStore(Path(FOLDERS["ECHO_MODE_DIR"])).load()
            _mode = _modes.resolve_mode(_mstate["active"])
            env["ECHO_PLAN_CLOUD_OWN"] = env["ECHO_PLAN_CLOUD"]  # for when the user leaves Private (modes.follow)
            for _k, _v in _modes.env_for_mode(_mode).items():
                env[_k] = _v
            _gurl = _mstate.get("remote_gpu_url", "")
            if _gurl and _rgpu.validate_endpoint(_gurl)[0]:
                _base = _gurl.rstrip("/")
                if not _base.endswith("/v1"):
                    _base += "/v1"
                env["FREEFALL_OPERATOR"] = f"owl:{_base}"
        except Exception as _exc:  # noqa: BLE001
            log.debug("mode env skipped: %s", _exc)
        if os.environ.get("ECHO_LOG_RUNS") == "1" or os.environ.get("ECHO_RECORD") == "1":
            env.update(FREEFALL_LOG_SESSIONS="1", FREEFALL_RUNS_DIR=str(ROOT / "logs" / "runs"))
        if os.environ.get("ECHO_RECORD") == "1":
            # Every planner step's screenshot, prompt and reply (live/recorder.py).
            env["ECHO_RECORD_DIR"] = str(ROOT / "logs" / "tasks")
        env.update(FOLDERS)
        self.brain = await asyncio.create_subprocess_exec(
            str(BRAIN_PY), "-I", "-B", "-c", BOOT, str(BRAIN_SRC), str(SPEECH), "serve", "--port", str(PORT),
            env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
            creationflags=0x08000000,  # CREATE_NO_WINDOW
        )
        job.assign(self.brain.pid)
        assert self.brain.stdout is not None
        async with asyncio.timeout(40):
            while True:
                line = await self.brain.stdout.readline()
                if not line:
                    raise RuntimeError("the Freefall brain exited at start")
                text = line.decode("utf-8", "replace").rstrip()
                log.info("brain: %s", text)
                if "brain listening" in text:
                    break
        self._brain_tail: deque[str] = deque(maxlen=25)
        asyncio.create_task(self._drain_brain(self.brain), name="brain-log")

    async def _drain_brain(self, brain) -> None:
        assert brain is not None and brain.stdout is not None
        while line := await brain.stdout.readline():
            text = line.decode("utf-8", "replace").rstrip()
            if text:
                self._brain_tail.append(text[:300])
            log.log(logging.INFO if text.startswith("note: ") else logging.DEBUG, "brain: %s", text)
        if not self.closing and brain is self.brain and self.client and self.client.returncode is None:
            code = await brain.wait()
            # 4294967295 is what Windows reports for a process another program ended (Stop-Process does).
            label = "ended by another program" if code == 0xFFFFFFFF else str(code)
            tail = " | ".join(list(self._brain_tail)[-8:])
            if tail:
                log.error("the Freefall brain exited (%s); last output: %s", label, tail)
            else:
                log.error("the Freefall brain exited (%s)", label)
            await self.on_event({"ev": "error", "message": "the Freefall brain stopped"})

    async def _run_client(self, job: BrainJob) -> None:
        if not CLIENT.exists():
            raise RuntimeError(f"client not built: {CLIENT}")
        env = dict(os.environ)
        env["FREEFALL_OWNER_TOKEN"] = self._token
        self.client = await asyncio.create_subprocess_exec(
            str(CLIENT), "--brain", f"ws://127.0.0.1:{PORT}/v1/session", "--serve", "--mode", self.mode,
            *(["--live-provider", os.environ["ECHO_LIVE_PROVIDER"]] if os.environ.get("ECHO_LIVE_PROVIDER") else []),
            env=env, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, creationflags=0x08000000,
        )
        job.transfer(self.client.pid)
        asyncio.create_task(self._drain_stderr(self.client), name="client-stderr")
        assert self.client.stdout is not None
        while line := await self.client.stdout.readline():
            text = line.decode("utf-8", "replace").strip()
            if not text.startswith("{"):
                log.info("client: %s", text)
                continue
            try:
                ev = json.loads(text)
            except ValueError:
                continue
            if ev.get("ev") == "ready":
                self.ready.set()
                if self.voice:  # a fresh session after Esc twice keeps the choice
                    asyncio.create_task(self.send({"op": "voice", "on": True}))
                if self.relive:
                    self.relive = False
                    asyncio.create_task(self.send({"op": "live", "on": True, "speak": False, "source": "pc"}))
            elif ev.get("ev") == "task":
                self.task_running = ev.get("state") not in ("done", "stopped", "failed")
            elif ev.get("ev") == "live":
                self.live = bool(ev.get("on"))
            elif ev.get("ev") == "voice":
                self.voice = bool(ev.get("on"))
                self.recording = bool(ev.get("recording"))
            elif ev.get("ev") == "stopped":
                self.task_running = False
                self.live = False
            await self.on_event(ev)
        await self.client.wait()
        try:  # the helper hides the cursor while acting; if it died mid-act, bring it back
            import ctypes

            ctypes.windll.user32.SystemParametersInfoW(0x0057, 0, None, 0)
        except Exception:  # noqa: BLE001
            pass
        self.ready.clear()
        if self.task_running or self.live:
            self.task_running = self.live = False
            await self.on_event({"ev": "stopped"})
        log.info("client session ended (%s)", self.client.returncode)

    @staticmethod
    async def _drain_stderr(p: asyncio.subprocess.Process) -> None:
        assert p.stderr is not None
        while line := await p.stderr.readline():
            log.info("client: %s", line.decode("utf-8", "replace").rstrip()[:300])

    # --- requests ----------------------------------------------------------
    async def send(self, req: dict) -> bool:
        """One request to the client; False when no session is ready."""
        try:
            async with asyncio.timeout(10):
                await self.ready.wait()
        except TimeoutError:
            return False
        c = self.client
        if c is None or c.stdin is None or c.returncode is not None:
            return False
        c.stdin.write((json.dumps(req) + "\n").encode())
        await c.stdin.drain()
        return True
