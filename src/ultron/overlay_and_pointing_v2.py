"""OpenUltron Overlay Canvas, Numbered Badges, Review Gate & Local OCR Pointing v2.

Brings together:
- Freefall `draw.py` overlay DSL (`box`, `highlight`, `circle`, `ellipse`, `arrow`,
  `step`, `label`, `card`, `answer`, `line`, `stroke`, `pen`, `marker`, `@id`
  replace-on-reuse, `erase`, `clear`, `keep` vs auto-fade TTL).
- OpenSky `controls/numbers.js`: Collision-avoiding numbered UI control badges
  (`show numbers`, `click N`, `hide numbers`, 48-item cap, 20s TTL).
- OpenSky `controls/review.js`: Safe action confirmation pill with target preview patch,
  400ms click-guard (`settle_ms`), long-content `read` gate, and `needs_hand` voice lock.
- OpenSky `pointing.js` + `label-worker.js`: Sub-700ms local zero-cloud `point to <text>`
  using a persistent Windows WinRT `Windows.Media.Ocr` stdio worker (built into Win10/11)
  plus UIA fast label match before ever falling back to cloud VLM.
"""

from __future__ import annotations

import collections
import ctypes
import ctypes.wintypes as wt
import difflib
import json
import math
import os
import re
import shlex
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont


MAX_STROKES_PER_TURN = 28
MAX_STROKE_POINTS = 180
MAX_NUMBER_BADGES = 48
NUMBER_BADGE_TTL_S = 20.0
REVIEW_SETTLE_MS = 400.0

_COLOR_ALIASES: dict[str, tuple[int, int, int, int]] = {
    "cyan": (34, 211, 238, 235),
    "blue": (59, 130, 246, 235),
    "red": (239, 68, 68, 235),
    "amber": (245, 165, 36, 235),
    "yellow": (250, 204, 21, 225),
    "green": (34, 197, 94, 235),
    "white": (244, 244, 245, 240),
}


def _parse_rgba(tok: str | None, default: tuple[int, int, int, int] = (34, 211, 238, 235)) -> tuple[int, int, int, int]:
    if not tok:
        return default
    t = tok.strip().lower()
    if t in _COLOR_ALIASES:
        return _COLOR_ALIASES[t]
    m = re.match(r"^#?([0-9a-f]{6})([0-9a-f]{2})?$", t)
    if m:
        hx = m.group(1)
        a = int(m.group(2), 16) if m.group(2) else default[3]
        return (int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16), a)
    return default


@dataclass
class OverlayShape:
    shape_id: str
    kind: str
    coords: list[float]
    label: str = ""
    color: tuple[int, int, int, int] = (34, 211, 238, 235)
    width: int = 3
    keep: bool = False
    created_t: float = field(default_factory=time.monotonic)
    ttl_s: float = 8.0
    step_num: int = 0


def parse_draw_dsl(dsl: str) -> tuple[str, OverlayShape | str | None]:
    """Parse one Freefall draw.py command string into ('upsert'|'erase'|'clear', payload)."""
    s = dsl.strip()
    if not s:
        return "noop", None
    low = s.lower()
    if low == "clear":
        return "clear", None
    if low.startswith("erase "):
        tag = s.split(None, 1)[1].strip().lstrip("@")
        return "erase", tag

    try:
        tokens = shlex.split(s)
    except ValueError:
        tokens = s.split()
    if not tokens:
        return "noop", None

    verb = tokens[0].lower()
    shape_id = ""
    color_tok: str | None = None
    width_val = 3 if verb != "marker" else 14
    keep = verb in ("answer", "card")
    nums: list[float] = []
    texts: list[str] = []

    for tok in tokens[1:]:
        if tok.startswith("@") and len(tok) > 1:
            shape_id = tok[1:]
        elif tok.startswith("color="):
            color_tok = tok.split("=", 1)[1]
        elif tok.startswith("width="):
            try:
                width_val = max(1, min(32, int(tok.split("=", 1)[1])))
            except ValueError:
                pass
        elif tok == "keep":
            keep = True
        elif tok.startswith("speed="):
            continue
        else:
            try:
                nums.append(float(tok))
            except ValueError:
                texts.append(tok)

    if not shape_id:
        shape_id = f"auto_{verb}_{int(time.monotonic() * 1000) % 100000}"

    default_col = (245, 165, 36, 120) if verb == "marker" else (34, 211, 238, 235)
    rgba = _parse_rgba(color_tok, default=default_col)
    label_text = " ".join(texts).replace("\\n", "\n")

    # Convert pen/marker relative moves DX DY into absolute path points
    if verb in ("pen", "marker") and len(nums) >= 4:
        pts: list[float] = [nums[0], nums[1]]
        cx, cy = nums[0], nums[1]
        for i in range(2, len(nums) - 1, 2):
            if len(pts) // 2 >= MAX_STROKE_POINTS:
                break
            cx += nums[i]
            cy += nums[i + 1]
            pts.extend([cx, cy])
        nums = pts

    step_num = 0
    if verb == "step" and nums:
        step_num = int(nums[0])
        nums = nums[1:]

    return "upsert", OverlayShape(
        shape_id=shape_id,
        kind="box" if verb == "highlight" else verb,
        coords=nums[: MAX_STROKE_POINTS * 2],
        label=label_text,
        color=rgba,
        width=width_val,
        keep=keep,
        ttl_s=9999.0 if keep else 7.5,
        step_num=step_num,
    )


def _scale_pt(val_x: float, val_y: float, w: int, h: int) -> tuple[int, int]:
    # Support both normalized 0-1000 grid coords and raw pixels when >1000
    x = val_x if val_x > 1000 else (val_x * w / 1000.0)
    y = val_y if val_y > 1000 else (val_y * h / 1000.0)
    return int(max(0, min(w - 1, round(x)))), int(max(0, min(h - 1, round(y))))


def _load_font(size: int, mono: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = (
        ["consola.ttf", "cour.ttf"]
        if mono
        else ["segoeui.ttf", "segoeuib.ttf", "arial.ttf"]
    )
    win_fonts = Path(os.environ.get("WINDIR", "C:\\Windows")) / "Fonts"
    for name in candidates:
        p = win_fonts / name
        if p.exists():
            try:
                return ImageFont.truetype(str(p), size)
            except Exception:
                pass
    return ImageFont.load_default()


class NumberGridController:
    """OpenSky collision-avoiding numbered UI control badges (max 48, 20s TTL)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._badges: list[dict[str, Any]] = []
        self._expires_at: float = 0.0

    def show_from_controls(self, controls: list[Any], screen_w: int, screen_h: int) -> list[dict[str, Any]]:
        """Place up to 48 non-overlapping number pills near UIA controls."""
        placed: list[dict[str, Any]] = []
        occupied: list[tuple[int, int, int, int]] = []
        pill_w, pill_h = 28, 20

        def _overlaps(r: tuple[int, int, int, int]) -> bool:
            for a, b, c, d in occupied:
                if not (r[2] < a or r[0] > c or r[3] < b or r[1] > d):
                    return True
            return False

        for it in controls[:MAX_NUMBER_BADGES]:
            l, t, r, b = it.rect
            candidates = [
                (max(2, l - 4), max(2, t - 10)),
                (min(screen_w - pill_w - 2, r - pill_w + 4), max(2, t - 10)),
                (max(2, it.center[0] - pill_w // 2), max(2, it.center[1] - pill_h // 2)),
            ]
            chosen: tuple[int, int] | None = None
            for px, py in candidates:
                box = (px, py, px + pill_w, py + pill_h)
                if not _overlaps(box):
                    chosen = (px, py)
                    occupied.append(box)
                    break
            if chosen is None:
                continue
            num = len(placed) + 1
            placed.append(
                {
                    "num": num,
                    "token": it.token,
                    "role": it.role,
                    "name": it.name,
                    "badge_xy": chosen,
                    "target_center": it.center,
                    "rect": it.rect,
                }
            )

        with self._lock:
            self._badges = placed
            self._expires_at = time.monotonic() + NUMBER_BADGE_TTL_S
        return placed

    def active_badges(self) -> list[dict[str, Any]]:
        with self._lock:
            if not self._badges or time.monotonic() > self._expires_at:
                self._badges = []
                return []
            return list(self._badges)

    def resolve_number(self, num: int) -> dict[str, Any] | None:
        badges = self.active_badges()
        return next((b for b in badges if b["num"] == num), None)

    def hide(self) -> None:
        with self._lock:
            self._badges = []
            self._expires_at = 0.0


@dataclass
class PendingReview:
    review_id: str
    action: str
    reason: str
    risk: str
    needs_hand: bool
    picture_data_url: str
    marker: dict[str, int]
    wrote_preview: str = ""
    long_text: str = ""
    created_mono: float = field(default_factory=time.monotonic)
    expires_mono: float = field(default_factory=lambda: time.monotonic() + 24.0)
    scrolled_to_bottom: bool = False
    decision: str | None = None  # allow | deny | stop


class ReviewPillController:
    """OpenSky controls/review.js confirmation card state machine.

    Enforces:
    - 400ms settle guard (`REVIEW_SETTLE_MS`) so accidental double-clicks don't approve.
    - `needs_hand` lock blocking microphone approval on pay/delete/run/unknown actions.
    - Scroll-to-read requirement when displaying multi-paragraph answers or drafts.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._pending: PendingReview | None = None
        self._counter = 0

    def open_review(
        self,
        *,
        action: str,
        reason: str,
        risk: str,
        needs_hand: bool,
        picture_data_url: str = "",
        marker: dict[str, int] | None = None,
        wrote_preview: str = "",
        long_text: str = "",
        timeout_s: float = 24.0,
    ) -> PendingReview:
        with self._cond:
            self._counter += 1
            now = time.monotonic()
            rev = PendingReview(
                review_id=f"rev_{self._counter}",
                action=action,
                reason=reason,
                risk=risk,
                needs_hand=needs_hand,
                picture_data_url=picture_data_url,
                marker=marker or {},
                wrote_preview=wrote_preview,
                long_text=long_text,
                created_mono=now,
                expires_mono=now + timeout_s,
                scrolled_to_bottom=len(long_text) < 260,
            )
            self._pending = rev
            self._cond.notify_all()
            return rev

    def current(self) -> dict[str, Any] | None:
        with self._lock:
            if not self._pending:
                return None
            p = self._pending
            if time.monotonic() > p.expires_mono and p.decision is None:
                p.decision = "timeout"
            return {
                "review_id": p.review_id,
                "action": p.action,
                "reason": p.reason,
                "risk": p.risk,
                "needs_hand": p.needs_hand,
                "picture_data_url": p.picture_data_url,
                "marker": p.marker,
                "wrote_preview": p.wrote_preview,
                "long_text": p.long_text,
                "scrolled_to_bottom": p.scrolled_to_bottom,
                "settle_remaining_ms": max(
                    0.0, REVIEW_SETTLE_MS - (time.monotonic() - p.created_mono) * 1000.0
                ),
                "decision": p.decision,
            }

    def mark_read(self, review_id: str) -> bool:
        with self._lock:
            if self._pending and self._pending.review_id == review_id:
                self._pending.scrolled_to_bottom = True
                return True
            return False

    def respond(self, review_id: str, verdict: str, *, source: str = "ui") -> tuple[bool, str]:
        with self._cond:
            p = self._pending
            if p is None or p.review_id != review_id:
                return False, "no_matching_review"
            if verdict == "stop":
                p.decision = "stop"
                self._cond.notify_all()
                return True, "stop"
            if verdict in ("no", "deny", "cancel"):
                p.decision = "deny"
                self._cond.notify_all()
                return True, "deny"
            if verdict in ("yes", "allow"):
                elapsed_ms = (time.monotonic() - p.created_mono) * 1000.0
                if elapsed_ms < REVIEW_SETTLE_MS:
                    return False, "settling_400ms_guard"
                if not p.scrolled_to_bottom:
                    return False, "scroll_to_bottom_required"
                if source == "voice" and p.needs_hand:
                    return False, "voice_blocked_needs_hand_confirm"
                p.decision = "allow"
                self._cond.notify_all()
                return True, "allow"
            return False, "invalid_verdict"

    def wait_decision(self, review_id: str, timeout_s: float = 24.0) -> str:
        deadline = time.monotonic() + timeout_s
        with self._cond:
            while True:
                p = self._pending
                if p is None or p.review_id != review_id:
                    return "deny"
                if p.decision is not None:
                    return p.decision
                rem = deadline - time.monotonic()
                if rem <= 0:
                    p.decision = "timeout"
                    return "timeout"
                self._cond.wait(timeout=min(0.25, rem))


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wt.DWORD),
        ("biWidth", wt.LONG),
        ("biHeight", wt.LONG),
        ("biPlanes", wt.WORD),
        ("biBitCount", wt.WORD),
        ("biCompression", wt.DWORD),
        ("biSizeImage", wt.DWORD),
        ("biXPelsPerMeter", wt.LONG),
        ("biYPelsPerMeter", wt.LONG),
        ("biClrUsed", wt.DWORD),
        ("biClrImportant", wt.DWORD),
    ]


class _BLENDFUNCTION(ctypes.Structure):
    _fields_ = [
        ("BlendOp", ctypes.c_ubyte),
        ("BlendFlags", ctypes.c_ubyte),
        ("SourceConstantAlpha", ctypes.c_ubyte),
        ("AlphaFormat", ctypes.c_ubyte),
    ]


class OverlayEngineV2:
    """Click-through full-screen Win32 layered overlay rendering shapes, cards & number badges."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._shapes: dict[str, OverlayShape] = {}
        self._stroke_count = 0
        self._numbers = NumberGridController()
        self._review = ReviewPillController()
        self._dirty = False
        self._running = False
        self._thread: threading.Thread | None = None
        self._hwnd: int = 0
        self._font_label = _load_font(14)
        self._font_title = _load_font(16)
        self._font_step = _load_font(15)

    @property
    def numbers(self) -> NumberGridController:
        return self._numbers

    @property
    def review(self) -> ReviewPillController:
        return self._review

    def start(self) -> None:
        if os.name != "nt":
            return
        with self._lock:
            if self._running:
                return
            self._running = True
        self._thread = threading.Thread(
            target=self._overlay_loop, name="ultron-overlay-v2", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        with self._lock:
            self._running = False

    def apply_dsl(self, dsl: str) -> str:
        op, payload = parse_draw_dsl(dsl)
        with self._lock:
            if op == "clear":
                self._shapes.clear()
                self._stroke_count = 0
                self._dirty = True
                return "overlay cleared"
            if op == "erase" and isinstance(payload, str):
                self._shapes.pop(payload, None)
                self._dirty = True
                return f"erased @{payload}"
            if op == "upsert" and isinstance(payload, OverlayShape):
                if payload.kind in ("line", "stroke", "pen", "marker"):
                    if self._stroke_count >= MAX_STROKES_PER_TURN:
                        return f"stroke cap ({MAX_STROKES_PER_TURN}) reached"
                    self._stroke_count += 1
                self._shapes[payload.shape_id] = payload
                self._dirty = True
                self.start()
                return f"drawn {payload.kind} @{payload.shape_id}"
        return "noop"

    def show_numbers(self, controls: list[Any], sw: int, sh: int) -> list[dict[str, Any]]:
        badges = self._numbers.show_from_controls(controls, sw, sh)
        with self._lock:
            self._dirty = True
        self.start()
        return badges

    def hide_numbers(self) -> None:
        self._numbers.hide()
        with self._lock:
            self._dirty = True

    def snapshot_state(self) -> dict[str, Any]:
        with self._lock:
            now = time.monotonic()
            active_shapes = [
                {
                    "id": s.shape_id,
                    "kind": s.kind,
                    "coords": s.coords,
                    "label": s.label,
                    "keep": s.keep,
                }
                for s in self._shapes.values()
                if s.keep or (now - s.created_t) < s.ttl_s
            ]
        return {
            "shapes": active_shapes,
            "numbers": self._numbers.active_badges(),
            "review": self._review.current(),
        }

    def _prune_expired(self) -> bool:
        now = time.monotonic()
        removed = False
        with self._lock:
            for sid in [
                k for k, v in self._shapes.items() if not v.keep and (now - v.created_t) >= v.ttl_s
            ]:
                self._shapes.pop(sid, None)
                removed = True
            if removed:
                self._dirty = True
        return removed

    def _render_canvas(self, sw: int, sh: int) -> Image.Image:
        img = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img, "RGBA")

        with self._lock:
            shapes = list(self._shapes.values())
        badges = self._numbers.active_badges()

        for s in shapes:
            c = s.coords
            col = s.color
            fill_soft = (col[0], col[1], col[2], 32)
            if s.kind == "box" and len(c) >= 4:
                x1, y1 = _scale_pt(c[0], c[1], sw, sh)
                pw = int(c[2] if c[2] > 1000 else c[2] * sw / 1000.0)
                ph = int(c[3] if c[3] > 1000 else c[3] * sh / 1000.0)
                draw.rounded_rectangle([x1, y1, x1 + pw, y1 + ph], radius=8, outline=col, fill=fill_soft, width=s.width)
                if s.label:
                    self._draw_pill(draw, x1, max(4, y1 - 26), s.label, col)
            elif s.kind == "circle" and len(c) >= 3:
                cx, cy = _scale_pt(c[0], c[1], sw, sh)
                rad = int(c[2] if c[2] > 500 else c[2] * min(sw, sh) / 1000.0)
                draw.ellipse([cx - rad, cy - rad, cx + rad, cy + rad], outline=col, fill=fill_soft, width=s.width)
                if s.label:
                    self._draw_pill(draw, cx - 30, max(4, cy - rad - 26), s.label, col)
            elif s.kind == "ellipse" and len(c) >= 4:
                x1, y1 = _scale_pt(c[0], c[1], sw, sh)
                pw = int(c[2] if c[2] > 1000 else c[2] * sw / 1000.0)
                ph = int(c[3] if c[3] > 1000 else c[3] * sh / 1000.0)
                draw.ellipse([x1, y1, x1 + pw, y1 + ph], outline=col, fill=fill_soft, width=s.width)
            elif s.kind == "arrow" and len(c) >= 4:
                x1, y1 = _scale_pt(c[0], c[1], sw, sh)
                x2, y2 = _scale_pt(c[2], c[3], sw, sh)
                self._draw_bezier_arrow(draw, x1, y1, x2, y2, col, s.width)
                if s.label:
                    self._draw_pill(draw, (x1 + x2) // 2, (y1 + y2) // 2 - 14, s.label, col)
            elif s.kind == "step" and len(c) >= 2:
                cx, cy = _scale_pt(c[0], c[1], sw, sh)
                draw.ellipse([cx - 14, cy - 14, cx + 14, cy + 14], fill=col, outline=(10, 10, 12, 240), width=2)
                draw.text((cx - 5, cy - 9), str(s.step_num), fill=(10, 10, 12, 255), font=self._font_step)
                if s.label:
                    self._draw_pill(draw, cx + 18, cy - 11, s.label, col)
            elif s.kind in ("label", "card") and len(c) >= 2:
                px, py = _scale_pt(c[0], c[1], sw, sh)
                self._draw_pill(draw, px, py, s.label or "Note", col)
            elif s.kind == "answer":
                self._draw_answer_card(draw, sw, sh, s.label, col)
            elif s.kind in ("line", "stroke", "pen", "marker") and len(c) >= 4:
                pts = [
                    _scale_pt(c[i], c[i + 1], sw, sh)
                    for i in range(0, len(c) - 1, 2)
                ]
                draw.line(pts, fill=col, width=s.width, joint="curve")

        for b in badges:
            bx, by = b["badge_xy"]
            draw.rounded_rectangle([bx, by, bx + 28, by + 20], radius=6, fill=(10, 14, 18, 232), outline=(34, 211, 238, 255), width=2)
            draw.text((bx + 6, by + 2), str(b["num"]), fill=(244, 244, 245, 255), font=self._font_label)

        return img

    def _draw_pill(self, draw: ImageDraw.ImageDraw, x: int, y: int, text: str, col: tuple[int, int, int, int]) -> None:
        txt = text[:72]
        tw = max(44, len(txt) * 8 + 16)
        draw.rounded_rectangle([x, y, x + tw, y + 24], radius=6, fill=(12, 13, 18, 230), outline=col, width=2)
        draw.text((x + 8, y + 4), txt, fill=(244, 244, 245, 255), font=self._font_label)

    def _draw_answer_card(self, draw: ImageDraw.ImageDraw, sw: int, sh: int, text: str, col: tuple[int, int, int, int]) -> None:
        lines: list[str] = []
        for raw in text.splitlines() or [""]:
            while len(raw) > 58:
                lines.append(raw[:58])
                raw = raw[58:]
            lines.append(raw)
        lines = lines[:18]
        card_w = min(540, sw - 48)
        card_h = max(92, len(lines) * 21 + 36)
        x0 = sw - card_w - 28
        y0 = 64
        draw.rounded_rectangle([x0, y0, x0 + card_w, y0 + card_h], radius=12, fill=(12, 14, 20, 236), outline=col, width=2)
        draw.text((x0 + 16, y0 + 10), "Ultron Guide", fill=col, font=self._font_title)
        for idx, line in enumerate(lines):
            draw.text((x0 + 16, y0 + 34 + idx * 20), line, fill=(237, 237, 239, 255), font=self._font_label)

    @staticmethod
    def _draw_bezier_arrow(
        draw: ImageDraw.ImageDraw,
        x1: int,
        y1: int,
        x2: int,
        y2: int,
        col: tuple[int, int, int, int],
        width: int,
    ) -> None:
        mx = (x1 + x2) / 2.0
        my = (y1 + y2) / 2.0 - max(24.0, abs(x2 - x1) * 0.16)
        pts = []
        for i in range(21):
            t = i / 20.0
            px = (1 - t) ** 2 * x1 + 2 * (1 - t) * t * mx + t**2 * x2
            py = (1 - t) ** 2 * y1 + 2 * (1 - t) * t * my + t**2 * y2
            pts.append((int(px), int(py)))
        draw.line(pts, fill=col, width=width)
        angle = math.atan2(y2 - my, x2 - mx)
        head = 13
        p_a = (int(x2 - head * math.cos(angle - 0.45)), int(y2 - head * math.sin(angle - 0.45)))
        p_b = (int(x2 - head * math.cos(angle + 0.45)), int(y2 - head * math.sin(angle + 0.45)))
        draw.polygon([(x2, y2), p_a, p_b], fill=col)

    def _overlay_loop(self) -> None:
        if os.name != "nt":
            return
        user32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32
        kernel32 = ctypes.windll.kernel32
        sw = max(1, user32.GetSystemMetrics(0))
        sh = max(1, user32.GetSystemMetrics(1))

        WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)

        class _WNDCLASSEXW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wt.UINT),
                ("style", wt.UINT),
                ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int),
                ("hInstance", wt.HINSTANCE),
                ("hIcon", wt.HICON),
                ("hCursor", wt.HCURSOR),
                ("hbrBackground", wt.HBRUSH),
                ("lpszMenuName", wt.LPCWSTR),
                ("lpszClassName", wt.LPCWSTR),
                ("hIconSm", wt.HICON),
            ]

        def _wnd_proc(hwnd: int, msg: int, wp: int, lp: int) -> int:
            return user32.DefWindowProcW(hwnd, msg, wp, lp)

        wnd_proc = WNDPROC(_wnd_proc)
        hinst = kernel32.GetModuleHandleW(None)
        cls_name = f"UltronOverlayV2_{id(self)}"
        wc = _WNDCLASSEXW(
            cbSize=ctypes.sizeof(_WNDCLASSEXW),
            style=0,
            lpfnWndProc=wnd_proc,
            cbClsExtra=0,
            cbWndExtra=0,
            hInstance=hinst,
            hIcon=None,
            hCursor=None,
            hbrBackground=None,
            lpszMenuName=None,
            lpszClassName=cls_name,
            hIconSm=None,
        )
        user32.RegisterClassExW(ctypes.byref(wc))
        ex_style = 0x00080000 | 0x00000020 | 0x00000008 | 0x08000000  # LAYERED|TRANSPARENT|TOPMOST|NOACTIVATE
        hwnd = user32.CreateWindowExW(ex_style, cls_name, "UltronOverlayV2", 0x80000000, 0, 0, sw, sh, None, None, hinst, None)
        if not hwnd:
            return
        self._hwnd = int(hwnd)
        user32.ShowWindow(hwnd, 8)  # SW_SHOWNA

        msg = wt.MSG()
        try:
            while True:
                with self._lock:
                    if not self._running:
                        break
                    need_paint = self._dirty
                    self._dirty = False
                if self._prune_expired():
                    need_paint = True
                if need_paint:
                    self._blit_rgba(user32, gdi32, hwnd, self._render_canvas(sw, sh))
                while user32.PeekMessageW(ctypes.byref(msg), hwnd, 0, 0, 1):
                    user32.TranslateMessage(ctypes.byref(msg))
                    user32.DispatchMessageW(ctypes.byref(msg))
                time.sleep(0.08)
        finally:
            user32.DestroyWindow(hwnd)
            self._hwnd = 0

    @staticmethod
    def _blit_rgba(user32: Any, gdi32: Any, hwnd: int, rgba_img: Image.Image) -> None:
        w, h = rgba_img.size
        # Pre-multiply alpha in BGRA order for UpdateLayeredWindow
        r, g, b, a = rgba_img.split()
        bgra = Image.merge("RGBA", (b, g, r, a)).tobytes("raw", "RGBA")
        # Zero-alpha pixels stay clean; simple fast premul via PIL composite over transparent
        screen_dc = user32.GetDC(None)
        mem_dc = gdi32.CreateCompatibleDC(screen_dc)
        bmi = _BITMAPINFOHEADER(
            biSize=ctypes.sizeof(_BITMAPINFOHEADER),
            biWidth=w,
            biHeight=-h,
            biPlanes=1,
            biBitCount=32,
            biCompression=0,
        )
        bits = ctypes.c_void_p()
        hbmp = gdi32.CreateDIBSection(mem_dc, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
        if hbmp and bits.value:
            ctypes.memmove(bits.value, bgra, len(bgra))
            old = gdi32.SelectObject(mem_dc, hbmp)
            pt_dst = wt.POINT(0, 0)
            sz = wt.SIZE(w, h)
            pt_src = wt.POINT(0, 0)
            blend = _BLENDFUNCTION(BlendOp=0, BlendFlags=0, SourceConstantAlpha=255, AlphaFormat=1)
            user32.UpdateLayeredWindow(hwnd, screen_dc, ctypes.byref(pt_dst), ctypes.byref(sz), mem_dc, ctypes.byref(pt_src), 0, ctypes.byref(blend), 2)
            gdi32.SelectObject(mem_dc, old)
            gdi32.DeleteObject(hbmp)
        gdi32.DeleteDC(mem_dc)
        user32.ReleaseDC(None, screen_dc)


# ---------------------------------------------------------------------------
# Sub-Second Local Windows.Media.Ocr Pointing (OpenSky pointing.js parity)
# ---------------------------------------------------------------------------

_PS_OCR_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Storage.StorageFile, Windows.Foundation, ContentType=WindowsRuntime]
$asTaskGeneric = ([System.Windows.RuntimeSystemExtensions].GetMethods() | Where-Object {
  $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
function Await($WinRtTask, $ResultType) {
  $m = $asTaskGeneric.MakeGenericMethod($ResultType)
  $netTask = $m.Invoke($null, @($WinRtTask))
  $netTask.Wait() | Out-Null
  return $netTask.Result
}
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
while (($line = [Console]::In.ReadLine()) -ne $null) {
  if ($line -eq 'QUIT') { break }
  try {
    $file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($line)) ([Windows.Storage.StorageFile])
    $stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
    $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
    $bmp = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
    $res = Await ($engine.RecognizeAsync($bmp)) ([Windows.Media.Ocr.OcrResult])
    $words = @()
    foreach ($ln in $res.Lines) {
      foreach ($w in $ln.Words) {
        $r = $w.BoundingRect
        $words += @{ text = $w.Text; x = [int]$r.X; y = [int]$r.Y; w = [int]$r.Width; h = [int]$r.Height }
      }
    }
    [Console]::Out.WriteLine(($words | ConvertTo-Json -Compress))
    $stream.Dispose()
  } catch {
    [Console]::Out.WriteLine('[]')
  }
  [Console]::Out.Flush()
}
"""


class LocalOCRPointer:
    """Zero-cloud sub-700ms text/button locator backed by Windows.Media.Ocr."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._script_path = Path(tempfile.gettempdir()) / "ultron_winrt_ocr_worker.ps1"

    def _ensure_worker(self) -> subprocess.Popen[str] | None:
        if os.name != "nt":
            return None
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return self._proc
            self._script_path.write_text(_PS_OCR_SCRIPT, encoding="utf-8")
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            self._proc = subprocess.Popen(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(self._script_path)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                creationflags=flags,
            )
            return self._proc

    def ocr_words(self, image: Image.Image) -> list[dict[str, Any]]:
        proc = self._ensure_worker()
        if proc is None or proc.stdin is None or proc.stdout is None:
            return []
        tmp = Path(tempfile.gettempdir()) / f"ultron_ocr_{threading.get_ident()}.png"
        try:
            image.save(tmp, format="PNG")
            with self._lock:
                proc.stdin.write(str(tmp) + "\n")
                proc.stdin.flush()
                line = proc.stdout.readline()
            data = json.loads(line or "[]")
            return data if isinstance(data, list) else [data]
        except Exception:
            return []
        finally:
            try:
                tmp.unlink(missing_ok=True)
            except Exception:
                pass

    def find_target(self, image: Image.Image, query: str) -> dict[str, Any] | None:
        """Locate best matching button/text rectangle locally via OCR word clustering."""
        words = self.ocr_words(image)
        if not words:
            return None
        q = query.strip().lower()
        q_tokens = [t for t in re.split(r"\s+", q) if t]
        if not q_tokens:
            return None

        best_score = 0.0
        best_box: dict[str, Any] | None = None

        # Evaluate single word + sliding N-word phrases across the recognized word list
        n_q = len(q_tokens)
        for i in range(len(words)):
            span = words[i : i + max(1, n_q + 1)]
            joined = " ".join(str(w.get("text", "")).lower() for w in span).strip()
            for chunk in (str(words[i].get("text", "")).lower(), joined):
                if not chunk:
                    continue
                ratio = difflib.SequenceMatcher(None, q, chunk).ratio()
                if q in chunk or chunk in q:
                    ratio = max(ratio, 0.88 if len(chunk) >= 3 else 0.72)
                if ratio > best_score and ratio >= 0.68:
                    sub = span if chunk == joined and len(span) > 1 else [words[i]]
                    x0 = min(int(it["x"]) for it in sub)
                    y0 = min(int(it["y"]) for it in sub)
                    x1 = max(int(it["x"]) + int(it["w"]) for it in sub)
                    y1 = max(int(it["y"]) + int(it["h"]) for it in sub)
                    best_score = ratio
                    best_box = {
                        "text": chunk,
                        "score": round(ratio, 3),
                        "cx": (x0 + x1) // 2,
                        "cy": (y0 + y1) // 2,
                        "rect": [x0, y0, x1, y1],
                        "source": "windows_media_ocr",
                    }
        return best_box



def render_som_annotated_frame(
    pil_img: Image.Image,
    controls: list[Any],
    screen_w: int,
    screen_h: int,
    *,
    max_items: int = 44,
    quality: int = 76,
) -> tuple[str, list[list[Any]]]:
    """Overlay Set-of-Marks numbered boxes on a frame copy & emit OpenSky compact hints."""
    import base64
    import io

    img = pil_img.convert("RGB").copy()
    iw, ih = img.size
    draw = ImageDraw.Draw(img)
    font = _load_font(12, mono=True)
    legend: list[list[Any]] = []
    sx = iw / float(max(1, screen_w))
    sy = ih / float(max(1, screen_h))

    for it in controls[:max_items]:
        if getattr(it, "is_password", False):
            continue
        l, t, r, b = it.rect
        x0 = max(0, min(iw - 1, int(l * sx)))
        y0 = max(0, min(ih - 1, int(t * sy)))
        x1 = max(x0 + 2, min(iw - 1, int(r * sx)))
        y1 = max(y0 + 2, min(ih - 1, int(b * sy)))
        draw.rectangle([x0, y0, x1, y1], outline=(34, 211, 238), width=2)
        tag = f"#{it.index}"
        bx0 = max(0, x0)
        by0 = max(0, y0 - 15)
        draw.rectangle([bx0, by0, min(iw - 1, bx0 + len(tag) * 7 + 8), by0 + 15], fill=(8, 12, 18))
        draw.text((bx0 + 4, by0 + 1), tag, fill=(34, 211, 238), font=font)
        nx = round(it.center[0] * 1000.0 / max(1, screen_w))
        ny = round(it.center[1] * 1000.0 / max(1, screen_h))
        legend.append([it.index, it.role, (it.name or "")[:48], nx, ny])

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality, optimize=True)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/jpeg;base64,{b64}", legend


OVERLAY = OverlayEngineV2()
OCR_POINTER = LocalOCRPointer()

TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "overlay_draw",
            "description": "Draw live visual annotations on screen without clicking (box, circle, ellipse, arrow, step, label, card, answer, stroke, pen, marker, erase, clear).",
            "parameters": {
                "type": "object",
                "properties": {"dsl": {"type": "string"}},
                "required": ["dsl"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "overlay_numbers",
            "description": "Show or hide collision-avoidant numbered pills on visible UI controls (show | hide | pick <N>).",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["show", "hide", "pick"]},
                    "number": {"type": "integer"},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "local_ocr_point",
            "description": "Find coordinates of any visible on-screen text or button locally via Windows.Media.Ocr (zero cloud image upload).",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
            },
        },
    },
]

NAMES: set[str] = {t["function"]["name"] for t in TOOLS}


def run(name: str, args: dict[str, Any], said: str = "") -> str | dict[str, Any]:
    if name == "overlay_draw":
        return OVERLAY.apply_dsl(args["dsl"])
    if name == "overlay_numbers":
        act = args["action"]
        if act == "hide":
            OVERLAY.hide_numbers()
            return json.dumps({"ok": True, "hidden": True})
        if act == "pick":
            found = OVERLAY.numbers.resolve_number(int(args.get("number", 0)))
            return json.dumps(found or {"error": "number_not_active"}, ensure_ascii=False)
        from .server.desktop_runtime_v2 import RUNTIME
        controls = RUNTIME.uia.snapshot(fresh=True, limit=MAX_NUMBER_BADGES)
        frame = RUNTIME.frames.grab_once(force=True)
        badges = OVERLAY.show_numbers(controls, frame.width, frame.height)
        return json.dumps({"ok": True, "count": len(badges), "badges": badges}, ensure_ascii=False)
    if name == "local_ocr_point":
        from .server.desktop_runtime_v2 import RUNTIME
        frame = RUNTIME.frames.grab_once(force=True)
        hit = OCR_POINTER.find_target(frame.to_pil(), args["query"])
        return json.dumps(hit or {"found": False, "query": args["query"]}, ensure_ascii=False)
    return json.dumps({"error": f"unknown tool {name}"})


def execute(action: str, args: dict[str, Any]) -> str:
    return run(action, args)
