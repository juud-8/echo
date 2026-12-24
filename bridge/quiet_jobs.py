"""Starts freefall/background.py for a saved job that needs no screen, or freefall/project_work.py for a
project, and passes on what it asks and says.

A program of its own, so it can be stopped at any point, and the keys and
folders it gets are the brain's (freefall_service.py).
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable

from freefall_service import BOOT, BRAIN_PY, BRAIN_SRC, FOLDERS, SPEECH, user_env

LONGEST = 30 * 60  # seconds, with its questions
PROJECT = 4 * 3600
log = logging.getLogger("bridge")


Ask = Callable[[str, float], Awaitable[bool | None]]
Doing = Callable[[str], Awaitable[None]]


async def work(text: str, run_id: str, ask: Ask, doing: Doing) -> tuple[str, str]:
    """A saved job. ("done", "failed" or "screen", and what to tell the user)."""
    return await _run("freefall.background", text, run_id, ask, doing, LONGEST, ("failed", "It took over half an hour, so I stopped it."))


async def project(pid: str, run_id: str, ask: Ask, doing: Doing) -> tuple[str, str]:
    """A project, from where it is. Also "stopped": it can go on."""
    return await _run("freefall.project_work", pid, run_id, ask, doing, PROJECT, ("stopped", "It worked for 4 hours in one go, so I stopped it."))


async def _run(module: str, text: str, run_id: str, ask: Ask, doing: Doing, longest: float, too_long: tuple[str, str]) -> tuple[str, str]:
    env = user_env() | FOLDERS | {"PYTHONIOENCODING": "utf-8", "ECHO_SPENDING_JOB": run_id}
    p = await asyncio.create_subprocess_exec(
        str(BRAIN_PY), "-I", "-B", "-c", BOOT.replace("freefall.cli", module), str(BRAIN_SRC), str(SPEECH),
        env=env, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        limit=1 << 20, creationflags=0x08000000)  # CREATE_NO_WINDOW
    questions: set[asyncio.Task] = set()

    async def errors() -> None:
        while line := await p.stderr.readline():
            log.debug("background job: %s", line.decode("utf-8", "replace").rstrip()[:300])

    async def answer(ev: dict) -> None:
        yes = await ask(str(ev.get("text", "")), float(ev.get("seconds", 60)))
        p.stdin.write((json.dumps({"answer": ev.get("id"), "yes": yes}) + "\n").encode())
        await p.stdin.drain()

    heard = asyncio.create_task(errors())
    try:
        p.stdin.write((json.dumps({"text": text}) + "\n").encode())
        await p.stdin.drain()
        async with asyncio.timeout(longest):
            while line := await p.stdout.readline():
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if ev.get("ev") == "doing":
                    await doing(str(ev.get("text", "")))
                elif ev.get("ev") == "ask":
                    questions.add(asyncio.create_task(answer(ev)))
                elif ev.get("ev") == "end":
                    return str(ev.get("state")), str(ev.get("text", ""))
        return "failed", "It stopped by itself before it was done."
    except TimeoutError:
        return too_long
    finally:
        for t in (*questions, heard):
            t.cancel()
        if p.returncode is None:
            try:
                p.kill()
            except ProcessLookupError:
                pass
            await p.wait()  # the bridge writes the project's file next
