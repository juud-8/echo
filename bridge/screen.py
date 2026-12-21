"""Screen stream: primary monitor -> downscaled JPEG, only when it changed.

Frames go out at the subscribed fps when the screen changes, and at most one
frame every 5 s while nothing changes.
"""

from __future__ import annotations

import io

import mss
from PIL import Image, ImageChops, ImageStat

HEARTBEAT_S = 5.0
CHANGE_THRESHOLD = 0.6  # mean abs diff (0..255) of a small grayscale thumbnail


class Grabber:
    """Not thread-safe; use from one worker thread at a time."""

    def __init__(self):
        self._sct = None
        self._thumb: Image.Image | None = None

    def close(self):
        if self._sct is not None:
            self._sct.close()
            self._sct = None

    def grab(self, max_width: int, quality: int = 60, force: bool = False) -> bytes | None:
        """JPEG bytes of the primary monitor, or None when unchanged (unless force)."""
        if self._sct is None:
            self._sct = mss.mss()
        mon = self._sct.monitors[1]
        shot = self._sct.grab(mon)
        img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
        thumb = img.resize((96, 54), Image.Resampling.BILINEAR).convert("L")
        changed = True
        if self._thumb is not None:
            diff = ImageStat.Stat(ImageChops.difference(thumb, self._thumb)).mean[0]
            changed = diff >= CHANGE_THRESHOLD
        if not changed and not force:
            return None
        self._thumb = thumb
        if img.width > max_width:
            h = round(img.height * max_width / img.width)
            img = img.resize((max_width, h), Image.Resampling.BILINEAR)
        out = io.BytesIO()
        img.save(out, "JPEG", quality=quality, optimize=False)
        return out.getvalue()
