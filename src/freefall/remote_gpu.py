"""Remote GPU cloud & open-weight/abliterated VLM endpoint helpers.

Lets this PC (Intel i5-7500 / HD 630) stay lightweight while pointing Echo's
vision grounder or planner at a faster GPU running on Modal, RunPod, Vast.ai,
or a second PC connected privately over Tailscale or an SSH tunnel.

Does NOT rent GPUs, spend credits, or modify Tailscale configuration.
"""

from __future__ import annotations

import ipaddress
import json
import urllib.request
from dataclasses import dataclass
from urllib.parse import urlsplit

TAILNET_V4 = ipaddress.ip_network("100.64.0.0/10")


@dataclass(frozen=True)
class GpuPreset:
    id: str
    label: str
    command: str
    notes: str


RECIPES: tuple[GpuPreset, ...] = (
    GpuPreset(
        id="echo_vision_q8",
        label="Echo Vision 1 (Q8_0, Best)",
        command="llama-server -m Echo-Vision-1-Q8_0.gguf --mmproj mmproj-F16.gguf -c 4096 --host 0.0.0.0 --port 8081",
        notes="12+ GB VRAM (RunPod/Vast/Modal GPU). Bind to Tailscale IP or tunnel over SSH instead of exposing publicly.",
    ),
    GpuPreset(
        id="ui_tars",
        label="UI-TARS-1.5 (Open GUI Agent)",
        command="llama-server -m UI-TARS-1.5-7B-Q8_0.gguf --mmproj mmproj-UI-TARS-F16.gguf -c 8192 --host 0.0.0.0 --port 8081",
        notes="Strong open-weight GUI grounding alternative. Expose privately via Tailscale.",
    ),
    GpuPreset(
        id="abliterated_vlm",
        label="Open-Weight / Abliterated VLM",
        command="llama-server -m <your-abliterated-vlm>.gguf --mmproj <mmproj-f16>.gguf -c 8192 --host 0.0.0.0 --port 8081",
        notes="Removes model-level refusals. Echo's code gates (gate.py + outside.py) stay ON to block untrusted web/email prompt injections.",
    ),
)


def is_private_host(host: str) -> bool:
    h = (host or "").strip().lower().strip("[]")
    if h in ("localhost", "127.0.0.1", "::1") or h.endswith(".ts.net"):
        return True
    try:
        ip = ipaddress.ip_address(h)
        return ip.is_loopback or (isinstance(ip, ipaddress.IPv4Address) and ip in TAILNET_V4)
    except ValueError:
        return False


def validate_endpoint(url: str) -> tuple[bool, str]:
    raw = (url or "").strip()
    if not raw:
        return False, "No remote GPU URL configured."
    try:
        u = urlsplit(raw)
    except ValueError:
        return False, "That doesn't look like a valid URL."
    if u.scheme not in ("http", "https") or not u.hostname:
        return False, "URL must start with http:// (local/Tailscale) or https://."
    if u.scheme == "http" and not is_private_host(u.hostname):
        return False, "Plain http:// is only allowed on localhost or a private Tailscale address (100.64.0.0/10 / .ts.net). Use https:// otherwise."
    return True, "OK"


def config_snippet(url: str, model: str = "local") -> str:
    clean = url.rstrip("/")
    if not clean.endswith("/v1"):
        clean += "/v1"
    return (
        f'grounder = "owl:{clean}"\n'
        f'operator = "owl:{clean}"\n'
        f'# Optional planner via OpenAI-compatible server:\n'
        f'# provider = "llamacpp:{model}"\n'
        f'# [base_urls]\n'
        f'# llamacpp = "{clean}"\n'
    )


def probe_endpoint(url: str, *, timeout_s: float = 2.5) -> tuple[bool, str, list[str]]:
    ok, why = validate_endpoint(url)
    if not ok:
        return False, why, []
    base = url.rstrip("/")
    if not base.endswith("/v1"):
        base += "/v1"
    try:
        req = urllib.request.Request(f"{base}/models", headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            data = json.loads(resp.read(65536))
    except Exception as exc:  # noqa: BLE001
        return False, f"Unreachable ({type(exc).__name__}).", []
    items = data.get("data") if isinstance(data, dict) else []
    models = [str(m.get("id")) for m in items if isinstance(m, dict) and m.get("id")][:10]
    return True, f"Connected ({len(models)} model{'s' if len(models) != 1 else ''})", models
