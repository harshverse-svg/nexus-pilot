"""Pilot's floating AI cursor on screen (Windows): a small click-through, always-on-top
layered window that follows desktop_control.CURSOR and draws it with cursor_render.

It runs in the server process, where the clicks happen, in its own thread, so it reads
the cursor state directly. Per-pixel alpha through UpdateLayeredWindow, so the glow and
the chip blend over any app. It never takes focus and clicks go straight through it.
ponytail: one window that moves with the dart; a target bigger than it is clipped.
"""

from __future__ import annotations

import collections
import ctypes
import ctypes.wintypes as w
import logging
import threading
import time

import numpy as np
from PIL import Image

from ultron import cursor_render as cr

logger = logging.getLogger(__name__)

BOX = (560, 240)  # the window, at 100 % scale
TIP = (70, 60)  # where the dart's tip sits inside it
LINGER_S = 2.5  # the "done" chip stays this long after a run
_thread: threading.Thread | None = None


class _BMI(ctypes.Structure):  # BITMAPINFOHEADER (no colour table for 32-bit)
    _fields_ = [
        ("size", w.DWORD),
        ("width", w.LONG),
        ("height", w.LONG),
        ("planes", w.WORD),
        ("bits", w.WORD),
        ("compression", w.DWORD),
        ("image_size", w.DWORD),
        ("xppm", w.LONG),
        ("yppm", w.LONG),
        ("used", w.DWORD),
        ("important", w.DWORD),
    ]


class _Blend(ctypes.Structure):
    _fields_ = [
        ("op", ctypes.c_byte),
        ("flags", ctypes.c_byte),
        ("alpha", ctypes.c_ubyte),
        ("format", ctypes.c_byte),
    ]


def start() -> None:
    """Start the overlay thread once; it shows itself only while Pilot works."""
    global _thread
    if _thread is None or not _thread.is_alive():
        _thread = threading.Thread(target=_run, daemon=True, name="pilot-cursor")
        _thread.start()


def _visible() -> bool:
    from ultron.server import desktop_control as dc
    from ultron.server import pilot_mode

    c = dc.CURSOR
    return (
        pilot_mode.STATE["on"]
        and not c["hidden"]
        and (pilot_mode._RUN.locked() or time.time() < c["linger"])
    )


def _run() -> None:
    try:
        _loop()
    except Exception:  # never take the server down for a drawing problem
        logger.warning("Pilot cursor stopped", exc_info=True)


def _loop() -> None:  # noqa: PLR0915
    from ultron.server import desktop_control as dc

    u32, g32 = ctypes.windll.user32, ctypes.windll.gdi32
    u32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))  # real pixels, like UIA
    ex = (
        0x80000 | 0x20 | 0x8 | 0x80 | 0x08000000
    )  # layered, click-through, topmost, tool, no-activate
    u32.CreateWindowExW.restype = w.HWND
    hwnd = u32.CreateWindowExW(
        ex, "STATIC", None, 0x80000000, 0, 0, 1, 1, None, None, None, None
    )
    k = (u32.GetDpiForWindow(hwnd) or 96) / 96
    bw, bh = round(BOX[0] * k), round(BOX[1] * k)
    tx, ty = TIP[0] * k, TIP[1] * k

    screen = u32.GetDC(None)
    mem = g32.CreateCompatibleDC(screen)
    bmi = _BMI(ctypes.sizeof(_BMI), bw, -bh, 1, 32, 0, 0, 0, 0, 0, 0)  # top-down
    bits = ctypes.c_void_p()
    g32.CreateDIBSection.restype = w.HBITMAP
    dib = g32.CreateDIBSection(mem, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
    g32.SelectObject(mem, dib)
    blend = _Blend(0, 0, 255, 1)  # AC_SRC_ALPHA: per-pixel
    size, origin = w.SIZE(bw, bh), w.POINT(0, 0)

    trail: collections.deque[tuple[float, float]] = collections.deque(maxlen=14)
    shown = False
    msg = w.MSG()
    while True:
        while u32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
            u32.TranslateMessage(ctypes.byref(msg))
            u32.DispatchMessageW(ctypes.byref(msg))
        if not _visible():
            if shown:
                u32.ShowWindow(hwnd, 0)
                shown = False
                trail.clear()
            time.sleep(0.05)
            continue

        c, now = dc.CURSOR, time.time()
        x, y = c["x"], c["y"]
        if not trail or trail[-1] != (x, y):
            trail.append((x, y))
        elif len(trail) > 1:
            trail.popleft()  # still: the trail shrinks away
        ripple = (now - c["click_t"]) / 0.45
        ripple = ripple if 0 <= ripple <= 1 else -1.0
        state = c["state"]
        if state == "click" and ripple < 0:
            state = "idle"
        target = c["target"]
        lock = min(1.0, (now - c["target_t"]) / 0.25) if target else 0.0

        ox, oy = x - tx, y - ty  # the window's top-left on screen
        img = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
        cr.draw_overlay(
            img,
            k,
            tip=(tx, ty),
            state=state,
            t=now,
            trail=[(px - ox, py - oy) for px, py in list(trail)[:-1]],
            target=target
            and tuple(v - o for v, o in zip(target, (ox, oy, ox, oy), strict=True)),
            lock=lock,
            ripple=ripple,
            label=c["label"],
            verb=c["verb"],
            step=c["step"],
            typed=c["typed"],
        )
        a = np.asarray(img, dtype=np.uint16)
        alpha = a[..., 3:4]
        bgra = np.concatenate([a[..., 2::-1] * alpha // 255, alpha], axis=2).astype(
            np.uint8
        )
        ctypes.memmove(bits, bgra.tobytes(), bw * bh * 4)
        pos = w.POINT(round(ox), round(oy))
        u32.UpdateLayeredWindow(
            hwnd,
            screen,
            ctypes.byref(pos),
            ctypes.byref(size),
            mem,
            ctypes.byref(origin),
            0,
            ctypes.byref(blend),
            2,
        )
        if not shown:
            u32.ShowWindow(hwnd, 8)  # SW_SHOWNA: show without taking focus
            shown = True
        moving = state in ("flying", "click", "thinking") or len(trail) > 1
        time.sleep(1 / 60 if moving else 1 / 20)
