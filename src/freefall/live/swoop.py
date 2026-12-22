"""Echo: click grounding with our own trained models on a local llama.cpp server.

Two kinds, chosen by the grounder spec:

- "swoop:http://127.0.0.1:8091" — Swooplet-Omni-2B (and our Kaggle-trained
  versions): its own raw prompt, `click XXX YYY` on a 0-999 grid, and a second
  look at a close-up around the first answer (the author's from_screen()).
- "minicpm:http://127.0.0.1:8092/v1" — MiniCPM-o 4.5 with our click LoRA,
  turned on for this request only ("lora" scale 1). Other requests send
  no "lora" field, so they keep the original model.
"""

from __future__ import annotations

import base64
import math
import os
import re
from io import BytesIO

import httpx
from PIL import Image

from ..types import Frame
from . import grammars, owl
from .crop import close_up, pixel

HEAD = "<|im_start|>system\nYou control the computer. Answer only with actions.<|im_end|>\n<|im_start|>user\n"
SAID, ANSWER = "The person said:", "<|im_end|>\n<|im_start|>assistant\n<think></think>"
SWOOP_ANSWER = re.compile(r"(?:(?:click|double|right|show) )?([0-9]{3}) ([0-9]{3})")
MINICPM_PROMPT = "Click point for: {t}"  # the training prompt (minicpm_train.py)
MINICPM_WIDTH = 1280


def shrink(im: Image.Image, blocks: int, grow: float = 1.0) -> bytes:
    """To at most `blocks` squares of 32x32 pixels (the author's own sizing)."""
    w, h = im.size
    s = min(grow, math.sqrt(blocks * 1024 / (w * h)))
    W, H = max(2, round(w * s / 32)), max(2, round(h * s / 32))
    while W * H > blocks:
        W, H = (W - 1, H) if W / H > w / h else (W, H - 1)
    while W * H < 64:
        W, H = W + 1, H + 1
    out = BytesIO()
    im.resize((W * 32, H * 32), Image.Resampling.LANCZOS).save(out, "PNG", compress_level=1)
    return out.getvalue()


def words_for(target: str) -> str:
    t = target.strip().rstrip(".")
    return t if re.match(r"(?i)(click|double|right|press|open|select)\b", t) else f"click the {t}"


async def _marker(client: httpx.AsyncClient) -> str:
    try:
        r = await client.get("/props")
        return r.json().get("media_marker") or "<__media__>"
    except Exception:
        return "<__media__>"


async def swoop_look(client, marker: str, im: Image.Image, words: str, blocks: int, grow: float = 1.0):
    prompt = HEAD + marker + "\n" + SAID + " " + words + ANSWER + "click "
    body = {
        "prompt": {"prompt_string": prompt, "multimodal_data": [base64.b64encode(shrink(im, blocks, grow)).decode()]},
        "temperature": 0, "n_predict": 16, "cache_prompt": True, "grammar": grammars.GROUND,
    }
    r = await client.post("/completion", json=body)
    r.raise_for_status()
    m = SWOOP_ANSWER.fullmatch(r.json().get("content", "").strip())
    return m and ((int(m[1]) + 0.5) / 1000, (int(m[2]) + 0.5) / 1000)


async def swoop_locate(client: httpx.AsyncClient, frame: Frame, target: str, *, zoom: bool = True, capture_crop=None):
    with Image.open(BytesIO(frame.jpeg)) as im:
        full = im.convert("RGB")
    w, h = full.size
    words = words_for(target)
    marker = await _marker(client)
    p = await swoop_look(client, marker, full, words, 600)
    if not p:
        return None
    if zoom:
        cw, ch = int(0.3 * w), int(0.3 * h)
        x0 = int(min(max(0, p[0] * w - cw / 2), w - cw))
        y0 = int(min(max(0, p[1] * h - ch / 2), h - ch))
        crop = await close_up(frame, full, (x0, y0, cw, ch), capture_crop)
        q = await swoop_look(client, marker, crop.image, words, 200, 1.6)
        if q:
            p = crop.project(*q)
    return (min(frame.width - 1, round(p[0] * frame.width)), min(frame.height - 1, round(p[1] * frame.height)))


def encode_bin(value: float) -> str:
    """Training labels for a normalized coordinate, with the far edge in the last bin."""
    return f"{min(999, max(0, math.floor(value * 1000))):03d}"


def minicpm_image(full, *, detail=False):
    w, h = full.size
    if w > MINICPM_WIDTH:
        full = full.resize((MINICPM_WIDTH, max(1, round(h * MINICPM_WIDTH / w))), Image.Resampling.LANCZOS)
    buf = BytesIO()
    if detail:
        full.save(buf, "JPEG", quality=95, subsampling=0)
    else:
        full.save(buf, "JPEG", quality=90)
    url = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
    return {"type": "image_url", "image_url": {"url": url}}


_SERVER_HAS_LORA: dict[str, bool] = {}


async def _has_lora(client: httpx.AsyncClient) -> bool:
    import os
    if os.environ.get("ECHO_MERGED_MODEL") == "1":
        return False
    key = str(getattr(client, "base_url", ""))
    if key in _SERVER_HAS_LORA:
        return _SERVER_HAS_LORA[key]
    try:
        r = await client.get("/lora-adapters")
        if r.status_code == 200:
            adapters = r.json()
            has = isinstance(adapters, list) and len(adapters) > 0
            if has:  # a "no" is asked again: the server can be swapped for one with the LoRA
                _SERVER_HAS_LORA[key] = has
            return has
    except Exception:
        pass
    return True


def minicpm_request(images, prompt, grammar, tokens, *, scores=False, use_lora=True, slot=1):
    return {
        "messages": [{"role": "user", "content": [*images, {"type": "text", "text": prompt}]}],
        "max_tokens": tokens, "temperature": 0, "cache_prompt": True, "grammar": grammar,
        # Echo: slot 0 keeps the whole screen (the prewarm and the click it is for must
        # share a slot, or the click reads the image again: ~1.2 s, not ~0.2 s), slot 1
        # takes zoom crops and checks, slot 2 the live stream (omnistream.STREAM_SLOT).
        **({"id_slot": slot} if os.environ.get("ECHO_STREAM_URL") else {}),
        "chat_template_kwargs": {"enable_thinking": False},
        **({"lora": [{"id": 0, "scale": 1.0}]} if use_lora else {}),
        **({"logprobs": True} if scores else {}),
    }


def minicpm_body(full, target, *, scores=False, detail=False, use_lora=True):
    prompt = MINICPM_PROMPT.format(t=target.strip().rstrip("."))
    return minicpm_request([minicpm_image(full, detail=detail)], prompt, grammars.GROUND, 12, scores=scores, use_lora=use_lora,
                           slot=1 if detail else 0)


def digit_confidence(choice):
    """Weakest coordinate token, ignoring digits in the target name and separators."""
    answer = choice["message"]["content"].rsplit(" | ", 1)[-1].strip()
    if not re.fullmatch(r"[0-9]{3} [0-9]{3}(?: to [0-9]{3} [0-9]{3})?", answer):
        return None
    expected = re.sub("[^0-9]", "", answer)
    scores = []
    digits = ""
    for entry in reversed((choice.get("logprobs") or {}).get("content") or []):
        token = re.sub(r"[^0-9]", "", entry.get("token", ""))
        if token:
            lp = entry.get("logprob")
            if not isinstance(lp, (float, int)) or not lp <= 0:
                return None
            scores.append(lp)
            digits = token + digits
            if len(digits) >= len(expected):
                return math.exp(min(scores)) if digits == expected else None
    return None


async def minicpm_look(client, body, observe=None):
    r = await client.post("/chat/completions", json=body)
    r.raise_for_status()
    data = r.json()
    if observe:
        observe(data)
    choice = data["choices"][0]
    m = re.fullmatch(r"\s*([0-9]{1,3})\s+([0-9]{1,3})\s*", choice["message"].get("content") or "")
    if not m:
        return None, None
    return tuple((int(n) + 0.5) / 1000 for n in m.groups()), digit_confidence(choice)


async def minicpm_locate(client: httpx.AsyncClient, frame: Frame, target: str, *,
                         zoom=True, confidence=0.85, capture_crop=None, observe=None):
    with Image.open(BytesIO(frame.jpeg)) as im:
        full = im.convert("RGB")
    use_lora = await _has_lora(client)
    p, score = await minicpm_look(client, minicpm_body(full, target, scores=zoom, use_lora=use_lora), observe)
    if not p:
        return None
    if zoom:
        w, h = full.size
        x, y = p[0] * w, p[1] * h
        mode = owl._should_zoom(target, x, y, w, h)
        if not mode and score is not None and score < confidence and (w > owl.CROP[0] or h > owl.CROP[1]):
            mode = "default"
        if mode:
            crop = await close_up(frame, full, owl._crop_rect(x, y, w, h, mode), capture_crop)
            q, _ = await minicpm_look(client, minicpm_body(crop.image, target, detail=True, use_lora=use_lora))
            if q:
                p = crop.project(*q)
    return pixel(frame, p)
