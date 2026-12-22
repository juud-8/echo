"""First run, without a setup wizard: Echo downloads its models by itself.

- models: the Parakeet speech model, the Kokoro voice, and Echo Vision 1 + its vision encoder, listed in installer/models.json,
  downloaded with resume in the background on first start. The welcome tour (tour.rs) offers Best (Q8)
  or Light (Q4), with the one that fits the GPU already chosen; the shared files come first, so there
  is time to pick.
- NVIDIA: llama.cpp's official CUDA build too (Echo goes back to Vulkan if it does not start).
- keys: pasted into Echo's menu (from the tour, or when Echo first needs one), saved with Windows
  DPAPI (installer/echo_keys.py). Never logged.
"""
from __future__ import annotations

import importlib.util
import logging
import os
import threading
import time
from pathlib import Path
from typing import Callable

log = logging.getLogger("echo.first_run")

HERE = Path(__file__).resolve().parent
APP_ROOT = HERE.parent  # installed: %LOCALAPPDATA%\Echo ; dev: echo-pc
_INSTALLER_DIRS = (APP_ROOT / "installer", APP_ROOT / "release" / "installer")


def _load(name: str):
    for d in _INSTALLER_DIRS:
        p = d / f"{name}.py"
        if p.is_file():
            import sys
            if str(d) not in sys.path:
                sys.path.append(str(d))  # echo_setup_wizard imports echo_keys from its own folder
            spec = importlib.util.spec_from_file_location(f"echo_{name}", p)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            return mod, d
    return None, None


QUALITY_FILE = APP_ROOT / "local-ai" / "quality.txt"  # "best" or "light": what the user picked (local_model reads it)


def picked_quality() -> str | None:
    try:
        q = QUALITY_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return q if q in ("best", "light") else None


def _models_needed(setup, install_dir: Path, quality: str | None = None) -> list[dict]:
    """What is still to download. The model an existing install uses is kept unless the user picks the other one."""
    manifest = setup.load_manifest(install_dir / "models.json")
    out = []
    try:  # a model Echo already uses (any location local_model finds) counts as present
        import local_model as lm
        have_vision = lm.MODEL.is_file() and lm.MMPROJ.is_file() and (lm.STREAM or lm._ONE_FILE)
        full = {Path(m["dest_rel"]).name: int(m.get("bytes") or 0) for m in manifest.get("models", []) if m.get("dest_rel")}
        if any(f.stat().st_size < full.get(f.name, 0) for f in (lm.MODEL, lm.MMPROJ) if f.is_file()):
            have_vision = False  # cut short by an older version: get it again
        if have_vision and quality and lm._ONE_FILE:
            have_vision = ("Q8" in lm.MODEL.name) == (quality == "best")
    except Exception:
        have_vision = False
    for m in setup.with_speech_files(setup.select_models_for_hardware(manifest, quality=quality)):
        # Integrated GPUs already omit Echo Vision 1 in select_models_for_hardware.
        if have_vision and str(m.get("id", "")).startswith("echo_vision_1"):
            continue
        if not m.get("url") or m.get("placeholder"):
            continue
        dest = APP_ROOT / m["dest_rel"]
        if not dest.is_file() or dest.stat().st_size < int(m.get("bytes") or 0):
            out.append(m)
    return sorted(out, key=lambda m: bool(m.get("tier")))  # the big model last: the user may still switch


KEY_NAMES = ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "DEEPSEEK_API_KEY")


def has_key() -> bool:
    try:
        from freefall_service import user_env
        return bool(user_env().get("ANTHROPIC_API_KEY"))
    except Exception:
        return bool(os.environ.get("ANTHROPIC_API_KEY"))


class FirstRun:
    def __init__(self, on_models_ready: Callable[[], None], on_key_saved: Callable[[], None]):
        self.setup, self.install_dir = _load("echo_setup_wizard")
        self.keys, _ = _load("echo_keys")
        self.on_models_ready = on_models_ready
        self.on_key_saved = on_key_saved
        self.state = {"phase": "checking", "name": "", "done": 0, "total": 0, "error": "", "key": has_key(),
                      "quality": "", "recommended": "", "vram": 0, "choose": False}
        self.cancel = threading.Event()
        self.lock = threading.Lock()
        self.models: list[dict] = []
        if self.setup is not None:
            try:
                self.models = _models_needed(self.setup, self.install_dir, picked_quality())
                if any(m.get("tier") for m in self.models):
                    vram = self.setup.detect_gpu_vram_gb()
                    rec = self.setup.recommended_quality(self.setup.load_manifest(self.install_dir / "models.json"), vram)
                    self.state.update(vram=round(vram), recommended=rec, quality=picked_quality() or rec, choose=True)
            except Exception as exc:  # noqa: BLE001
                log.warning("first run: could not read the model list: %s", exc)
        self.state["phase"] = "downloading" if self.models else "ready"

    def message(self) -> dict:
        """For the welcome tour: which model to pick, and how far the download is."""
        st = self.state
        pct = int(st["done"] * 100 / st["total"]) if st["total"] else 0
        return {"type": "setup", "choose": bool(st["choose"]), "quality": st["quality"], "recommended": st["recommended"],
                "vram": st["vram"], "pct": min(pct, 99) if st["phase"] in ("downloading", "error") else None}

    def vision_missing(self) -> bool:
        """Echo can't work yet: its vision model is still on the way."""
        return self.state["phase"] != "ready" and any(str(m.get("id", "")).startswith("echo_vision_1") for m in self.models)

    def speech_pct(self) -> int | None:
        """How far the download is while the speech model is part of it, else None."""
        if self.state["phase"] != "downloading" or not any(m.get("id") == "parakeet_stt" for m in self.models):
            return None
        return self.message()["pct"] or 0

    # ---- downloads -------------------------------------------------------
    def start_downloads(self) -> None:
        if not self.models:
            return
        threading.Thread(target=self._download_all, name="echo-first-run", daemon=True).start()

    def set_quality(self, quality: str) -> bool:
        """The user picked Best or Light while the download runs: go on with that one."""
        if quality not in ("best", "light") or not self.state["choose"]:
            return False
        if quality != self.state["quality"]:
            self.state["quality"] = quality
            self.cancel.set()
        QUALITY_FILE.parent.mkdir(parents=True, exist_ok=True)
        QUALITY_FILE.write_text(quality, encoding="utf-8")
        if self.state["phase"] == "error":  # it had given up (no space for Best, say): try again
            self.state.update(phase="downloading", error="")
            self.start_downloads()
        return True

    def _download_all(self) -> None:
        fails, got = 0, 0
        while True:  # a dropped connection goes on from where it was
            try:
                self._download_once()
                return
            except Exception as exc:  # noqa: BLE001
                if self.cancel.is_set():
                    continue  # the other model was picked
                log.warning("first run: download stopped: %s", exc)
                if self.state["done"] > got:  # it got further than last time: a bad line, not a dead one
                    fails, got = 0, self.state["done"]
                fails += 1
                full = getattr(exc, "errno", None) == 28
                if full or "disk" in str(exc) or fails == 6:
                    self.state.update(phase="error", error="the disk is full" if full else str(exc)[:200])
                    return
                self.cancel.wait(5 * fails)

    def _download_once(self) -> None:
        base = 0
        self.cancel.clear()
        quality = self.state["quality"] or None
        self.models = _models_needed(self.setup, self.install_dir, quality)
        for m in self.models:  # the half-downloaded other model is no use any more
            if m.get("tier"):
                for old in (APP_ROOT / m["dest_rel"]).parent.glob("*.gguf.part"):
                    if old.name != Path(m["dest_rel"]).name + ".part" and "mmproj" not in old.name:
                        old.unlink(missing_ok=True)
        size_of = lambda m: int(m.get("bytes") or int(m.get("approx_mb", 0)) * 1024 * 1024)
        total = sum(map(size_of, self.models)) or 1
        have = sum(p.stat().st_size for m in self.models
                   if (p := APP_ROOT / (m["dest_rel"] + ".part")).is_file())
        free = self.setup.check_free_disk_gb(APP_ROOT)
        need = (total - have) / 1024 ** 3 + 1
        if free < need:
            raise RuntimeError(f"not enough disk space: Echo needs {need:.0f} GB, {free:.0f} GB are free")
        for m in self.models:
            self.state["name"] = m["name"].split(" (")[0]

            def prog(done, size, _base=base):
                self.state["done"] = _base + done
                self.state["total"] = max(total, _base + size)

            dest = APP_ROOT / m["dest_rel"]
            self.setup.download_resumable(m["url"], dest, on_progress=prog, cancel_event=self.cancel,
                                          size=m.get("bytes"), sha256=m.get("sha256"))
            base += dest.stat().st_size
        if self.cancel.is_set():
            raise RuntimeError("the other model was picked")
        self.models = []
        self.state.update(phase="ready", done=self.state["total"], choose=False)
        log.info("first run: models downloaded")
        self.on_models_ready()
        self._cuda()  # used from the next start on

    def _cuda(self) -> None:
        """Faster llama.cpp for NVIDIA cards. Best effort: without it Echo runs on Vulkan."""
        try:
            if not self.setup.detect_nvidia():
                return
            self.state["name"] = "CUDA for your NVIDIA card"
            manifest = self.setup.load_manifest(self.install_dir / "models.json")
            if self.setup.install_cuda_build(manifest, APP_ROOT):
                log.info("first run: CUDA build installed")
        except Exception as exc:  # noqa: BLE001
            log.warning("first run: no CUDA build (%s); Echo uses Vulkan", exc)

    # ---- window ----------------------------------------------------------
    def saved_names(self) -> list[str]:
        try:
            from freefall_service import user_env
            env = user_env()
            return [n for n in KEY_NAMES if env.get(n)]
        except Exception:
            return []

    def save_key(self, key: str, name: str = "ANTHROPIC_API_KEY") -> bool:
        if name not in KEY_NAMES or self.keys is None:
            return False
        if key == "":  # remove
            with self.lock:
                cur = self.keys.load_keys() or {}
                cur.pop(name, None)
                self.keys.save_keys(cur)
            self.on_key_saved()
            return True
        if not (10 <= len(key) <= 300 and key.isascii() and " " not in key):
            return False
        if name == "ANTHROPIC_API_KEY" and not key.startswith("sk-ant-"):
            return False
        with self.lock:
            cur = self.keys.load_keys() or {}
            cur[name] = key
            self.keys.save_keys(cur)
        if name == "ANTHROPIC_API_KEY":
            self.state["key"] = True
        log.info("first run: key saved (DPAPI)")
        self.on_key_saved()
        return True
