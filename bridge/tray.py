"""Echo: the tray icon (by the clock) of the Echo PC app.

Runs on its own thread with a Win32 message loop and talks to the bridge's
Hub on the asyncio loop. Menu: status, Type a task, Live mode, Stop, Start
with Windows, Quit. Left-click opens the menu too.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
import threading
from pathlib import Path
from typing import Any, Callable

import win32api
import win32con
import win32gui

log = logging.getLogger("echo.tray")

HERE = Path(__file__).resolve().parent
ICON = HERE / "echo.ico"
WM_TRAY = win32con.WM_APP + 1
WM_REFRESH = win32con.WM_APP + 2
ID_STATUS, ID_TASK, ID_LIVE, ID_STOP, ID_STARTUP, ID_QUIT, ID_VOICE, ID_BAR = range(1001, 1009)
APP_EXE = HERE.parent / "app" / "Echo.exe"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def autostart() -> bool:
    """Start with Windows: the per-user Run key (the Echo bar sets the same one)."""
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, "Echo")
            return True
    except OSError:
        return False


def set_autostart(on: bool) -> None:
    import winreg

    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if on:
            winreg.SetValueEx(k, "Echo", 0, winreg.REG_SZ, f'"{APP_EXE}" --autostart')
        else:
            try:
                winreg.DeleteValue(k, "Echo")
            except OSError:
                pass


def open_bar(*args: str) -> None:
    """Start the Echo bar (it attaches to this running Echo)."""
    import subprocess

    if APP_EXE.exists():
        subprocess.Popen([str(APP_EXE), *args], close_fds=True)


def make_shortcut(link: Path, description: str = "Echo: control this PC by voice, from the PC or the phone") -> None:
    """A shortcut that starts Echo without a console window."""
    import win32com.client

    s = win32com.client.Dispatch("WScript.Shell").CreateShortcut(str(link))
    s.TargetPath = str(APP_EXE)  # the Echo bar starts everything else
    s.WorkingDirectory = str(APP_EXE.parent)
    s.IconLocation = str(ICON)
    s.Description = description
    s.Save()


class Tray:
    def __init__(self, hub: Any, loop: asyncio.AbstractEventLoop, quit_app: Callable[[], None]):
        self.hub, self.loop, self.quit_app = hub, loop, quit_app
        self.hwnd = 0
        self.thread = threading.Thread(target=self._run, name="echo-tray", daemon=True)

    def start(self) -> None:
        self.thread.start()

    # Called from the asyncio thread when the state changes.
    def refresh(self) -> None:
        if self.hwnd:
            win32gui.PostMessage(self.hwnd, WM_REFRESH, 0, 0)

    def close(self) -> None:
        if self.hwnd:
            win32gui.PostMessage(self.hwnd, win32con.WM_CLOSE, 0, 0)

    # --- state ---------------------------------------------------------------
    def _state(self) -> str:
        ff = getattr(self.hub, "ff", None)
        if ff is not None and not ff.ready.is_set():
            return "Starting"
        if ff is not None and ff.live:
            return "Live mode on"
        if ff is not None and ff.recording:
            return "Listening"
        return "Working" if self.hub.busy else "Ready"

    def _call(self, coro) -> None:
        asyncio.run_coroutine_threadsafe(coro, self.loop)

    # --- window ----------------------------------------------------------------
    def _run(self) -> None:
        wc = win32gui.WNDCLASS()
        wc.hInstance = win32api.GetModuleHandle(None)
        wc.lpszClassName = "EchoTrayWindow"
        wc.lpfnWndProc = {
            WM_TRAY: self._on_tray,
            WM_REFRESH: self._on_refresh,
            win32con.WM_COMMAND: self._on_command,
            win32con.WM_CLOSE: self._on_close,
            win32con.WM_DESTROY: lambda *a: win32gui.PostQuitMessage(0),
        }
        cls = win32gui.RegisterClass(wc)
        self.hwnd = win32gui.CreateWindow(cls, "Echo", 0, 0, 0, 0, 0, 0, 0, wc.hInstance, None)
        try:
            self.icon = win32gui.LoadImage(0, str(ICON), win32con.IMAGE_ICON, 0, 0,
                                           win32con.LR_LOADFROMFILE | win32con.LR_DEFAULTSIZE)
        except Exception:  # noqa: BLE001
            self.icon = win32gui.LoadIcon(0, win32con.IDI_APPLICATION)
        win32gui.Shell_NotifyIcon(win32gui.NIM_ADD, (self.hwnd, 0, win32gui.NIF_ICON | win32gui.NIF_MESSAGE
                                                     | win32gui.NIF_TIP, WM_TRAY, self.icon, self._tip()))
        win32gui.PumpMessages()

    def _tip(self) -> str:
        return f"Echo: {self._state()}"

    def _on_refresh(self, hwnd, msg, wp, lp):
        win32gui.Shell_NotifyIcon(win32gui.NIM_MODIFY, (self.hwnd, 0, win32gui.NIF_TIP, WM_TRAY, self.icon,
                                                        self._tip()))
        return 0

    def _on_tray(self, hwnd, msg, wp, lp):
        if lp in (win32con.WM_LBUTTONUP, win32con.WM_RBUTTONUP):
            self._menu()
        return 0

    def _menu(self) -> None:
        state, busy = self._state(), self.hub.busy
        live = bool(getattr(self.hub, "ff", None) and self.hub.ff.live)
        m = win32gui.CreatePopupMenu()
        add = lambda flags, i, text: win32gui.AppendMenu(m, flags, i, text)  # noqa: E731
        add(win32con.MF_STRING | win32con.MF_GRAYED, ID_STATUS, f"Echo: {state}")
        add(win32con.MF_SEPARATOR, 0, "")
        add(win32con.MF_STRING, ID_BAR, "Show Echo bar (Ctrl+Alt+Space)")
        add(win32con.MF_STRING | (win32con.MF_CHECKED if live else 0), ID_LIVE,
            "Live mode (talk to it, it watches the screen)")
        voice = bool(getattr(self.hub, "ff", None) and self.hub.ff.voice)
        add(win32con.MF_STRING | (win32con.MF_CHECKED if voice else 0), ID_VOICE,
            "Voice commands (press Ctrl+Alt+Space, then talk)")
        add(win32con.MF_STRING | (0 if busy else win32con.MF_GRAYED), ID_STOP, "Stop the task")
        add(win32con.MF_SEPARATOR, 0, "")
        add(win32con.MF_STRING | (win32con.MF_CHECKED if autostart() else 0), ID_STARTUP, "Start with Windows")
        add(win32con.MF_STRING, ID_QUIT, "Quit Echo")
        x, y = win32gui.GetCursorPos()
        win32gui.SetForegroundWindow(self.hwnd)
        win32gui.TrackPopupMenu(m, win32con.TPM_LEFTALIGN | win32con.TPM_BOTTOMALIGN, x, y, 0, self.hwnd, None)
        win32gui.PostMessage(self.hwnd, win32con.WM_NULL, 0, 0)

    def _on_command(self, hwnd, msg, wp, lp):
        cmd = win32api.LOWORD(wp)
        if cmd == ID_BAR:
            kind, args = "bar.show", ()

            async def show() -> None:
                if not await self.hub.broadcast_local({"type": kind}):
                    open_bar(*args)  # no bar running: start it

            self._call(show())
        elif cmd == ID_LIVE:
            live = bool(getattr(self.hub, "ff", None) and self.hub.ff.live)
            self._call(self.hub.set_live(not live))
        elif cmd == ID_VOICE:
            voice = bool(getattr(self.hub, "ff", None) and self.hub.ff.voice)
            self._call(self.hub.set_voice(not voice))
        elif cmd == ID_STOP:
            self.loop.call_soon_threadsafe(self.hub.stop_task, "Stop in the tray menu")
        elif cmd == ID_STARTUP:
            try:
                set_autostart(not autostart())
            except Exception:  # noqa: BLE001
                log.exception("Start with Windows failed")
        elif cmd == ID_QUIT:
            self.loop.call_soon_threadsafe(self.quit_app)
        return 0

    def _on_close(self, hwnd, msg, wp, lp):
        win32gui.Shell_NotifyIcon(win32gui.NIM_DELETE, (self.hwnd, 0))
        win32gui.DestroyWindow(self.hwnd)
        return 0
