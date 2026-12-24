"""Bridge-side safe tidy-up: close Echo-opened transient helper windows & prune 0-byte runs.

Uses `freefall.tidy.WindowLedger` so pre-existing user windows are NEVER touched.
"""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes
from pathlib import Path

from freefall_service import BRAIN_SRC, ROOT

if str(BRAIN_SRC) not in sys.path:
    sys.path.append(str(BRAIN_SRC))

from freefall import tidy  # noqa: E402


def list_windows() -> set[int]:
    if sys.platform != "win32":
        return set()
    u32 = ctypes.windll.user32
    found: set[int] = set()

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def _cb(hwnd, _lp):
        if u32.IsWindowVisible(hwnd):
            found.add(int(hwnd))
        return True

    u32.EnumWindows(_cb, 0)
    return found


def foreground_hwnd() -> int:
    if sys.platform != "win32":
        return 0
    return int(ctypes.windll.user32.GetForegroundWindow() or 0)


def _close_hwnd(hwnd: int) -> bool:
    if sys.platform != "win32" or not hwnd:
        return False
    u32 = ctypes.windll.user32
    if not u32.IsWindow(hwnd):
        return False
    return bool(u32.PostMessageW(wintypes.HWND(hwnd), 0x0010, 0, 0))  # WM_CLOSE


def _focus_hwnd(hwnd: int) -> None:
    if sys.platform != "win32" or not hwnd:
        return
    u32 = ctypes.windll.user32
    if u32.IsWindow(hwnd):
        u32.SetForegroundWindow(wintypes.HWND(hwnd))


async def tidy_now(hub, *, restore_focus: bool = True, runs_dir: Path | None = None) -> dict:
    """Close tracked Echo-opened helper windows, clear floating notes, and prune empty run logs."""
    ledger: tidy.WindowLedger = getattr(hub, "ledger", tidy.WindowLedger())
    closed = 0
    for w in ledger.closable():
        if _close_hwnd(w.hwnd):
            closed += 1
    cleared_notes = len(ledger.notes)
    if getattr(hub, "ff", None) is not None and cleared_notes:
        try:
            await hub.ff.send({"type": "ink.clear"})
        except Exception:
            pass
    if restore_focus and ledger.restore_hwnd:
        _focus_hwnd(ledger.restore_hwnd)
    ledger.reset()
    pruned = tidy.prune_empty_runs(runs_dir or (ROOT / "runs"))
    return {"closed_windows": closed, "cleared_notes": cleared_notes, "pruned_logs": pruned}
