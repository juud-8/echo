"""Anthropic Messages API (streaming SSE) over httpx."""

from __future__ import annotations

import os
import re
from typing import AsyncIterator, Sequence

from ._http import sse_json
from .base import Frame, Message, ModelRefused, ProviderError, StreamTiming, ToolSpec

API_VERSION = "2023-06-01"
# Claude's thinking counts against max_tokens, which here means the answer alone: a model that
# may think gets this much room on top (as in gemini.py; unused room costs nothing).
THINKING_HEADROOM = 2048


def build_payload(
    model: str,
    messages: list[Message],
    images: Sequence[Frame],
    max_tokens: int,
    *,
    thinking: str | None = None,
) -> dict:
    system = "\n\n".join(m.content for m in messages if m.role == "system")
    convo: list[dict] = []
    for m in messages:
        if m.role == "system":
            continue
        convo.append({"role": m.role, "content": [{"type": "text", "text": m.content}]})
    if images:
        if not convo or convo[-1]["role"] != "user":
            convo.append({"role": "user", "content": []})
        blocks = [
            {"type": "image", "source": {"type": "base64", "media_type": f.mime, "data": f.b64()}} for f in images
        ]
        # Images before the text of the last user turn, as Anthropic recommends.
        convo[-1]["content"] = blocks + convo[-1]["content"]
    payload = {"model": model, "max_tokens": max_tokens, "messages": convo, "stream": True}
    if system:
        # Echo: the planner's instructions are the same every turn; cached,
        # each turn reads them faster and at a tenth of the price.
        payload["system"] = [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]
    payload.update(thinking_options(model, mode_override=thinking))
    if payload.get("thinking", {}).get("type") != "disabled":
        payload["max_tokens"] += THINKING_HEADROOM
    return payload


def thinking_options(model: str, *, mode_override: str | None = None) -> dict:
    """Echo: Claude Haiku 5.5 thinks before every answer unless told not to,
    which costs the planner 0.5-1 s a turn. FREEFALL_ANTHROPIC_THINKING:
    "low" (default: measured on Windows, thinking off pressed the wrong
    buttons and looped), "off", "medium"/"high", or "model" (its own default).
    Sonnet and Opus from 5.5 on always think and answer "disabled" with an error 400: they get their lowest effort."""
    always = re.match(r"claude-(?:sonnet|opus)-5-[5-9]", model) is not None
    if not always and not model.startswith("claude-haiku-5"):
        return {}
    raw = (
        mode_override
        if mode_override is not None
        else (os.environ.get("FREEFALL_ANTHROPIC_THINKING") or os.environ.get("ECHO_PLAN_THINKING") or "low")
    )
    mode = raw.strip().lower()
    if mode in ("off", "adaptive_fast"):
        if always:
            return {"thinking": {"type": "adaptive"}, "output_config": {"effort": "low"}}
        return {"thinking": {"type": "disabled"}}
    if mode in ("low", "medium", "high"):
        return {"thinking": {"type": "adaptive"}, "output_config": {"effort": mode}}
    return {}


class AnthropicProvider:
    supports_images = True
    supports_audio_in = False

    def __init__(self, model: str, api_key: str | None, base_url: str):
        self.model = model
        self.name = f"anthropic:{model}"
        self._key = api_key
        self.base_url = base_url
        self.timing = StreamTiming()

    async def stream(
        self,
        messages: list[Message],
        *,
        images: Sequence[Frame] = (),
        tools: Sequence[ToolSpec] = (),
        max_tokens: int = 800,
        thinking: str | None = None,
    ) -> AsyncIterator[str]:
        if not self._key:
            raise ProviderError("no Anthropic API key (set ANTHROPIC_API_KEY)")
        self.timing = StreamTiming()
        headers = {"x-api-key": self._key, "anthropic-version": API_VERSION, "content-type": "application/json"}
        payload = build_payload(self.model, messages, images, max_tokens, thinking=thinking)
        async for ev in sse_json(
            f"{self.base_url}/messages",
            headers=headers,
            payload=payload,
            timing=self.timing,
            base_url=self.base_url,
            model_spec=self.name,
        ):
            kind = ev.get("type")
            if kind == "content_block_delta":
                delta = ev.get("delta")
                if not isinstance(delta, dict):
                    raise ProviderError("Anthropic sent an invalid content block delta")
                if delta.get("type") != "text_delta":
                    continue
                text = delta.get("text")
                if not isinstance(text, str):
                    raise ProviderError("Anthropic sent an invalid content block delta")
                if text:
                    self.timing.mark_token()
                    yield text
            elif kind == "message_start":
                usage = ev.get("message", {}).get("usage", {})
                self.timing.input_tokens = usage.get("input_tokens")
                self.timing.cache_read_tokens = usage.get("cache_read_input_tokens")
                self.timing.cache_creation_tokens = usage.get("cache_creation_input_tokens")
            elif kind == "message_delta":
                self.timing.output_tokens = ev.get("usage", {}).get("output_tokens")
                delta = ev.get("delta") or {}
                stop = delta.get("stop_reason")
                if stop in ("max_tokens", "model_context_window_exceeded"):
                    self.timing.truncated = True
                elif stop == "refusal":
                    # HTTP 200 all the same. Text that came before it is
                    # incomplete and must not be acted on.
                    self.timing.mark_done()
                    raise ModelRefused("Claude", (delta.get("stop_details") or {}).get("category"))
            elif kind == "error":
                raise ProviderError(f"Anthropic error: {ev.get('error', {}).get('type', 'unknown')}")
            elif kind == "message_stop":
                self.timing.mark_done()
                return
        raise ProviderError("Anthropic stream ended before message_stop")


def create(model: str, config) -> AnthropicProvider:
    return AnthropicProvider(model, config.api_key("anthropic"), config.base_url("anthropic"))
