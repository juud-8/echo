"""SubQ (api.subq.ai, OpenAI Chat Completions format), streamed.

`subq:subq-savant-1.5` reads images and always reasons before it answers:
temperature must be 1, and its reasoning counts against max_tokens, so the
budget is raised and effort set low (measured 2026-12-21: ~1 s median per
planner step, occasional 8-16 s steps)."""

from __future__ import annotations

import os
from typing import Sequence

from .base import Frame, Message, ProviderError
from .openai_compatible import OpenAICompatibleProvider


class SubQProvider(OpenAICompatibleProvider):
    vendor = "subq"

    def headers(self) -> dict[str, str]:
        if not self._key:
            raise ProviderError("no SubQ API key (set SUBQ_API_KEY)")
        return super().headers()

    def payload(self, messages: list[Message], images: Sequence[Frame], max_tokens: int) -> dict:
        p = super().payload(messages, images, max_tokens + 4000)
        p["temperature"] = 1
        p["reasoning_effort"] = os.environ.get("ECHO_SUBQ_EFFORT", "low")
        return p


def create(model: str, config) -> SubQProvider:
    return SubQProvider(model, config.api_key("subq"), config.base_url("subq"))
