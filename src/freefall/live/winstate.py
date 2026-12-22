"""Facts about the window in front that the planner can't see in a screenshot."""

from __future__ import annotations

import sys


def front_admin_app(_hwnd_for_test: int = 0) -> str | None:
    """The exe name of the foreground window when it runs as administrator (Echo runs
    as the user, so Windows drops its clicks and keys there), else None."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        user32.GetForegroundWindow.restype = wintypes.HWND
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        for f in (advapi32.OpenProcessToken,):
            f.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
        advapi32.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
        hwnd = _hwnd_for_test or user32.GetForegroundWindow()
        if not hwnd:
            return None
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        h = kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return None
        try:
            buf = ctypes.create_unicode_buffer(520)
            size = wintypes.DWORD(520)
            name = buf.value.rsplit("\\", 1)[-1] if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)) else "?"
            tok = wintypes.HANDLE()
            if not advapi32.OpenProcessToken(h, 0x0008, ctypes.byref(tok)):  # TOKEN_QUERY
                # Denied: a higher-integrity (admin) process.
                return name if ctypes.get_last_error() == 5 else None
            try:
                elev, ret = wintypes.DWORD(), wintypes.DWORD()
                if advapi32.GetTokenInformation(tok, 20, ctypes.byref(elev), 4, ctypes.byref(ret)) and elev.value:
                    # Elevated, but are WE? Then input works.
                    me = wintypes.HANDLE()
                    if advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), 0x0008, ctypes.byref(me)):
                        mine = wintypes.DWORD()
                        advapi32.GetTokenInformation(me, 20, ctypes.byref(mine), 4, ctypes.byref(ret))
                        kernel32.CloseHandle(me)
                        if mine.value:
                            return None
                    return name
                return None
            finally:
                kernel32.CloseHandle(tok)
        finally:
            kernel32.CloseHandle(h)
    except Exception:  # noqa: BLE001 - only a hint
        return None


ADMIN_NOTE = ("The window in front ({app}) runs as administrator: Windows blocks Echo's clicks and keys "
              "there, so clicking or typing in it does nothing. Don't retry it. Get the answer another way "
              "(for example Settings > System > About shows the processor, Settings > Apps lists apps), or "
              "tell the user with done that they need to do this step in that window themselves. Once you have the answer from elsewhere, write done right away (don't bring the admin window back).")
