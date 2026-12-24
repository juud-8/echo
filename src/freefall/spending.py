"""Echo: what cloud models cost today, and the user's daily limit.

The brain writes one line for each paid call (time, model, tokens, dollars;
never what was asked) to spending-<day>.jsonl. The bridge reads it for the
activity list and writes limit.json. Both only where ECHO_ACTIVITY_DIR points,
so nothing is written when Freefall runs without Echo. Costs are estimates
from the providers' list prices (checked 2026-12-22), not their bill.
"""

from __future__ import annotations

import functools
import inspect
import json
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import modes
from .providers.base import ProviderError


@dataclass(frozen=True)
class Price:
    """Dollars per 1M tokens: new input, output, input read from and written to the cache."""

    new: float
    out: float
    cached: float
    written: float


def _claude(new: float, out: float, cached: float) -> Price:
    return Price(new, out, cached, new * 1.25)


PRICES: dict[str, Price] = {
    "anthropic:claude-haiku-5-5": _claude(0.10, 0.50, 0.01),
    "anthropic:claude-haiku-4-5": _claude(1, 5, 0.10),
    "anthropic:claude-sonnet-5-6": _claude(2, 10, 0.10),
    "anthropic:claude-sonnet-5-5": _claude(2, 10, 0.10),
    "anthropic:claude-opus-5-6": _claude(4, 20, 0.20),
    "anthropic:claude-opus-5-5": _claude(4, 20, 0.20),
    "anthropic:claude-fable-5-2": _claude(8, 40, 0.20),
    "openai:gpt-6-luna": Price(0.10, 0.50, 0.01, 0.125),
    "deepseek:deepseek-flash": Price(0.30, 1.20, 0.006, 0.30),
}
LONG_PROMPT = 100_000  # Haiku 5.5: five times the price for a longer prompt
DECISION = 0.10  # Decisions APIs, per 1M input tokens
# These run on this PC, or belong to a subscription.
FREE = {"ollama", "lmstudio", "vllm", "llamacpp", "fake", "chatgpt", "codex"}
CLOUD = {"chatgpt", "codex"}  # free here, but not on this PC
NAMES = {"claude": "anthropic", "google": "gemini", "openai-responses": "openai"}


class LimitReached(ProviderError):
    """The user's own daily limit. Its text is for them; trying again won't help."""


class PrivateMode(ProviderError):
    """The user wants nothing to leave this PC. Its text is for them; trying again won't help."""


def price(spec: str, prompt: int = 0, now: float | None = None) -> Price | None:
    """None: no known price. A free model has a price of 0."""
    vendor, _, model = spec.partition(":")
    vendor = NAMES.get(vendor, vendor)
    if vendor in FREE:
        return Price(0, 0, 0, 0)
    p, k = PRICES.get(f"{vendor}:{model}"), 1.0
    if p is None:
        from .live.base import PRICES as LIVE

        row = LIVE.get(model)
        return Price(row["in_image"], row["out_text"], row["in_image"], row["in_image"]) if row else None
    if model == "claude-haiku-5-5" and prompt > LONG_PROMPT:
        k = 5.0
    if vendor == "deepseek":  # half price outside these hours (UTC, Monday to Friday)
        t = time.gmtime(now)
        k = 1.0 if t.tm_wday < 5 and (1 <= t.tm_hour < 4 or 6 <= t.tm_hour < 10) else 0.5
    return Price(p.new * k, p.out * k, p.cached * k, p.written * k)


def cost(spec: str, tokens_in: int, tokens_out: int, cached: int = 0, written: int = 0, now: float | None = None) -> float | None:
    """`tokens_in` as the provider counts it: Claude leaves cached tokens out, the others include them."""
    if NAMES.get(v := spec.partition(":")[0], v) != "anthropic":
        tokens_in = max(0, tokens_in - cached)
    p = price(spec, tokens_in + cached + written, now)
    if p is None:
        return None
    return (tokens_in * p.new + tokens_out * p.out + cached * p.cached + written * p.written) / 1e6


# ---------------------------------------------------------------- the files

def folder() -> Path | None:
    d = os.environ.get("ECHO_ACTIVITY_DIR", "").strip()
    return Path(d) if d else None


def _file(d: Path, t: float) -> Path:
    return d / f"spending-{time.strftime('%Y-%m-%d', time.localtime(t))}.jsonl"


def record(spec: str, usd: float | None, **tokens: Any) -> None:
    d = folder()
    if d is None or usd == 0:
        return
    now = time.time()
    row = {"t": round(now, 3), "model": spec, "usd": None if usd is None else round(usd, 7), **tokens}
    if job := os.environ.get("ECHO_SPENDING_JOB", ""):  # a job in the background (background.py)
        row["job"] = job
    try:
        d.mkdir(parents=True, exist_ok=True)
        with open(_file(d, now), "a", encoding="utf-8") as f:
            f.write(json.dumps(row) + "\n")
    except OSError:
        pass


def spent(since: float | None = None, until: float | None = None, d: Path | None = None, job: str | None = None) -> tuple[float, int, int]:
    """(dollars, calls, calls without a known price) in that time; today when not given.
    `job`: only what this background job cost, or with "" only what ran on the screen."""
    usd, calls, unknown = 0.0, 0, 0
    for row in _rows(since, time.time() if until is None else until, d or folder(), job):
        calls += 1
        unknown += row["usd"] is None
        usd += row["usd"] or 0.0
    return usd, calls, unknown


def _rows(since: float | None, until: float, d: Path | None, job: str | None) -> list[dict]:
    out = []
    for path in sorted({_file(d, until), _file(d, until if since is None else since)}) if d else ():
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for ln in lines:
            try:
                row = json.loads(ln)
                if (since is not None and row["t"] + 0.001 < since) or row["t"] > until + 1 or job is not None and row.get("job", "") != job:
                    continue
                if row["usd"] is None or row["usd"] + 0.0 >= 0:
                    out.append(row)
            except (ValueError, KeyError, TypeError):
                continue
    return out


def models(since: float, until: float | None = None, d: Path | None = None, job: str | None = None) -> list[str]:
    """The planners that worked in that time, in the order they came in: ["Haiku 5.5", "Sonnet 5.6"]. `job` as in `spent`."""
    out: list[str] = []
    for row in _rows(since, time.time() if until is None else until, d or folder(), job):
        name = _called(str(row.get("model", "")))
        if name and "tokens_out" in row and name not in out:  # not the safety questions
            out.append(name)
    return out


def _called(spec: str) -> str:
    """"anthropic:claude-haiku-5-5" -> "Haiku 5.5"."""
    name = spec.partition(":")[2].rpartition("/")[2].removeprefix("claude-")
    name = re.sub(r"(?<=\d)-(?=\d)", ".", name).replace("-", " ")
    return " ".join(w.upper() if w == "gpt" else w[:1].upper() + w[1:] for w in name.split())


def limit(d: Path | None = None) -> float | None:
    """Dollars a day, or None: no limit. A file that can't be read is an error, not "no limit"."""
    d = d or folder()
    if d is None:
        return None
    try:
        usd = json.loads((d / "limit.json").read_text(encoding="utf-8"))["daily_usd"]
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError):
        raise LimitReached("I can't read your daily spending limit. Set it again: right-click the cloud, then Activity.") from None
    return float(usd) if usd else None


def set_limit(usd: float | None, d: Path) -> None:
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / "limit.json.tmp"
    tmp.write_text(json.dumps({"daily_usd": usd or None}), encoding="utf-8")
    os.replace(tmp, d / "limit.json")


def check(spec: str) -> None:
    """Raises when a call to this model has to wait for tomorrow."""
    top = limit()
    if top is None:
        return
    p = price(spec)
    if p is None:
        raise LimitReached(f"I don't know what {spec.partition(':')[2]} costs, so I can't keep to your daily limit. "
                           "Pick another planner, or turn the limit off: right-click the cloud, then Activity.")
    if p.out and (used := spent()[0]) >= top:
        raise LimitReached(f"I stopped: today's requests cost about ${used:.2f} and your daily limit is ${top:.2f}. "
                           "I can go on tomorrow, or raise the limit: right-click the cloud, then Activity.")


# ---------------------------------------------------------------- counting

def _guess(messages: Any, images: Any) -> int:
    """Input tokens of a call that was cut off before the provider said."""
    text = sum(len(str(m.content)) for m in messages)
    return text // 3 + 1600 * len(images or ())


def private_too(made: Any, *calls: str) -> Any:
    """The same cloud client, whose `calls` are refused while the user's mode is Private, also when it was made before."""
    for name in calls:
        if (call := getattr(made, name, None)) is None:
            continue
        if inspect.isasyncgenfunction(call):
            @functools.wraps(call)
            async def guarded(*args, _call=call, **kw):
                if modes.private():
                    raise PrivateMode(modes.PRIVATE)
                inner = _call(*args, **kw)
                try:
                    async for chunk in inner:
                        yield chunk
                finally:
                    await inner.aclose()
        else:
            @functools.wraps(call)
            async def guarded(*args, _call=call, **kw):
                if modes.private():
                    raise PrivateMode(modes.PRIVATE)
                return await _call(*args, **kw)
        setattr(made, name, guarded)
    return made


def metered(provider: Any) -> Any:
    """The same provider, with every call checked against the limit first and written down after.
    One that is not on this PC gets no call while the mode is Private."""
    spec, stream = getattr(provider, "name", ""), getattr(provider, "stream", None)
    vendor = NAMES.get(v := spec.partition(":")[0], v)
    if spec and stream is not None and (vendor not in FREE or vendor in CLOUD):
        stream = private_too(provider, "stream").stream
    if folder() is None or not spec or stream is None or (p := price(spec)) is not None and not p.out:
        return provider

    @functools.wraps(stream)
    async def counted(messages, *args, **kw):
        check(spec)
        before, wrote, inner = getattr(provider, "timing", None), 0, stream(messages, *args, **kw)
        try:
            async for chunk in inner:
                wrote += len(chunk)
                yield chunk
        finally:
            try:
                await inner.aclose()
            finally:
                t = getattr(provider, "timing", None)
                if t is not None and t is not before and t.headers_at is not None:  # the provider took the request
                    tokens_in = t.input_tokens if t.input_tokens is not None else _guess(messages, kw.get("images"))
                    tokens_out = max(t.output_tokens or 0, 0 if t.output_tokens else wrote // 3)
                    if t.input_tokens is not None or wrote:  # an error reply costs nothing
                        cached, written = t.cache_read_tokens or 0, t.cache_creation_tokens or 0
                        record(spec, cost(spec, tokens_in, tokens_out, cached, written), tokens_in=tokens_in, tokens_out=tokens_out,
                               cached=cached, written=written)

    provider.stream = counted
    return provider


def live(model: str, usage: Any, minutes: float = 0.0) -> None:
    """A cloud Live session's own tokens and minutes. Raises when they reach the limit."""
    from .live.base import PER_MINUTE

    if modes.private():
        raise PrivateMode(modes.PRIVATE)
    if usd := usage.cost(model) + minutes * PER_MINUTE.get(model, 0.0):
        record(f"live:{model}", usd)
        if (top := limit()) is not None and (used := spent()[0]) >= top:
            raise LimitReached(f"I stopped: today's requests cost about ${used:.2f} and your daily limit is ${top:.2f}. "
                               "I can go on tomorrow, or raise the limit: right-click the cloud, then Activity.")


def decision(spec: str, reply: Any, text: str, images: int) -> None:
    """A safety or progress question. Counted, never held back by the limit: the gate must keep its answers."""
    usage = reply.get("usage") if isinstance(reply, dict) else None
    usage = usage if isinstance(usage, dict) else {}
    n = next((usage[k] for k in ("total_input_tokens", "input_tokens") if isinstance(usage.get(k), int)), len(text) // 3 + 1600 * images)
    record(spec, n * DECISION / 1e6, tokens_in=n)
