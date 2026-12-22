"""One Decisions request per shared observation."""

import os
from time import perf_counter

import httpx

from ..providers._http import client
from ..providers.openai_responses import image_part
from ..spending import decision
from .structured import answers, levels, validate


def question(q):
    item = {"name": q.name, "type": q.kind, "instructions": q.instructions}
    if q.kind == "choice":
        item["choices"] = [{"value": option} for option in q.options]
    elif q.kind == "score":
        item["levels"] = [{"label": str(i), "description": label} for i, label in enumerate(levels(q))]
    return item


class OpenAIDecisions:
    name = "openai:gpt-6-luna"

    def __init__(self, *, api_key=None, base_url="https://api.openai.com/v1"):
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")

    async def decide(self, questions, *, text="", images=(), state=None):
        if not questions:
            return []
        validate(questions)
        start = perf_counter()
        parts = [{"type": "input_text", "text": text}] if text else []
        if state is not None:
            parts.append({"type": "input_json", "data": state})
        parts.extend(image_part(frame) for frame in images)
        body = {
            "model": "gpt-6-luna",
            "input": [{"role": "user", "content": parts}],
            "questions": [question(q) for q in questions],
        }
        key = self.api_key or os.environ["OPENAI_API_KEY"]
        # Pooled per base URL: risk, step_done and replan questions reuse one
        # warm TLS connection instead of a fresh handshake per call.
        response = await client(self.base_url).post(
            f"{self.base_url}/decisions",
            json=body,
            headers={"Authorization": f"Bearer {key}"},
            timeout=httpx.Timeout(30.0, connect=10.0),
        )
        response.raise_for_status()
        reply = response.json()
        decision("openai:gpt-6-luna", reply, text + str(state or "") + str(body["questions"]), len(images))
        return answers(questions, reply["answers"], self.name, start)


async def _warm(self):
    """Echo: open the pooled TLS connection before the first question: a
    cold handshake added 0.5-1 s to the first risk check of each task."""
    try:
        key = self.api_key or os.environ.get("OPENAI_API_KEY", "")
        await client(self.base_url).get(
            f"{self.base_url}/models", headers={"Authorization": f"Bearer {key}"}, timeout=httpx.Timeout(5.0)
        )
    except Exception:
        pass


OpenAIDecisions.warm = _warm


def create(model, config):
    if model and model != "gpt-6-luna":
        raise ValueError("Decisions requires gpt-6-luna")
    return OpenAIDecisions(
        api_key=config.api_key("openai"),
        base_url=config.base_url("openai") or "https://api.openai.com/v1",
    )
