"""Echo: what the user meant, from what they just said while Echo works.

No keywords. The moment speech starts Echo holds its next action (local, no
model); when the words are in, the main model (Claude, the same one that
plans) reads them with what Echo is doing and picks one move:

  continue  not meant for Echo (noise, talking to someone else) or "go on"
  stop      pause / stop / wait
  new       drop the task for another one ("no, instead open Spotify");
            `goal` is the whole new request, undo included if they asked
  add       keep going with an extra instruction ("and make it bigger")
  approve   yes to the open question (+ `add` for "yes, but save it in Downloads")
  deny      no to the open question
  answer    the answer to Echo's own question (`goal`: the request, now complete)
  reply     a question or chat Echo answers in `say`, the task goes on

Only the user's own speech reaches this (the mic, transcribed on this PC);
screen text never does, so an approval here is the user's.
"""

from __future__ import annotations

import json
import re

MOVES = ("continue", "stop", "new", "add", "approve", "deny", "answer", "reply")

SYSTEM = """You are Echo's ears. Echo is an assistant that controls the user's PC; the user talks to it, in any language. Echo heard the user say something while it was busy. Decide what they meant and answer with ONE JSON object, nothing else:
{"do": "<move>", "goal": "<text>", "add": "<text>", "say": "<short spoken reply>"}

Moves:
- "continue": it was not meant for Echo (noise, half words, talking to someone else, TV), or they said to carry on.
- "stop": they want Echo to pause or stop ("wait", "hold on", "para", "stop that").
- "new": they want something else instead. "goal" = the full new request in their words, with any detail from the current task it needs ("no, the other folder" -> the current request with the other folder). Only if they say to undo or revert what Echo did, start the goal with "Undo what you just did, then "; "instead" alone does not mean undo.
- "add": keep the current task but with an extra or changed detail. "add" = that detail as an instruction.
- "approve": yes to Echo's open confirmation. If they added a condition ("yes, but save it in Downloads"), put it in "add".
- "deny": no to Echo's open confirmation.
- "answer": they answered Echo's own question. "goal" = the original request, completed with their answer.
- "reply": a question or remark to answer without changing the task ("how is it going?", "what are you doing?"). Put the answer in "say", using what Echo is doing.

You cannot see the screen. A question about what is on it ("what does this page say?", "is this one any good?", "summarise this") is "new" with goal = their words, even while a question of Echo's is open; only while Echo is working on something is it "reply" or "add".

Rules: approve/deny only when a confirmation is open, and only from clear words (yes / sure / do it / go ahead / sí / dale vs no / don't / cancel / mejor no). If you are unsure what they meant, use "reply" with a very short question in "say". "say" is spoken aloud: keep it under 12 words, same language as the user. Keep it empty for "continue"."""


def state_text(goal: str = "", busy: bool = False, question: str = "", confirm: str = "", recent: str = "") -> str:
    parts = [f"Current request: {goal or '(none)'}", f"Echo is {'working on it' if busy else 'idle'}."]
    if recent:
        parts.append(f"Last steps: {recent}")
    if question:
        parts.append(f"Echo asked the user: {question}")
    if confirm:
        parts.append(f"Open confirmation (waiting for yes/no): {confirm}")
    return "\n".join(parts)


def parse(text: str, confirm_open: bool, question_open: bool) -> dict:
    m = re.search(r"\{.*\}", text or "", re.S)
    try:
        d = json.loads(m.group(0)) if m else {}
    except ValueError:
        d = {}
    move = str(d.get("do", "")).strip().lower()
    if move not in MOVES:
        move = "reply" if (d.get("say") or "").strip() else "continue"
    if move in ("approve", "deny") and not confirm_open:
        move = "add" if move == "approve" and d.get("add") else "continue"
    if move == "answer" and not question_open:
        move = "new" if d.get("goal") else "continue"
    if move in ("new", "answer") and not str(d.get("goal", "")).strip():
        move = "reply" if (d.get("say") or "").strip() else "continue"
    return {
        "do": move,
        "goal": str(d.get("goal", "")).strip(),
        "add": str(d.get("add", "")).strip(),
        "say": str(d.get("say", "")).strip()[:200],
    }


async def interpret(provider, heard: str, state: str, confirm_open: bool, question_open: bool) -> dict:
    """One short call to the main model: {"do", "goal", "add", "say"}."""
    from ..types import Message

    out = ""
    async for chunk in provider.stream(
        [Message("system", SYSTEM), Message("user", f"{state}\n\nThe user just said: \"{heard}\"")],
        max_tokens=300,
    ):
        if getattr(chunk, "offset", None) == 0 and out:
            out = ""
        out += chunk
    return parse(out, confirm_open, question_open)
