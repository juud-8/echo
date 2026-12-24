"""Echo: the Win32 side of winctl.py: list, close, bring forward, size and move windows.

Only for the brain on the same Windows PC. No call here sends a key or a click, and
none ends a process. What each call did is read back from Windows, not assumed.
"""

from __future__ import annotations

import ctypes
import functools
import re
import time
from contextlib import contextmanager
from ctypes import wintypes

from .winctl import _CALLED, _OURS, Win

WM_CLOSE = 0x0010
SW_MAXIMIZE, SW_MINIMIZE, SW_RESTORE = 3, 6, 9
GWL_EXSTYLE, GW_OWNER = -20, 4
TOOL, APP, TOPMOST = 0x80, 0x40000, 0x8
SWP = 0x0004 | 0x0010 | 0x4000  # keep the order, do not activate, do not wait for a hung app
CLOAKED = 14
SHELL = frozenset({"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd", "#32769", "Windows.UI.Core.CoreWindow",
                   "XamlExplorerHostIslandWindow", "NotifyIconOverflowWindow"})
STORE_FRAME = "ApplicationFrameWindow"  # a Store app's window belongs to a host; the app itself is a child


class _MonitorInfo(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]


_u = ctypes.WinDLL("user32", use_last_error=True)
_k = ctypes.WinDLL("kernel32", use_last_error=True)
_d = ctypes.WinDLL("dwmapi")
_v = ctypes.WinDLL("version", use_last_error=True)
_EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
_MonProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)


def _sig(lib, name, res, *args):
    f = getattr(lib, name)
    f.restype, f.argtypes = res, list(args)


_H, _B, _DW, _P = wintypes.HWND, wintypes.BOOL, wintypes.DWORD, ctypes.POINTER
_sig(_u, "EnumWindows", _B, _EnumProc, wintypes.LPARAM)
_sig(_u, "EnumChildWindows", _B, _H, _EnumProc, wintypes.LPARAM)
_sig(_u, "EnumDisplayMonitors", _B, wintypes.HDC, _P(wintypes.RECT), _MonProc, wintypes.LPARAM)
for _n in ("IsWindow", "IsWindowVisible", "IsWindowEnabled", "IsIconic", "IsZoomed", "IsHungAppWindow", "SetForegroundWindow", "BringWindowToTop"):
    _sig(_u, _n, _B, _H)
_sig(_u, "GetForegroundWindow", _H)
_sig(_u, "GetWindow", _H, _H, wintypes.UINT)
_sig(_u, "GetWindowLongPtrW", ctypes.c_ssize_t, _H, ctypes.c_int)
_sig(_u, "GetWindowTextW", ctypes.c_int, _H, wintypes.LPWSTR, ctypes.c_int)
_sig(_u, "GetClassNameW", ctypes.c_int, _H, wintypes.LPWSTR, ctypes.c_int)
_sig(_u, "GetWindowThreadProcessId", _DW, _H, _P(_DW))
_sig(_u, "GetWindowRect", _B, _H, _P(wintypes.RECT))
_sig(_u, "ShowWindowAsync", _B, _H, ctypes.c_int)
_sig(_u, "SetWindowPos", _B, _H, _H, *[ctypes.c_int] * 4, wintypes.UINT)
_sig(_u, "PostMessageW", _B, _H, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
_sig(_u, "AttachThreadInput", _B, _DW, _DW, _B)
_sig(_u, "SwitchToThisWindow", None, _H, _B)
_sig(_u, "MonitorFromWindow", wintypes.HMONITOR, _H, _DW)
_sig(_u, "GetMonitorInfoW", _B, wintypes.HMONITOR, _P(_MonitorInfo))
_sig(_u, "SetThreadDpiAwarenessContext", ctypes.c_void_p, ctypes.c_void_p)
_sig(_k, "OpenProcess", wintypes.HANDLE, _DW, _B, _DW)
_sig(_k, "CloseHandle", _B, wintypes.HANDLE)
_sig(_k, "GetCurrentThreadId", _DW)
_sig(_k, "QueryFullProcessImageNameW", _B, wintypes.HANDLE, _DW, wintypes.LPWSTR, _P(_DW))
_sig(_d, "DwmGetWindowAttribute", ctypes.c_long, _H, _DW, ctypes.c_void_p, _DW)
_sig(_v, "GetFileVersionInfoSizeW", _DW, wintypes.LPCWSTR, _P(_DW))
_sig(_v, "GetFileVersionInfoW", _B, wintypes.LPCWSTR, _DW, _DW, ctypes.c_void_p)
_sig(_v, "VerQueryValueW", _B, ctypes.c_void_p, wintypes.LPCWSTR, _P(ctypes.c_void_p), _P(wintypes.UINT))


@contextmanager
def _real_pixels():
    """Screens may be scaled differently: work in their real pixels."""
    old = _u.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
    try:
        yield
    finally:
        if old:
            _u.SetThreadDpiAwarenessContext(old)


def _text(fn, hwnd, size=512) -> str:
    buf = ctypes.create_unicode_buffer(size)
    fn(hwnd, buf, size)
    return buf.value


def _pid(hwnd) -> int:
    pid = _DW()
    _u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def _path(pid: int) -> str:
    h = _k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        buf, size = ctypes.create_unicode_buffer(1024), _DW(1024)
        return buf.value if _k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)) else ""
    finally:
        _k.CloseHandle(h)


@functools.lru_cache(maxsize=256)
def _described(path: str) -> str:
    """The name a program's file gives itself ("Bambu Studio"), or ""."""
    size = _v.GetFileVersionInfoSizeW(path, None)
    if not size:
        return ""
    data = ctypes.create_string_buffer(size)
    if not _v.GetFileVersionInfoW(path, 0, size, data):
        return ""
    p, n = ctypes.c_void_p(), wintypes.UINT()
    if not _v.VerQueryValueW(data, "\\VarFileInfo\\Translation", ctypes.byref(p), ctypes.byref(n)) or n.value < 4:
        return ""
    lang, page = ctypes.cast(p, _P(wintypes.WORD))[0], ctypes.cast(p, _P(wintypes.WORD))[1]
    if not _v.VerQueryValueW(data, f"\\StringFileInfo\\{lang:04x}{page:04x}\\FileDescription", ctypes.byref(p), ctypes.byref(n)) or not n.value:
        return ""
    return " ".join(ctypes.wstring_at(p, n.value).split("\0")[0].split())


def _app_name(stem: str, path: str, title: str, store: bool) -> str:
    if stem in _CALLED:
        return _CALLED[stem]
    if store and title:
        return title.rsplit(" - ", 1)[-1][:40]
    said = _described(path) if path else ""
    if said and len(said) <= 40 and not said.lower().endswith(".exe"):
        return said
    return re.sub(r"[-_.]+", " ", stem).strip().title() or title[:40] or "a window"


def _wait(ok, seconds: float) -> bool:
    end = time.monotonic() + seconds
    while not (there := ok()) and time.monotonic() < end:
        time.sleep(0.03)
    return bool(there)


class Desktop:
    def _monitors(self) -> list[tuple[int, _MonitorInfo]]:
        """Main one first, then from left to right."""
        found: list[tuple[int, _MonitorInfo]] = []

        @_MonProc
        def each(mon, _dc, _rc, _lp):
            info = _MonitorInfo(cbSize=ctypes.sizeof(_MonitorInfo))
            if _u.GetMonitorInfoW(mon, ctypes.byref(info)):
                found.append((int(mon), info))
            return True

        _u.EnumDisplayMonitors(None, None, each, 0)
        return sorted(found, key=lambda m: (not m[1].dwFlags & 1, m[1].rcMonitor.left, m[1].rcMonitor.top))

    def screens(self) -> list[int]:
        """The left edge of each screen, main one first."""
        with _real_pixels():
            return [m.rcMonitor.left for _, m in self._monitors()] or [0]

    def windows(self) -> list[Win]:
        """What the taskbar would show, on every screen, top one first. Not Echo's own windows."""
        hwnds: list[int] = []

        @_EnumProc
        def each(h, _lp):
            hwnds.append(int(h))
            return True

        with _real_pixels():
            _u.EnumWindows(each, 0)
            order = {mon: i for i, (mon, _) in enumerate(self._monitors(), 1)}
            fg = int(_u.GetForegroundWindow() or 0)
            return [w for h in hwnds if (w := self._window(h, fg, order)) is not None]

    def _window(self, h: int, fg: int, order: dict[int, int]) -> Win | None:
        if not _u.IsWindowVisible(h):
            return None
        style = _u.GetWindowLongPtrW(h, GWL_EXSTYLE)
        if not style & APP and (style & TOOL or _u.GetWindow(h, GW_OWNER)):
            return None
        title, kind = _text(_u.GetWindowTextW, h), _text(_u.GetClassNameW, h, 256)
        if not title.strip() or kind in SHELL:
            return None
        hidden = _DW()
        _d.DwmGetWindowAttribute(h, CLOAKED, ctypes.byref(hidden), 4)
        store = kind == STORE_FRAME
        # Hidden by the shell (2): a sleeping Store app, or a window on another virtual desktop.
        if hidden.value and (store or hidden.value != 2):
            return None
        minimized = bool(_u.IsIconic(h))
        rc = wintypes.RECT()
        _u.GetWindowRect(h, ctypes.byref(rc))
        if not minimized and (rc.right - rc.left < 60 or rc.bottom - rc.top < 30):
            return None
        pid = self._store_pid(h) if store else _pid(h)
        path = _path(pid)
        stem = re.sub(r"(?i)\.exe$", "", path.rsplit("\\", 1)[-1]).lower()
        if stem in _OURS:
            return None
        if store and stem == "applicationframehost":
            stem = ""
        return Win(h, " ".join(title.split()), _app_name(stem, path, title, store), stem or _squashed(title),
                   screen=order.get(int(_u.MonitorFromWindow(h, 2) or 0), 1), minimized=minimized, front=h == fg,
                   away=bool(hidden.value), topmost=bool(style & TOPMOST))

    def _store_pid(self, h: int) -> int:
        host, found = _pid(h), []

        @_EnumProc
        def each(c, _lp):
            if _pid(c) != host:
                found.append(_pid(c))
                return False
            return True

        _u.EnumChildWindows(h, each, 0)
        return found[0] if found else host

    # -- what happened

    def alive(self, h: int) -> bool:
        """Still open for the user? A Store app's frame is only hidden when it closes."""
        if not _u.IsWindow(h) or not _u.IsWindowVisible(h):
            return False
        hidden = _DW()
        _d.DwmGetWindowAttribute(h, CLOAKED, ctypes.byref(hidden), 4)
        return not (hidden.value and _text(_u.GetClassNameW, h, 256) == STORE_FRAME)

    def asking(self, h: int) -> bool:
        """Does it wait for an answer? A window with a dialog of its own takes no input."""
        return bool(_u.IsWindow(h)) and not _u.IsWindowEnabled(h)

    # -- doing it

    def close(self, h: int) -> bool:
        """Ask it to close, as its X button does. False when Windows did not let the request through."""
        if not _u.IsWindow(h):
            return True
        return bool(_u.PostMessageW(h, WM_CLOSE, 0, 0))

    def minimize(self, h: int) -> bool:
        _u.ShowWindowAsync(h, SW_MINIMIZE)
        return _wait(lambda: _u.IsIconic(h), 1.0)

    def maximize(self, h: int) -> bool:
        _u.ShowWindowAsync(h, SW_MAXIMIZE)
        ok = _wait(lambda: _u.IsZoomed(h), 1.0)
        self.focus(h)
        return ok

    def restore(self, h: int) -> bool:
        if _u.IsIconic(h) or _u.IsZoomed(h):
            _u.ShowWindowAsync(h, SW_RESTORE)
        ok = _wait(lambda: not _u.IsIconic(h), 1.0)
        self.focus(h)
        return ok

    def focus(self, h: int) -> bool:
        """To the front, back from the taskbar when it is there. Windows lets only the program in
        front do that, so this joins its input queue for the moment it takes (as win/open.rs does)."""
        if not _u.IsWindow(h):
            return False
        if _u.IsIconic(h):
            _u.ShowWindowAsync(h, SW_RESTORE)
            _wait(lambda: not _u.IsIconic(h), 1.0)
        there = lambda: int(_u.GetForegroundWindow() or 0) == h  # noqa: E731
        for _ in range(3):
            if there():
                return True
            me, joined = _k.GetCurrentThreadId(), []
            for other in (_u.GetForegroundWindow(), h):
                thread = _u.GetWindowThreadProcessId(other, None) if other and not _u.IsHungAppWindow(other) else 0
                if thread and thread != me and thread not in joined and _u.AttachThreadInput(me, thread, True):
                    joined.append(thread)
            try:
                _u.BringWindowToTop(h)
                _u.SetForegroundWindow(h)
            finally:
                for thread in joined:
                    _u.AttachThreadInput(me, thread, False)
            if _wait(there, 0.25):
                return True
            _u.SwitchToThisWindow(h, True)
            if _wait(there, 0.25):
                return True
        return there()

    def move(self, h: int, screen: int) -> bool:
        """To another screen, same place and size there as far as it fits. A full one stays full."""
        with _real_pixels():
            mons = self._monitors()
            if not 1 <= screen <= len(mons) or not _u.IsWindow(h):
                return False
            target, area = mons[screen - 1][0], mons[screen - 1][1].rcWork
            on = lambda: int(_u.MonitorFromWindow(h, 2) or 0) == target  # noqa: E731
            if on() and not _u.IsIconic(h):
                return True
            full = bool(_u.IsZoomed(h))
            if full or _u.IsIconic(h):
                _u.ShowWindowAsync(h, SW_RESTORE)
                _wait(lambda: not _u.IsZoomed(h) and not _u.IsIconic(h), 1.0)
            was = next((m.rcWork for mon, m in mons if mon == int(_u.MonitorFromWindow(h, 2) or 0)), area)
            for _ in range(2):  # the app may size itself again for the other screen's scale
                rc = wintypes.RECT()
                _u.GetWindowRect(h, ctypes.byref(rc))
                w, t = min(rc.right - rc.left, area.right - area.left), min(rc.bottom - rc.top, area.bottom - area.top)
                fx = (rc.left - was.left) / max(1, was.right - was.left)
                fy = (rc.top - was.top) / max(1, was.bottom - was.top)
                x = int(min(max(area.left + fx * (area.right - area.left), area.left), area.right - w))
                y = int(min(max(area.top + fy * (area.bottom - area.top), area.top), area.bottom - t))
                _u.SetWindowPos(h, None, x, y, w, t, SWP)
                if not _wait(on, 1.0):
                    return False
                was = area
                time.sleep(0.05)
            if full:
                _u.ShowWindowAsync(h, SW_MAXIMIZE)
                _wait(lambda: _u.IsZoomed(h), 1.0)
            return on()


def _squashed(title: str) -> str:
    return re.sub(r"\W+", "", title.lower())[:40]
