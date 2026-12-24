"""The panel's Tools tab: other people's tools (MCP servers) that Echo may use.

freefall/connected.py keeps them and talks to them. A tool is added on the PC
only, from what the user copied, and it is off until they turn it on.
"""

from __future__ import annotations

import asyncio
import logging
import sys
from collections.abc import Callable
from pathlib import Path

from freefall_service import BRAIN_SRC

if str(BRAIN_SRC) not in sys.path:
    sys.path.append(str(BRAIN_SRC))

from freefall import connected  # noqa: E402

FOLDER = Path.home() / ".freefall" / "tools"
log = logging.getLogger("bridge")


def clipboard() -> str:
    """The text the user copied, or ""."""
    import ctypes

    u32, k32 = ctypes.windll.user32, ctypes.windll.kernel32
    u32.GetClipboardData.restype = k32.GlobalLock.restype = ctypes.c_void_p
    k32.GlobalLock.argtypes = k32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    if not u32.OpenClipboard(None):
        return ""
    try:
        h = u32.GetClipboardData(13)  # CF_UNICODETEXT
        p = k32.GlobalLock(h) if h else None
        if not p:
            return ""
        try:
            return ctypes.wstring_at(p)[:20_000]
        finally:
            k32.GlobalUnlock(h)
    finally:
        u32.CloseClipboard()


def _names(names: list[str]) -> str:
    return ", ".join(names[:6]) + (f" and {len(names) - 6} more" if len(names) > 6 else "")


class Tools:
    def __init__(self, hub, folder: Path = FOLDER, copied: Callable[[], str] = clipboard):
        self.hub, self.folder, self.copied = hub, folder, copied
        self.trying: dict[str, asyncio.Task] = {}  # server id: it is being turned on
        self.problem: dict[str, str] = {}

    def tab(self, local: bool = True) -> dict:
        rows = []
        for s in connected.every(self.folder):
            state, tone = "Off. Echo doesn't use it.", ""
            if s.id in self.trying:
                state, tone = "Connecting…", "wait"
            elif s.id in self.problem:
                state, tone = f"Didn't connect: {self.problem[s.id]}.", "bad"
            elif s.on:
                reads, asks = [t["name"] for t in s.tools if t["reads"]], [t["name"] for t in s.tools if not t["reads"]]
                state, tone = "On.", "ok"
                if reads:
                    state += f" Only reads: {_names(reads)}."
                if asks:
                    state += f" Asks you first: {_names(asks)}."
                if s.left_out:
                    state += f" Left out: {s.left_out}, for text that gives an assistant orders."
            buttons = []
            if s.id not in self.trying:
                switch = {"label": "Turn off" if s.on else "Turn on", "send": {"type": "tool.on", "id": s.id, "on": not s.on}}
                if not s.on:
                    switch["sure"] = "Connect to it?" if s.url else "Run this program?"
                buttons = [switch, {"label": "Remove", "sure": "Remove it?", "send": {"type": "tool.remove", "id": s.id}}]
            rows.append({"text": s.name, "sub": state, "about": s.runs, "tone": tone, "buttons": buttons})
        return {"head": "Connected tools", "rows": rows,
                "note": "Other programs Echo can ask instead of clicking through a website, such as a calendar. "
                        + ("Copy a tool's MCP settings or address, then tap Add. Presets stay off until turned on." if local else "You add them on the PC."),
                "empty": "None yet.",
                "buttons": ([{"label": "Add from the clipboard", "send": {"type": "tool.add"}},
                             {"label": "Add Obsidian preset", "send": {"type": "tool.preset", "id": "obsidian"}},
                             {"label": "Add Playwright preset", "send": {"type": "tool.preset", "id": "playwright"}}] if local else [])}

    async def handle(self, c, kind: str, msg: dict) -> bool:
        """What the tab's buttons send."""
        if kind == "tool.preset" and c.local:
            import copy
            import json as _json
            from pathlib import Path as _Path

            preset = connected.PRESETS.get(str(msg.get("id", "")))
            if preset is None:
                await c.send({"type": "note", "text": "Unknown preset."})
                return True
            cfg = copy.deepcopy(preset["config"])
            own = None  # Echo's memory folder, when the preset is to use it
            if msg.get("id") == "obsidian":
                store = getattr(self.hub, "mode_store", None)
                vault = (store.load().get("obsidian_vault", "") if store else "").strip()
                if vault and not (_Path(vault) / ".obsidian").is_dir():  # the server's own error is only a link
                    await c.send({"type": "note", "text": "Your Obsidian folder isn't a vault yet. Open it in Obsidian once, then tap the preset again."})
                    return True
                if vault:
                    cfg["mcpServers"]["obsidian"]["args"] = connected.obsidian_args(_Path(vault))
                else:
                    own = _Path.home() / ".freefall" / "memory"
                    cfg["mcpServers"]["obsidian"]["args"] = connected.obsidian_args(own)
            try:
                if own:  # the server only opens a folder that is a vault
                    (own / ".obsidian").mkdir(parents=True, exist_ok=True)
                added = connected.add(_json.dumps(cfg), self.folder)
            except (connected.ToolError, OSError) as exc:
                await c.send({"type": "note", "text": str(exc)})
                return True
            for s in added:
                self._forget(s.id)
            await c.send({"type": "note", "text": f"Added {preset['label']} (off). {preset['note']}"})
        elif kind == "tool.trust" and c.local:
            s = next((s for s in connected.every(self.folder) if s.id == msg.get("id")), None)
            tool_name = str(msg.get("tool", ""))
            trusted = bool(msg.get("trusted", True))
            if s is None or not connected.set_tool_trust(s, tool_name, trusted, self.folder):
                await c.send({"type": "note", "text": "That tool is gone."})
                return True
        elif kind == "tool.add" and c.local:
            try:
                added = connected.add(self.copied(), self.folder)
            except (connected.ToolError, OSError) as exc:
                await c.send({"type": "note", "text": str(exc)})
                return True
            for s in added:
                self._forget(s.id)
            names = _names([s.name for s in added])
            await c.send({"type": "note", "text": f"Added {names}. It stays off until you turn it on." if len(added) == 1
                          else f"Added {names}. They stay off until you turn them on."})
        elif kind in ("tool.on", "tool.remove"):
            s = next((s for s in connected.every(self.folder) if s.id == msg.get("id")), None)
            if s is None:
                await c.send({"type": "note", "text": "That tool is gone."})
                return True
            self._forget(s.id)
            if kind == "tool.remove":
                connected.remove(s, self.folder)
            elif msg.get("on") is True:
                self.trying[s.id] = asyncio.create_task(self._turn_on(s))
            else:
                s.on = False
                connected.save(s, self.folder)
        else:
            return False
        await self.hub.panel_changed("tools")
        return True

    def _forget(self, server_id: str) -> None:
        self.problem.pop(server_id, None)
        if task := self.trying.pop(server_id, None):
            task.cancel()

    async def _turn_on(self, s: connected.Server) -> None:
        try:
            await connected.look(s)
            s.on = True
            connected.save(s, self.folder)
        except (connected.ToolError, OSError) as exc:
            self.problem[s.id] = str(exc).rstrip(".")
            log.info("tool %s: %s", s.name, exc)
        self.trying.pop(s.id, None)
        await self.hub.panel_changed("tools")
