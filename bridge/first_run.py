"""First run, without a setup wizard: Echo downloads its models by itself and asks for the AI key only
when it is needed, in one small Echo-styled window (an Edge app window on a private localhost page).

- models: Echo Vision 1 (Q8 on GPUs with 12 GB+, Q4 below) + its vision encoder + the Kokoro voice,
  listed in installer/models.json, downloaded with resume in the background on first start.
- key: typed into that window, sent to this process over 127.0.0.1 with a random per-run path token,
  saved with Windows DPAPI (installer/echo_keys.py). Never logged, never put in a URL.
"""
from __future__ import annotations

import importlib.util
import json
import logging
import os
import secrets
import shutil
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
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


def _models_needed(setup, install_dir: Path) -> list[dict]:
    manifest = setup.load_manifest(install_dir / "models.json")
    out = []
    try:  # a model Echo already uses (any location local_model finds) counts as present
        import local_model as lm
        have_vision = lm.MODEL.is_file() and lm.MMPROJ.is_file() and "echo-vision-1" in lm.MODEL.name
    except Exception:
        have_vision = False
    for m in setup.select_models_for_hardware(manifest):
        # Integrated GPUs already omit Echo Vision 1 in select_models_for_hardware.
        if have_vision and str(m.get("id", "")).startswith("echo_vision_1"):
            continue
        if not m.get("url") or m.get("installer_hook") or m.get("placeholder"):
            continue
        if not (APP_ROOT / m["dest_rel"]).is_file():
            out.append(m)
    return out


KEY_NAMES = ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "DEEPSEEK_API_KEY")


def has_key() -> bool:
    try:
        from freefall_service import user_env
        return bool(user_env().get("ANTHROPIC_API_KEY"))
    except Exception:
        return bool(os.environ.get("ANTHROPIC_API_KEY"))


LOGO = APP_ROOT / "app" / "echo-512.png"


def _edge() -> str | None:
    for p in (shutil.which("msedge"),
              r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
              r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"):
        if p and Path(p).is_file():
            return p
    return None


class FirstRun:
    def __init__(self, on_models_ready: Callable[[], None], on_key_saved: Callable[[], None],
                 get_model: Callable[[], str] = lambda: "haiku", set_model: Callable[[str], bool] = lambda m: False):
        self.get_model, self.set_model = get_model, set_model
        self.setup, self.install_dir = _load("echo_setup_wizard")
        self.keys, _ = _load("echo_keys")
        self.on_models_ready = on_models_ready
        self.on_key_saved = on_key_saved
        self.state = {"phase": "checking", "name": "", "done": 0, "total": 0, "error": "", "key": has_key()}
        self.token = secrets.token_urlsafe(24)
        self.server: ThreadingHTTPServer | None = None
        self.lock = threading.Lock()
        self.models: list[dict] = []
        if self.setup is not None:
            try:
                self.models = _models_needed(self.setup, self.install_dir)
            except Exception as exc:  # noqa: BLE001
                log.warning("first run: could not read the model list: %s", exc)
        self.state["phase"] = "downloading" if self.models else "ready"

    @property
    def needed(self) -> bool:
        return bool(self.models) or not self.state["key"]

    # ---- downloads -------------------------------------------------------
    def start_downloads(self) -> None:
        if not self.models:
            return
        threading.Thread(target=self._download_all, name="echo-first-run", daemon=True).start()

    def _download_all(self) -> None:
        total = sum(int(m.get("approx_mb", 0)) * 1024 * 1024 for m in self.models) or 1
        base = 0
        try:
            for m in self.models:
                self.state["name"] = m["name"].split(" (")[0]

                def prog(done, size, _base=base):
                    self.state["done"] = _base + done
                    self.state["total"] = max(total, _base + size)

                dest = APP_ROOT / m["dest_rel"]
                self.setup.download_resumable(m["url"], dest, on_progress=prog)
                base += dest.stat().st_size
            self.state.update(phase="ready", done=self.state["total"])
            log.info("first run: models downloaded")
            self.on_models_ready()
        except Exception as exc:  # noqa: BLE001
            self.state.update(phase="error", error=str(exc)[:200])
            log.warning("first run: download stopped: %s", exc)

    # ---- window ----------------------------------------------------------
    def serve(self) -> int:
        if self.server is not None:
            return self.server.server_address[1]
        fr = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):  # no request logs (never the key)
                pass

            def _ok(self, body: bytes, ctype: str):
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                path = self.path.split("?", 1)[0]
                if path == f"/{fr.token}/":
                    self._ok(PAGE.encode("utf-8"), "text/html; charset=utf-8")
                elif path == f"/{fr.token}/state":
                    self._ok(json.dumps({**fr.state, "saved": fr.saved_names(), "model": fr.get_model()}).encode(),
                             "application/json")
                elif path == f"/{fr.token}/logo.png" and LOGO.is_file():
                    self._ok(LOGO.read_bytes(), "image/png")
                else:
                    self.send_error(404)

            def do_POST(self):
                if self.headers.get("Content-Type") != "application/json" or \
                        self.path not in (f"/{fr.token}/key", f"/{fr.token}/model"):
                    self.send_error(404)
                    return
                n = min(int(self.headers.get("Content-Length") or 0), 4096)
                if self.path.endswith("/model"):
                    try:
                        ok = fr.set_model(str(json.loads(self.rfile.read(n)).get("model", "")))
                    except Exception:
                        ok = False
                    self._ok(json.dumps({"ok": ok}).encode(), "application/json")
                    return
                try:
                    body = json.loads(self.rfile.read(n))
                    key = str(body.get("key", "")).strip()
                    name = str(body.get("name", "ANTHROPIC_API_KEY"))
                except Exception:
                    key, name = "", ""
                ok = fr.save_key(key, name)
                self._ok(json.dumps({"ok": ok, "key": fr.state["key"]}).encode(), "application/json")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, name="echo-first-run-http", daemon=True).start()
        return self.server.server_address[1]

    def open_window(self, settings: bool = False) -> None:
        port = self.serve()
        url = f"http://127.0.0.1:{port}/{self.token}/" + ("?settings=1" if settings else "")
        edge = _edge()
        if edge:
            # Its own small profile, so Edge keeps this window's size instead of the browser's.
            prof = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Echo" / "window"
            w, h = (400, 510) if settings else (420, 560)
            subprocess.Popen([edge, f"--app={url}", f"--window-size={w},{h}", f"--user-data-dir={prof}",
                              "--no-first-run", "--no-default-browser-check", "--disable-features=msEdgeSidebar"],
                             creationflags=0x08000000)
        else:
            os.startfile(url)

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

    def close(self) -> None:
        if self.server is not None:
            self.server.shutdown()


PAGE = r"""<!doctype html><html><head><meta charset="utf-8"><title>Echo</title>
<style>
:root{--peach:#FFB088;--pink:#EB6EA3;--purple:#9D6BE0}
*{box-sizing:border-box;margin:0}
html,body{height:100%}
body{font-family:"Segoe UI Variable Text","Segoe UI",system-ui,sans-serif;color:#fff;overflow:hidden;user-select:none;
 background:radial-gradient(110% 70% at 50% 0%,#33203f 0%,#17121f 55%,#0e0c13 100%);display:flex;flex-direction:column;
 align-items:center;padding:26px 22px 18px}
.logo{width:92px;height:92px;filter:drop-shadow(0 0 26px rgba(235,110,163,.45));animation:b 5s ease-in-out infinite}
@keyframes b{0%,100%{transform:scale(1)}50%{transform:scale(1.05)}}
h1{font-size:22px;font-weight:600;margin-top:14px}
.sub{color:#b3abc1;font-size:13px;margin-top:5px;text-align:center;line-height:1.4}
.card{width:100%;margin-top:18px;background:rgba(255,255,255,.05);border:1px solid rgba(255,255,255,.08);border-radius:14px;padding:14px}
.row{display:flex;justify-content:space-between;font-size:12.5px;color:#cfc8da}
.bar{height:6px;border-radius:6px;background:rgba(255,255,255,.08);margin-top:9px;overflow:hidden}
.fill{height:100%;width:0;border-radius:6px;background:linear-gradient(90deg,var(--peach),var(--pink),var(--purple));transition:width .6s}
label{font-size:12px;color:#a9a1b8;display:block;margin:0 0 6px}
.in{display:flex;gap:7px}
select,input{background:rgba(0,0,0,.35);border:1px solid rgba(255,255,255,.12);border-radius:10px;color:#fff;
 padding:9px 10px;font:13px "Segoe UI",sans-serif;outline:none}
select{width:100%;appearance:none;cursor:pointer;background-image:linear-gradient(45deg,transparent 50%,#bbb 50%),linear-gradient(135deg,#bbb 50%,transparent 50%);
 background-position:calc(100% - 15px) 52%,calc(100% - 10px) 52%;background-size:5px 5px;background-repeat:no-repeat}
option{background:#1d1726}
input{flex:1;min-width:0}
select:focus,input:focus{border-color:var(--pink)}
button{border:0;border-radius:10px;padding:0 15px;font:600 13px "Segoe UI",sans-serif;color:#fff;cursor:pointer;
 background:linear-gradient(135deg,var(--peach),var(--pink) 55%,var(--purple))}
.gap{height:12px}
.hint{font-size:11.5px;color:#958da3;margin-top:8px;line-height:1.4}
a{color:#f3a3c7;text-decoration:none}
.ok{color:#9fe3b8}
</style></head><body>
<img class="logo" src="logo.png" alt="">
<h1 id="t">Getting Echo ready</h1>
<p class="sub" id="s">Downloading Echo's own vision model so it can see your screen.</p>
<div class="card" id="dl"><div class="row"><span id="n">Echo Vision 1</span><span id="p">0%</span></div>
<div class="bar"><div class="fill" id="f"></div></div><div class="hint" id="g"></div></div>
<div class="card" id="kc">
 <div id="plw"><label for="pl">Planner (the AI that decides each step)</label>
 <select id="pl"><option value="haiku">Claude Haiku 5.5 (Anthropic)</option><option value="luna">GPT-6 Luna (OpenAI)</option>
 <option value="deepseek">DeepSeek Flash</option></select><div class="gap"></div></div>
 <label for="pv">API key</label>
 <select id="pv"><option value="ANTHROPIC_API_KEY">Anthropic</option><option value="OPENAI_API_KEY">OpenAI</option>
 <option value="DEEPSEEK_API_KEY">DeepSeek</option><option value="GEMINI_API_KEY">Gemini</option></select>
 <div class="gap"></div>
 <div class="in"><input id="k" type="password" placeholder="Paste the key" autocomplete="off" spellcheck="false"><button id="b">Save</button></div>
 <div class="hint" id="kh">Stored encrypted on this PC only.</div></div>
<script>
const base=location.pathname;const settings=location.search.includes('settings');const $=i=>document.getElementById(i);
const gb=b=>(b/1073741824).toFixed(1);
const names={ANTHROPIC_API_KEY:'Anthropic',OPENAI_API_KEY:'OpenAI',DEEPSEEK_API_KEY:'DeepSeek',GEMINI_API_KEY:'Gemini'};
const ph={ANTHROPIC_API_KEY:'sk-ant-…',OPENAI_API_KEY:'sk-…',DEEPSEEK_API_KEY:'sk-…',GEMINI_API_KEY:'AIza…'};
const need={haiku:'ANTHROPIC_API_KEY',luna:'OPENAI_API_KEY',deepseek:'DEEPSEEK_API_KEY'};
const links={ANTHROPIC_API_KEY:'https://console.anthropic.com/settings/keys',OPENAI_API_KEY:'https://platform.openai.com/api-keys',
 DEEPSEEK_API_KEY:'https://platform.deepseek.com/api_keys',GEMINI_API_KEY:'https://aistudio.google.com/apikey'};
let S={saved:[]},first=true;
try{if(settings)document.title="Echo settings";window.resizeTo(settings?400:420,settings?510:560)}catch(e){}
function paint(){const pv=$('pv');for(const o of pv.options)o.textContent=names[o.value]+(S.saved.includes(o.value)?'  ✓ saved':'');
 $('k').placeholder=S.saved.includes(pv.value)?'Paste a new key to replace it':ph[pv.value];
 $('kh').innerHTML='Stored encrypted on this PC only. <a href="'+links[pv.value]+'" target="_blank">Get a key</a>';}
async function tick(){try{S=await (await fetch(base+'state',{cache:'no-store'})).json();
 const pct=S.total?Math.min(100,Math.floor(S.done*100/S.total)):0;
 if(first){first=false;$('pl').value=S.model;if(!settings)$('plw').style.display='none';}
 if(S.phase==='downloading'){$('n').textContent=S.name||'Echo Vision 1';$('p').textContent=pct+'%';$('f').style.width=pct+'%';
  $('g').textContent=gb(S.done)+' of '+gb(S.total)+' GB · you can close this, it keeps going';}
 else $('dl').style.display='none';
 if(S.phase==='error'){$('dl').style.display='block';$('g').textContent='Paused: '+S.error+' · it resumes next time Echo starts';}
 if(settings){$('t').textContent='Settings';$('s').textContent='Choose the planner and add your keys.';}
 else if(S.key){$('kc').style.display='none';
  if(S.phase==='ready'){$('t').textContent="You're all set";$('s').textContent='Click the cloud at the top of your screen or press Ctrl+Alt+Space, and say what you need.';}}
 else if(S.phase==='ready'){$('t').textContent='One last thing';$('s').textContent='Add an Anthropic key so Echo can plan what to do.';}
 if(document.activeElement!==$('pv'))paint();
}catch(e){} setTimeout(tick,900)}
tick();
$('pv').onchange=paint;
$('pl').onchange=async()=>{const r=await (await fetch(base+'model',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({model:$('pl').value})})).json();
 const k=need[$('pl').value];if(!S.saved.includes(k)){$('pv').value=k;paint();$('kh').textContent=names[k]+' needs a key: paste it here.';}
 else $('kh').innerHTML=r.ok?'<span class="ok">Planner switched.</span>':'Stop the task first, then switch.';};
$('b').onclick=async()=>{const k=$('k').value.trim(),n=$('pv').value;
 const r=await (await fetch(base+'key',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name:n,key:k})})).json();
 $('k').value='';$('kh').innerHTML=r.ok?(k?'<span class="ok">Saved.</span>':'Removed.'):"That doesn't look like a "+names[n]+' key.';setTimeout(tick,100);};
$('k').addEventListener('keydown',e=>{if(e.key==='Enter')$('b').click()});
</script></body></html>"""
