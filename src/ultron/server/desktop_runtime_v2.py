"""OpenUltron Desktop Runtime v2 — Unified 4-Mode Execution, Telemetry & Capture Engine.

Synthesizes and upgrades the desktop control subsystems from Freefall and OpenSky
directly onto OpenUltron's existing FastAPI + Python/Win32 + NVIDIA NIM / Ollama stack:

1. Four Execution Modes (Freefall protocol + OpenSky controls):
   - dry-run: Resolve targets, compute rects, run SafetyGate/CostEvaluator, emit
     live telemetry & preview markers without injecting any OS events.
   - background: Direct UIA Patterns (Invoke/Toggle/SelectionItem/ExpandCollapse/Value)
     + Win32 PostMessageW targeting HWNDs without moving the user's cursor or
     stealing foreground focus.
   - drive: Full DPI-aware SendInput tagged with OUR_TAG (dwExtraInfo) so
     Ultron's own hooks distinguish human takeover from agent actions, with glide + click
     PatchGuard pixel verification and TYPE_GAP_S = 0.015 reliability pacing.
   - guide: Patient visual instructor mode; blocks all OS clicks/keys/typing and routes
     drawing, spotlight, step badges, arrows, and answer cards to OverlayEngineV2.

2. Continuous Change-Gated Vision (FrameRing + ChangeGate):
   - Captures Windows displays via mss (when installed) or PIL.ImageGrab.
   - Scans active UIA IsPassword bounding boxes and masks them out before storage.
   - Optional Private App Masking: blacks out all pixels outside a bound PID's windows.
   - Adaptive 96x60 luma-MAD ChangeGate with idle heartbeat & post-action burst fps.
   - Clock-aligned wait_change_after links each action dispatch to real screen response.

3. Six-Clock Performance Telemetry (SessionClock, ActionTiming):
   - Tracks observation, transport, inference, dispatch, app_response,
     feedback, plus line (command generation duration) to JSONL + p50/p95 stats.

4. Low-Level Takeover Protection (Win32InterruptGuard):
   - Dedicated Win32 WH_KEYBOARD_LL & WH_MOUSE_LL hook pump thread ignoring
     OUR_TAG and Windows gamepad VK codes (0xC3..0xDA), with configurable
     assistive pointer drift modes (sensitive, standard, controller).

Integration contract:
   Exposes TOOLS, NAMES, run(name, args, said), execute(action, args)
   for ultron_brain._modules(), plus RUNTIME singleton for pilot_mode.py
   and live_mcp_and_bridge_v2.py.
"""

from __future__ import annotations

import base64
import collections
import ctypes
import ctypes.wintypes as wt
import hashlib
import io
import json
import math
import os
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from ultron.core.paths import get_config_dir
from typing import Any, Callable, Literal

import numpy as np
from PIL import Image, ImageDraw, ImageGrab

try:
    import mss  # type: ignore
except ImportError:
    mss = None

try:
    import uiautomation as auto  # type: ignore
except ImportError:
    auto = None


ExecutionMode = Literal["dry-run", "background", "drive", "guide"]
DriftMode = Literal["sensitive", "standard", "controller"]

OUR_TAG = 0x554C5452
TYPE_GAP_S = 0.015

_VK_GAMEPAD_MIN = 0xC3
_VK_GAMEPAD_MAX = 0xDA

_DRIFT_THRESHOLDS: dict[DriftMode, dict[str, float]] = {
    "sensitive": {"px": 5.0, "drift_px_per_s": 0.0, "max_drift_px": 5.0},
    "standard": {"px": 10.0, "drift_px_per_s": 0.0, "max_drift_px": 10.0},
    "controller": {"px": 16.0, "drift_px_per_s": 25.0, "max_drift_px": 64.0},
}

_TEXT_ROLES = frozenset(
    {
        "edit",
        "document",
        "combobox",
        "search",
        "textbox",
        "text field",
        "text area",
        "password",
    }
)

_CLOCK_NAMES = (
    "observation",
    "transport",
    "inference",
    "dispatch",
    "app_response",
    "feedback",
)


def _enable_per_monitor_dpi() -> None:
    """Enable Per-Monitor V2 DPI awareness on Windows (fail-safe)."""
    if os.name != "nt":
        return
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass


_enable_per_monitor_dpi()


def _ms(a: float | None, b: float | None) -> float | None:
    if a is None or b is None:
        return None
    return round((b - a) * 1000.0, 1)


class SessionClock:
    """Seconds since session start on monotonic clock."""

    def __init__(self) -> None:
        self.t0_mono = time.monotonic()
        self.t0_wall = time.time()

    def now(self) -> float:
        return time.monotonic() - self.t0_mono

    def from_mono(self, mono: float) -> float:
        return mono - self.t0_mono

    def wall(self, rel_s: float) -> float:
        return self.t0_wall + rel_s


@dataclass
class ActionTiming:
    """Monotonic session-clock timestamps for one executed or simulated action."""

    turn: int
    index: int
    command: str
    mode: ExecutionMode = "drive"
    frame_t: float | None = None
    request_t: float | None = None
    headers_t: float | None = None
    line_start_t: float | None = None
    line_done_t: float | None = None
    dispatched_t: float | None = None
    app_response_t: float | None = None
    feedback_t: float | None = None
    outcome: str = "ok"
    extra: dict[str, Any] = field(default_factory=dict)

    def clocks(self) -> dict[str, float | None]:
        headers = self.headers_t if self.headers_t is not None else self.request_t
        return {
            "observation": _ms(self.frame_t, self.request_t),
            "transport": _ms(self.request_t, self.headers_t),
            "inference": _ms(headers, self.line_start_t),
            "dispatch": _ms(self.line_done_t, self.dispatched_t),
            "app_response": _ms(self.dispatched_t, self.app_response_t),
            "feedback": _ms(self.app_response_t, self.feedback_t),
            "line": _ms(self.line_start_t, self.line_done_t),
            "total": _ms(self.frame_t, self.dispatched_t),
        }

    def format_line(self) -> str:
        c = self.clocks()

        def fmt(key: str, short: str) -> str:
            v = c.get(key)
            return f"{short}={'-' if v is None else f'{v:.0f}'}"

        return (
            " ".join(
                [
                    fmt("observation", "obs"),
                    fmt("transport", "net"),
                    fmt("inference", "inf"),
                    fmt("line", "line"),
                    fmt("dispatch", "disp"),
                    fmt("app_response", "app"),
                    fmt("feedback", "fb"),
                    fmt("total", "tot"),
                ]
            )
            + " ms"
        )

    def to_record(self) -> dict[str, Any]:
        return {
            "turn": self.turn,
            "index": self.index,
            "command": self.command,
            "mode": self.mode,
            "outcome": self.outcome,
            "clocks_ms": self.clocks(),
            "extra": self.extra,
        }


class TelemetryRecorder:
    """In-memory ring + optional JSONL recorder for six-clock action metrics."""

    def __init__(self, log_path: Path | None = None, cap: int = 400) -> None:
        self._lock = threading.Lock()
        self._timings: collections.deque[ActionTiming] = collections.deque(maxlen=cap)
        self._log_path = log_path or (
            get_config_dir() / "logs" / "pilot_clocks.jsonl"
        )

    def record(self, timing: ActionTiming) -> None:
        with self._lock:
            self._timings.append(timing)
        try:
            self._log_path.parent.mkdir(parents=True, exist_ok=True)
            with self._log_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(timing.to_record(), ensure_ascii=False) + "\n")
        except Exception:
            pass

    def summary(self) -> dict[str, Any]:
        with self._lock:
            items = list(self._timings)
        stats: dict[str, Any] = {"samples": len(items), "clocks_ms": {}}
        if not items:
            return stats
        for name in (*_CLOCK_NAMES, "line", "total"):
            vals = sorted(
                v for t in items if (v := t.clocks().get(name)) is not None and v >= 0
            )
            if not vals:
                continue
            p50 = vals[len(vals) // 2]
            p95 = vals[min(len(vals) - 1, int(math.ceil(len(vals) * 0.95)) - 1)]
            stats["clocks_ms"][name] = {
                "count": len(vals),
                "p50": round(p50, 1),
                "p95": round(p95, 1),
                "last": round(vals[-1], 1),
            }
        stats["recent"] = [t.to_record() for t in items[-10:]]
        return stats


@dataclass
class FrameSample:
    seq: int
    mono_t: float
    width: int
    height: int
    jpeg_bytes: bytes
    thumb_gray: np.ndarray
    front_hwnd: int = 0
    front_pid: int = 0
    front_title: str = ""
    front_process: str = ""
    masked_passwords: int = 0
    private_app_pid: int | None = None

    def to_data_url(self) -> str:
        b64 = base64.b64encode(self.jpeg_bytes).decode("ascii")
        return f"data:image/jpeg;base64,{b64}"

    def to_pil(self) -> Image.Image:
        return Image.open(io.BytesIO(self.jpeg_bytes)).convert("RGB")


class ChangeGate:
    """96x60 luma-MAD change gate with idle heartbeat and post-action burst fps."""

    def __init__(
        self,
        thumb_w: int = 96,
        thumb_h: int = 60,
        mad_threshold: float = 2.4,
        heartbeat_s: float = 3.5,
        burst_s: float = 1.6,
    ) -> None:
        self.thumb_w = thumb_w
        self.thumb_h = thumb_h
        self.mad_threshold = mad_threshold
        self.heartbeat_s = heartbeat_s
        self.burst_s = burst_s
        self._last_sent_thumb: np.ndarray | None = None
        self._last_sent_t: float = 0.0
        self._burst_until: float = 0.0

    def note_action(self) -> None:
        self._burst_until = max(self._burst_until, time.monotonic() + self.burst_s)

    def in_burst(self) -> bool:
        return time.monotonic() < self._burst_until

    def compute_thumb(self, img: Image.Image) -> np.ndarray:
        small = img.convert("L").resize(
            (self.thumb_w, self.thumb_h), Image.Resampling.BILINEAR
        )
        return np.asarray(small, dtype=np.float32)

    def diff_score(self, a: np.ndarray | None, b: np.ndarray) -> float:
        if a is None or a.shape != b.shape:
            return 255.0
        return float(np.mean(np.abs(a - b)))

    def should_emit(self, thumb: np.ndarray, force: bool = False) -> tuple[bool, float]:
        now = time.monotonic()
        mad = self.diff_score(self._last_sent_thumb, thumb)
        due_heartbeat = (now - self._last_sent_t) >= self.heartbeat_s
        if force or mad >= self.mad_threshold or due_heartbeat:
            self._last_sent_thumb = thumb
            self._last_sent_t = now
            return True, mad
        return False, mad


class Win32WindowInspector:
    """Fast Win32 window queries (foreground HWND/PID/title, rects, occlusion)."""

    @staticmethod
    def _is_own_window(hwnd: int) -> bool:
        if os.name != "nt" or not hwnd:
            return False
        user32 = ctypes.windll.user32
        pid = wt.DWORD(0)
        user32.GetWindowThreadProcessId(wt.HWND(hwnd), ctypes.byref(pid))
        if int(pid.value) == os.getpid():
            return True
        n = user32.GetWindowTextLengthW(wt.HWND(hwnd))
        if n > 0:
            buf = ctypes.create_unicode_buffer(min(128, n + 1))
            user32.GetWindowTextW(wt.HWND(hwnd), buf, len(buf))
            low_t = buf.value.strip().lower()
            if low_t in ("ultron", "nexus pilot", "ultron — personal ai"):
                return True
            if ("localhost:5174" in low_t or "127.0.0.1:5174" in low_t) and "ultron" in low_t:
                return True
        return False

    @staticmethod
    def foreground_info(skip_ours: bool = True) -> tuple[int, int, str, str]:
        if os.name != "nt":
            return 0, 0, "", ""
        user32 = ctypes.windll.user32
        hwnd = int(user32.GetForegroundWindow() or 0)
        if skip_ours and (not hwnd or Win32WindowInspector._is_own_window(hwnd)):
            found: list[int] = []
            enum_proc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

            def _cb(h: int, _lp: int) -> bool:
                if (
                    user32.IsWindowVisible(h)
                    and not user32.IsIconic(h)
                    and user32.GetWindowTextLengthW(h) > 0
                    and not (user32.GetWindowLongW(h, -20) & 0x80)
                    and not Win32WindowInspector._is_own_window(h)
                ):
                    found.append(int(h))
                    return False
                return True

            cb_ref = enum_proc(_cb)
            user32.EnumWindows(cb_ref, 0)
            if found:
                hwnd = found[0]
        if not hwnd:
            return 0, 0, "", ""
        pid = wt.DWORD(0)
        user32.GetWindowThreadProcessId(wt.HWND(hwnd), ctypes.byref(pid))
        n = user32.GetWindowTextLengthW(wt.HWND(hwnd))
        title = ""
        if n > 0:
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(wt.HWND(hwnd), buf, n + 1)
            title = buf.value
        proc_name = Win32WindowInspector.process_name(int(pid.value))
        return hwnd, int(pid.value), title, proc_name

    @staticmethod
    def process_name(pid: int) -> str:
        if os.name != "nt" or pid <= 0:
            return ""
        kernel32 = ctypes.windll.kernel32
        h = kernel32.OpenProcess(0x1000, False, pid)
        if not h:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(260)
            size = wt.DWORD(260)
            if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                return Path(buf.value).name.lower()
            return ""
        finally:
            kernel32.CloseHandle(h)

    @staticmethod
    def visible_rects_for_pid(target_pid: int) -> list[tuple[int, int, int, int]]:
        if os.name != "nt" or target_pid <= 0:
            return []
        user32 = ctypes.windll.user32
        rects: list[tuple[int, int, int, int]] = []
        enum_proc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

        def _cb(hwnd: int, _lp: int) -> bool:
            if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
                return True
            pid = wt.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if int(pid.value) == target_pid:
                r = wt.RECT()
                if user32.GetWindowRect(hwnd, ctypes.byref(r)):
                    if r.right > r.left and r.bottom > r.top:
                        rects.append((r.left, r.top, r.right, r.bottom))
            return True

        cb_ref = enum_proc(_cb)
        user32.EnumWindows(cb_ref, 0)
        return rects

    @staticmethod
    def is_point_occluded(x: int, y: int, expected_hwnd: int) -> bool:
        """OpenSky WindowFromPoint occlusion guard: verify click point hits target HWND."""
        if os.name != "nt" or not expected_hwnd:
            return False
        user32 = ctypes.windll.user32
        pt = wt.POINT(int(x), int(y))
        hit = int(user32.WindowFromPoint(pt) or 0)
        if not hit:
            return True
        root_hit = int(user32.GetAncestor(wt.HWND(hit), 2) or hit)
        root_exp = int(user32.GetAncestor(wt.HWND(expected_hwnd), 2) or expected_hwnd)
        return root_hit != root_exp


def _collect_password_rects(hwnd: int, max_nodes: int = 180) -> list[tuple[int, int, int, int]]:
    """Collect bounding boxes of UIA controls marked IsPassword in a window."""
    if os.name != "nt" or auto is None or not hwnd:
        return []
    out: list[tuple[int, int, int, int]] = []
    try:
        with auto.UIAutomationInitializerInThread():
            root = auto.ControlFromHandle(hwnd)
            if root is None:
                return out
            queue = collections.deque([root])
            visited = 0
            while queue and visited < max_nodes:
                ctrl = queue.popleft()
                visited += 1
                try:
                    is_pwd = bool(getattr(ctrl, "IsPassword", False))
                    if is_pwd:
                        rect = ctrl.BoundingRectangle
                        if rect and rect.width() > 0 and rect.height() > 0:
                            out.append((rect.left, rect.top, rect.right, rect.bottom))
                    for ch in ctrl.GetChildren():
                        queue.append(ch)
                except Exception:
                    continue
    except Exception:
        pass
    return out


class FrameRing:
    """Thread-safe ring buffer of masked, change-gated screen captures."""

    def __init__(self, max_frames: int = 24, max_dim: int = 1440, quality: int = 78) -> None:
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._frames: collections.deque[FrameSample] = collections.deque(maxlen=max_frames)
        self._gate = ChangeGate()
        self._seq = 0
        self._max_dim = max_dim
        self._quality = quality
        self._private_pid: int | None = None
        self._running = False
        self._thread: threading.Thread | None = None
        self._last_pwd_scan_t = 0.0
        self._cached_pwd_rects: list[tuple[int, int, int, int]] = []

    def set_private_app(self, pid: int | None) -> None:
        with self._lock:
            self._private_pid = pid

    def note_action(self) -> None:
        self._gate.note_action()

    def latest(self) -> FrameSample | None:
        with self._lock:
            return self._frames[-1] if self._frames else None

    def grab_once(self, force: bool = True) -> FrameSample:
        t_start = time.monotonic()
        hwnd, pid, title, proc = Win32WindowInspector.foreground_info()
        with self._lock:
            private_pid = self._private_pid

        raw_img = self._capture_desktop()
        src_w, src_h = raw_img.size

        if private_pid is not None:
            rects = Win32WindowInspector.visible_rects_for_pid(private_pid)
            mask = Image.new("L", raw_img.size, 0)
            md = ImageDraw.Draw(mask)
            for l, t, r, b in rects:
                md.rectangle([max(0, l), max(0, t), min(src_w, r), min(src_h, b)], fill=255)
            bg = Image.new("RGB", raw_img.size, (10, 10, 12))
            raw_img = Image.composite(raw_img, bg, mask)

        now = time.monotonic()
        if now - self._last_pwd_scan_t > 0.8:
            target_hwnd = hwnd
            if private_pid is not None and private_pid != pid:
                target_hwnd = 0
            self._cached_pwd_rects = _collect_password_rects(target_hwnd)
            self._last_pwd_scan_t = now
        if self._cached_pwd_rects:
            draw = ImageDraw.Draw(raw_img)
            for l, t, r, b in self._cached_pwd_rects:
                draw.rectangle([max(0, l), max(0, t), min(src_w, r), min(src_h, b)], fill=(5, 5, 6))

        scale = min(1.0, self._max_dim / max(src_w, src_h))
        if scale < 1.0:
            out_img = raw_img.resize(
                (max(1, int(src_w * scale)), max(1, int(src_h * scale))),
                Image.Resampling.BILINEAR,
            )
        else:
            out_img = raw_img

        thumb = self._gate.compute_thumb(out_img)
        emit, _mad = self._gate.should_emit(thumb, force=force)
        if not emit and not force:
            existing = self.latest()
            if existing is not None:
                return existing

        buf = io.BytesIO()
        out_img.save(buf, format="JPEG", quality=self._quality, optimize=True)
        jpeg_bytes = buf.getvalue()

        with self._cond:
            self._seq += 1
            sample = FrameSample(
                seq=self._seq,
                mono_t=t_start,
                width=src_w,
                height=src_h,
                jpeg_bytes=jpeg_bytes,
                thumb_gray=thumb,
                front_hwnd=hwnd,
                front_pid=pid,
                front_title=title,
                front_process=proc,
                masked_passwords=len(self._cached_pwd_rects),
                private_app_pid=private_pid,
            )
            self._frames.append(sample)
            self._cond.notify_all()
            return sample

    def _capture_desktop(self) -> Image.Image:
        if mss is not None:
            try:
                with mss.mss() as sct:
                    mon = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
                    shot = sct.grab(mon)
                    return Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
            except Exception:
                pass
        return ImageGrab.grab(all_screens=False).convert("RGB")

    def start_background_loop(self) -> None:
        with self._lock:
            if self._running:
                return
            self._running = True
        self._thread = threading.Thread(
            target=self._run_loop, name="ultron-frame-ring", daemon=True
        )
        self._thread.start()

    def stop_background_loop(self) -> None:
        with self._lock:
            self._running = False

    def _run_loop(self) -> None:
        while True:
            with self._lock:
                if not self._running:
                    return
            try:
                self.grab_once(force=False)
            except Exception:
                pass
            time.sleep(0.22 if self._gate.in_burst() else 0.75)

    def wait_change_after(
        self,
        dispatched_mono: float,
        baseline: FrameSample | None,
        timeout_s: float = 1.6,
        min_mad: float = 1.8,
    ) -> FrameSample | None:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            cur = self.grab_once(force=True)
            if cur.mono_t >= dispatched_mono:
                if baseline is None:
                    return cur
                if self._gate.diff_score(baseline.thumb_gray, cur.thumb_gray) >= min_mad:
                    return cur
            time.sleep(0.09)
        return None


class PatchGuard:
    """Cropped pixel-patch comparison around click targets to detect moving UIs."""

    PATCH_W = 240
    PATCH_H = 108

    @staticmethod
    def crop_patch(img: Image.Image, norm_x: float, norm_y: float) -> Image.Image:
        w, h = img.size
        pw = min(PatchGuard.PATCH_W, w)
        ph = min(PatchGuard.PATCH_H, h)
        cx = round((norm_x * w) / 1000.0)
        cy = round((norm_y * h) / 1000.0)
        x0 = max(0, min(w - pw, cx - pw // 2))
        y0 = max(0, min(h - ph, cy - ph // 2))
        return img.crop((x0, y0, x0 + pw, y0 + ph))

    @staticmethod
    def patch_matches(
        old_img: Image.Image,
        new_img: Image.Image,
        norm_x: float,
        norm_y: float,
    ) -> bool:
        a = PatchGuard.crop_patch(old_img, norm_x, norm_y).convert("RGB")
        b = PatchGuard.crop_patch(new_img, norm_x, norm_y).convert("RGB")
        if a.size != b.size:
            return False
        arr_a = np.asarray(a, dtype=np.int16)
        arr_b = np.asarray(b, dtype=np.int16)
        channel_diff = np.sum(np.abs(arr_a - arr_b), axis=2)
        changed = int(np.sum(channel_diff > 84))
        total_px = arr_a.shape[0] * arr_a.shape[1]
        limit = min(320, math.ceil(total_px * 0.003))
        return changed <= limit

    @staticmethod
    def encode_preview(
        img: Image.Image, norm_x: float, norm_y: float
    ) -> tuple[str, dict[str, int]]:
        patch = PatchGuard.crop_patch(img, norm_x, norm_y)
        w, h = img.size
        pw, ph = patch.size
        cx = max(0, min(w - 1, round((norm_x * w) / 1000.0)))
        cy = max(0, min(h - 1, round((norm_y * h) / 1000.0)))
        x0 = max(0, min(w - pw, cx - pw // 2))
        y0 = max(0, min(h - ph, cy - ph // 2))
        buf = io.BytesIO()
        patch.save(buf, format="PNG")
        b64 = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
        return b64, {"x": cx - x0, "y": cy - y0, "w": pw, "h": ph}


WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_RBUTTONDOWN = 0x0204
WM_KEYDOWN = 0x0100
WM_SYSKEYDOWN = 0x0104
VK_ESCAPE = 0x1B


class _MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("pt", wt.POINT),
        ("mouseData", wt.DWORD),
        ("flags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wt.DWORD),
        ("scanCode", wt.DWORD),
        ("flags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class Win32InterruptGuard:
    """Instantaneous takeover detection using WH_KEYBOARD_LL + WH_MOUSE_LL.

    - Ignores events bearing OUR_TAG in dwExtraInfo (generated by Ultron).
    - Ignores Windows gamepad navigation VK codes (0xC3..0xDA).
    - Distinguishes assistive controller stick drift from deliberate pointer takeover.
    """

    def __init__(self, drift_mode: DriftMode = "standard") -> None:
        self._lock = threading.Lock()
        self._drift_mode: DriftMode = drift_mode
        self._armed = False
        self._tripped = False
        self._reason = ""
        self._anchor_pt: tuple[int, int] | None = None
        self._anchor_t: float = 0.0
        self._esc_times: collections.deque[float] = collections.deque(maxlen=4)
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._thread_id: int = 0
        self._on_trip: Callable[[str], None] | None = None

    def set_on_trip(self, cb: Callable[[str], None] | None) -> None:
        with self._lock:
            self._on_trip = cb

    def set_drift_mode(self, mode: DriftMode) -> None:
        with self._lock:
            self._drift_mode = mode if mode in _DRIFT_THRESHOLDS else "standard"

    def arm(self) -> None:
        pt = wt.POINT()
        if os.name == "nt":
            ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
        with self._lock:
            self._tripped = False
            self._reason = ""
            self._anchor_pt = (pt.x, pt.y)
            self._anchor_t = time.monotonic()
            self._esc_times.clear()
            self._armed = True
        self._start_pump()

    def disarm(self) -> None:
        with self._lock:
            self._armed = False
        self._stop_pump()

    def reset_anchor(self, x: int, y: int) -> None:
        with self._lock:
            self._anchor_pt = (int(x), int(y))
            self._anchor_t = time.monotonic()

    def tripped(self) -> tuple[bool, str]:
        with self._lock:
            return self._tripped, self._reason

    def trip(self, reason: str) -> None:
        cb = None
        with self._lock:
            if not self._tripped:
                self._tripped = True
                self._reason = reason
                cb = self._on_trip
        if cb is not None:
            try:
                cb(reason)
            except Exception:
                pass

    def _start_pump(self) -> None:
        if os.name != "nt":
            return
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._hook_pump, name="ultron-ll-hooks", daemon=True
            )
            self._thread.start()

    def _stop_pump(self) -> None:
        self._stop_event.set()
        if os.name == "nt" and self._thread_id:
            try:
                ctypes.windll.user32.PostThreadMessageW(self._thread_id, 0x0012, 0, 0)
            except Exception:
                pass

    def _hook_pump(self) -> None:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        self._thread_id = int(kernel32.GetCurrentThreadId())

        HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wt.WPARAM, wt.LPARAM)

        def _kb_cb(code: int, wparam: int, lparam: int) -> int:
            if code >= 0 and wparam in (WM_KEYDOWN, WM_SYSKEYDOWN):
                kb = ctypes.cast(lparam, ctypes.POINTER(_KBDLLHOOKSTRUCT)).contents
                if kb.dwExtraInfo != OUR_TAG and not (
                    _VK_GAMEPAD_MIN <= kb.vkCode <= _VK_GAMEPAD_MAX
                ):
                    with self._lock:
                        armed = self._armed
                    if armed:
                        if kb.vkCode == VK_ESCAPE:
                            now = time.monotonic()
                            with self._lock:
                                self._esc_times.append(now)
                            self.trip("Esc pressed — stopped Pilot mode")
                        else:
                            self.trip("User key pressed")
            return user32.CallNextHookEx(None, code, wparam, lparam)

        def _mouse_cb(code: int, wparam: int, lparam: int) -> int:
            if code >= 0:
                ms = ctypes.cast(lparam, ctypes.POINTER(_MSLLHOOKSTRUCT)).contents
                if ms.dwExtraInfo != OUR_TAG:
                    with self._lock:
                        armed = self._armed
                        anchor = self._anchor_pt
                        anchor_t = self._anchor_t
                        cfg = _DRIFT_THRESHOLDS[self._drift_mode]
                    if armed:
                        if wparam in (WM_LBUTTONDOWN, WM_RBUTTONDOWN):
                            self.trip("User clicked mouse")
                        elif wparam == WM_MOUSEMOVE and anchor is not None:
                            dist = math.hypot(ms.pt.x - anchor[0], ms.pt.y - anchor[1])
                            dt = max(0.05, time.monotonic() - anchor_t)
                            allowed = min(
                                cfg["max_drift_px"],
                                cfg["px"] + cfg["drift_px_per_s"] * dt,
                            )
                            if dist > allowed:
                                self.trip("User moved mouse")
            return user32.CallNextHookEx(None, code, wparam, lparam)

        kb_proc = HOOKPROC(_kb_cb)
        mouse_proc = HOOKPROC(_mouse_cb)
        hmod = kernel32.GetModuleHandleW(None)
        hk_kb = user32.SetWindowsHookExW(WH_KEYBOARD_LL, kb_proc, hmod, 0)
        hk_ms = user32.SetWindowsHookExW(WH_MOUSE_LL, mouse_proc, hmod, 0)

        msg = wt.MSG()
        try:
            while not self._stop_event.is_set():
                ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if ret <= 0:
                    break
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            if hk_kb:
                user32.UnhookWindowsHookEx(hk_kb)
            if hk_ms:
                user32.UnhookWindowsHookEx(hk_ms)
            self._thread_id = 0


INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_ABSOLUTE = 0x8000
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wt.LONG),
        ("dy", wt.LONG),
        ("mouseData", wt.DWORD),
        ("dwFlags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wt.WORD),
        ("wScan", wt.WORD),
        ("dwFlags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", wt.DWORD), ("iu", _INPUT_UNION)]


_VK_MAP = {
    "enter": 0x0D,
    "return": 0x0D,
    "tab": 0x09,
    "esc": 0x1B,
    "escape": 0x1B,
    "space": 0x20,
    "backspace": 0x08,
    "delete": 0x2E,
    "del": 0x2E,
    "ctrl": 0x11,
    "control": 0x11,
    "alt": 0x12,
    "shift": 0x10,
    "win": 0x5B,
    "cmd": 0x5B,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "home": 0x24,
    "end": 0x23,
    "pgup": 0x21,
    "pageup": 0x21,
    "pgdn": 0x22,
    "pagedown": 0x22,
    **{f"f{i}": 0x6F + i for i in range(1, 13)},
}


def _vk_for_token(tok: str) -> int | None:
    t = tok.strip().lower()
    if t in _VK_MAP:
        return _VK_MAP[t]
    if len(t) == 1:
        ch = t.upper()
        if "A" <= ch <= "Z" or "0" <= ch <= "9":
            return ord(ch)
        if os.name == "nt":
            vk = ctypes.windll.user32.VkKeyScanW(ord(tok))
            if vk != -1:
                return vk & 0xFF
    return None


def _send_unicode_char(ch: str) -> None:
    if os.name != "nt":
        return
    code = ord(ch)
    down = _INPUT(
        type=INPUT_KEYBOARD,
        iu=_INPUT_UNION(
            ki=_KEYBDINPUT(wVk=0, wScan=code, dwFlags=KEYEVENTF_UNICODE, time=0, dwExtraInfo=OUR_TAG)
        ),
    )
    up = _INPUT(
        type=INPUT_KEYBOARD,
        iu=_INPUT_UNION(
            ki=_KEYBDINPUT(
                wVk=0,
                wScan=code,
                dwFlags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP,
                time=0,
                dwExtraInfo=OUR_TAG,
            )
        ),
    )
    arr = (_INPUT * 2)(down, up)
    ctypes.windll.user32.SendInput(2, arr, ctypes.sizeof(_INPUT))


def send_tagged_text(text: str, gap_s: float = TYPE_GAP_S) -> None:
    for ch in text:
        if ch == "\n":
            send_tagged_combo("enter")
        elif ch == "\t":
            send_tagged_combo("tab")
        else:
            _send_unicode_char(ch)
        if gap_s > 0:
            time.sleep(gap_s)


def send_tagged_combo(combo: str) -> bool:
    if os.name != "nt":
        return False
    vks = [_vk_for_token(p) for p in re.split(r"[+\-]", combo) if p.strip()]
    if not vks or any(v is None for v in vks):
        return False
    valid_vks = [int(v) for v in vks if v is not None]
    seq: list[_INPUT] = []
    for vk in valid_vks:
        seq.append(
            _INPUT(
                type=INPUT_KEYBOARD,
                iu=_INPUT_UNION(ki=_KEYBDINPUT(wVk=vk, wScan=0, dwFlags=0, time=0, dwExtraInfo=OUR_TAG)),
            )
        )
    for vk in reversed(valid_vks):
        seq.append(
            _INPUT(
                type=INPUT_KEYBOARD,
                iu=_INPUT_UNION(
                    ki=_KEYBDINPUT(wVk=vk, wScan=0, dwFlags=KEYEVENTF_KEYUP, time=0, dwExtraInfo=OUR_TAG)
                ),
            )
        )
    arr = (_INPUT * len(seq))(*seq)
    ctypes.windll.user32.SendInput(len(seq), arr, ctypes.sizeof(_INPUT))
    return True


def _to_abs_virtual_coords(user32: Any, x_px: int, y_px: int) -> tuple[int, int]:
    vx = user32.GetSystemMetrics(76)
    vy = user32.GetSystemMetrics(77)
    sw = max(1, user32.GetSystemMetrics(78) or user32.GetSystemMetrics(0))
    sh = max(1, user32.GetSystemMetrics(79) or user32.GetSystemMetrics(1))
    abs_x = int((x_px - vx) * 65535 / max(1, sw - 1))
    abs_y = int((y_px - vy) * 65535 / max(1, sh - 1))
    return abs_x, abs_y


def send_tagged_mouse(
    x_px: int,
    y_px: int,
    kind: Literal["move", "click", "double", "right", "scroll"] = "click",
    dy: int = 0,
    guard: Win32InterruptGuard | None = None,
) -> None:
    if os.name != "nt":
        return
    user32 = ctypes.windll.user32
    abs_x, abs_y = _to_abs_virtual_coords(user32, x_px, y_px)
    if guard is not None:
        guard.reset_anchor(x_px, y_px)

    def _emit(flags: int, data: int = 0) -> None:
        inp = _INPUT(
            type=INPUT_MOUSE,
            iu=_INPUT_UNION(
                mi=_MOUSEINPUT(
                    dx=abs_x,
                    dy=abs_y,
                    mouseData=data,
                    dwFlags=flags | MOUSEEVENTF_ABSOLUTE | 0x4000,
                    time=0,
                    dwExtraInfo=OUR_TAG,
                )
            ),
        )
        user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))

    _emit(MOUSEEVENTF_MOVE)
    if kind == "move":
        return
    if kind == "scroll":
        _emit(MOUSEEVENTF_WHEEL, data=(int(-dy) & 0xFFFFFFFF))
        return
    if kind == "right":
        _emit(MOUSEEVENTF_RIGHTDOWN)
        _emit(MOUSEEVENTF_RIGHTUP)
        return
    clicks = 2 if kind == "double" else 1
    for i in range(clicks):
        _emit(MOUSEEVENTF_LEFTDOWN)
        _emit(MOUSEEVENTF_LEFTUP)
        if i + 1 < clicks:
            time.sleep(0.06)


@dataclass
class UIControlItem:
    index: int
    token: str
    role: str
    name: str
    rect: tuple[int, int, int, int]
    center: tuple[int, int]
    hwnd: int
    in_overlay: bool = False
    is_password: bool = False
    value_preview: str = ""

    def format_line(self) -> str:
        loc = f"({self.center[0]}, {self.center[1]})"
        ov = " (in open menu/dialog)" if self.in_overlay else ""
        return f"#{self.index} [{self.token}] {self.role}: {self.name!r} at {loc}{ov}"


class UIAExecutor:
    """Fast cached Windows UIA control resolver + zero-cursor background Pattern executor."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._items: list[UIControlItem] = []
        self._snapshot_t: float = 0.0
        self._bound_hwnd: int = 0

    def snapshot(self, hwnd: int | None = None, fresh: bool = False, limit: int = 120) -> list[UIControlItem]:
        now = time.monotonic()
        target = hwnd or Win32WindowInspector.foreground_info()[0]
        with self._lock:
            if (
                not fresh
                and self._items
                and self._bound_hwnd == target
                and (now - self._snapshot_t) < 2.5
            ):
                return list(self._items)

        if os.name != "nt" or auto is None or not target:
            return []

        items: list[UIControlItem] = []
        try:
            from . import desktop_control as _dc

            with auto.UIAutomationInitializerInThread():
                win = auto.ControlFromHandle(target)
                if win is not None:
                    dc_els = _dc._snapshot(win, fresh=True, unnamed=True)
                    for idx_dc, el in enumerate(dc_els[:limit], 1):
                        raw_key = f"{target}:{el.type}:{el.name}:{el.x}:{el.y}"
                        tok = "t" + hashlib.sha1(raw_key.encode("utf-8")).hexdigest()[:6]
                        hw = el.w or 12
                        hh = el.h or 12
                        items.append(
                            UIControlItem(
                                index=idx_dc,
                                token=tok,
                                role=(el.type or "control").lower(),
                                name="[REDACTED]" if el.password else (el.name or "")[:80],
                                rect=(el.x - hw // 2, el.y - hh // 2, el.x + hw // 2, el.y + hh // 2),
                                center=(el.x, el.y),
                                hwnd=target,
                                in_overlay=False,
                                is_password=bool(el.password),
                                value_preview="",
                            )
                        )
                    if items:
                        with self._lock:
                            self._items = items
                            self._snapshot_t = time.monotonic()
                            self._bound_hwnd = target
                        return items
        except Exception:
            items = []

        overlay_roles = {"Menu", "MenuItem", "ToolTip", "Window", "Pane"}
        try:
            with auto.UIAutomationInitializerInThread():
                root = auto.ControlFromHandle(target)
                if root is None:
                    return []
                q = collections.deque([(root, False)])
                visited = 0
                while q and visited < 380 and len(items) < limit:
                    ctrl, in_ov = q.popleft()
                    visited += 1
                    try:
                        cname = (ctrl.Name or "").strip()
                        rtype = (ctrl.ControlTypeName or "Control").replace("Control", "")
                        rect = ctrl.BoundingRectangle
                        is_pwd = bool(getattr(ctrl, "IsPassword", False))
                        offscreen = bool(getattr(ctrl, "IsOffscreen", False))
                        ov_here = in_ov or (rtype in overlay_roles and "menu" in cname.lower())
                        if (
                            not offscreen
                            and rect
                            and rect.width() >= 4
                            and rect.height() >= 4
                            and (cname or rtype.lower() in _TEXT_ROLES)
                        ):
                            cx = (rect.left + rect.right) // 2
                            cy = (rect.top + rect.bottom) // 2
                            raw_key = f"{target}:{rtype}:{cname}:{rect.left}:{rect.top}"
                            tok = "t" + hashlib.sha1(raw_key.encode("utf-8")).hexdigest()[:6]
                            val = ""
                            if not is_pwd:
                                try:
                                    vp = ctrl.GetValuePattern()
                                    if vp:
                                        val = (vp.Value or "")[:60]
                                except Exception:
                                    pass
                            items.append(
                                UIControlItem(
                                    index=len(items) + 1,
                                    token=tok,
                                    role=rtype.lower(),
                                    name="[REDACTED]" if is_pwd else cname[:80],
                                    rect=(rect.left, rect.top, rect.right, rect.bottom),
                                    center=(cx, cy),
                                    hwnd=int(getattr(ctrl, "NativeWindowHandle", 0) or target),
                                    in_overlay=ov_here,
                                    is_password=is_pwd,
                                    value_preview=val,
                                )
                            )
                        for ch in ctrl.GetChildren():
                            q.append((ch, ov_here))
                    except Exception:
                        continue
        except Exception:
            pass

        items.sort(key=lambda i: (0 if i.in_overlay else 1, i.index))
        for idx, it in enumerate(items, 1):
            it.index = idx
        with self._lock:
            self._items = items
            self._snapshot_t = time.monotonic()
            self._bound_hwnd = target
        return items

    def resolve_ref(self, ref: str, hwnd: int | None = None) -> UIControlItem | None:
        """Resolve '#N', '@tN', or natural description ('the search bar', '2nd button') via Freefall scoring."""
        r = ref.strip()
        items = self.snapshot(hwnd=hwnd, fresh=False)
        if not items:
            items = self.snapshot(hwnd=hwnd, fresh=True)
        if r.startswith("#") and r[1:].isdigit():
            idx = int(r[1:])
            return next((it for it in items if it.index == idx), None)
        if r.startswith("@t"):
            tok = r[1:]
            return next((it for it in items if it.token == tok), None)

        needle = r.lstrip("@").strip().strip(chr(34) + chr(39)).lower()
        if not needle:
            return None
        exact = [it for it in items if it.name.lower() == needle]
        if exact:
            return max(exact, key=lambda c: (1 if c.in_overlay else 0, -c.center[1]))

        role_aliases = {
            "field": {"edit", "document", "combobox", "search"},
            "box": {"edit", "document", "combobox", "search"},
            "input": {"edit", "document", "combobox", "search"},
            "textbox": {"edit", "document"},
            "searchbox": {"edit", "search", "combobox"},
            "bar": {"edit", "search", "combobox"},
            "button": {"button", "menuitem", "hyperlink"},
            "link": {"hyperlink", "text"},
            "tab": {"tabitem", "radiobutton"},
            "menu": {"menuitem", "menu", "button"},
        }
        ordinals = {"first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3, "fourth": 4, "4th": 4, "fifth": 5, "last": -1}
        stop = {"the", "a", "an", "on", "in", "of", "to", "at", "for", "please", "that", "this", "item", "element", "button", "named", "click"}

        raw_toks = [w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w for w in re.findall(r"[a-z0-9]+", needle)]
        ord_idx = next((ordinals[t] for t in raw_toks if t in ordinals), None)
        wanted_roles: set[str] = set()
        for t in raw_toks:
            if t in role_aliases:
                wanted_roles |= role_aliases[t]
        content = [t for t in raw_toks if t not in stop and t not in ordinals and t not in role_aliases]

        scored: list[tuple[float, UIControlItem]] = []
        for it in items:
            if it.is_password:
                continue
            cw = set(re.findall(r"[a-z0-9]+", f"{it.name} {it.value_preview}".lower()))
            cw_stems = cw | {w[:-1] for w in cw if len(w) > 3 and w.endswith("s")}
            if content:
                hit = sum(1 for w in content if w in cw_stems or any(x.startswith(w) or w.startswith(x) for x in cw_stems if len(x) > 2))
                s = hit / len(content)
            else:
                s = 0.55 if wanted_roles else 0.0
            if wanted_roles:
                s = s + 0.32 if it.role in wanted_roles else s * 0.45
            elif it.role in ("button", "hyperlink", "edit", "combobox", "tabitem", "menuitem"):
                s += 0.08
            if s >= 0.45:
                scored.append((min(s, 1.0), it))

        if not scored:
            return None
        if ord_idx is None:
            return max(scored, key=lambda pair: (pair[0], 1 if pair[1].in_overlay else 0, -pair[1].center[1]))[1]
        best_score = max(p[0] for p in scored)
        group = sorted((p[1] for p in scored if p[0] >= best_score - 0.15), key=lambda c: (round(c.center[1] / 10), c.center[0]))
        if not group:
            return None
        pos = len(group) - 1 if ord_idx == -1 else ord_idx - 1
        return group[pos] if 0 <= pos < len(group) else group[0]

    def background_invoke(self, item: UIControlItem) -> tuple[bool, str]:
        if os.name != "nt" or auto is None:
            return False, "uia_unavailable"
        try:
            with auto.UIAutomationInitializerInThread():
                ctrl = auto.ControlFromPoint(item.center[0], item.center[1])
                if ctrl is None:
                    return False, "stale_target"
                for pat_name in (
                    "GetInvokePattern",
                    "GetTogglePattern",
                    "GetSelectionItemPattern",
                    "GetExpandCollapsePattern",
                ):
                    getter = getattr(ctrl, pat_name, None)
                    if getter is None:
                        continue
                    try:
                        pat = getter()
                        if pat is None:
                            continue
                        if pat_name == "GetInvokePattern":
                            pat.Invoke()
                            return True, "uia_invoke"
                        if pat_name == "GetTogglePattern":
                            pat.Toggle()
                            return True, "uia_toggle"
                        if pat_name == "GetSelectionItemPattern":
                            pat.Select()
                            return True, "uia_select"
                        if pat_name == "GetExpandCollapsePattern":
                            pat.Expand()
                            return True, "uia_expand"
                    except Exception:
                        continue
                try:
                    lp = ctrl.GetLegacyIAccessiblePattern()
                    if lp:
                        lp.DoDefaultAction()
                        return True, "uia_legacy_default"
                except Exception:
                    pass
                return False, "no_direct_pattern"
        except Exception as e:
            return False, f"uia_error:{e}"

    def background_set_value(self, item: UIControlItem, text: str) -> tuple[bool, str]:
        if os.name != "nt" or auto is None:
            return False, "uia_unavailable"
        try:
            with auto.UIAutomationInitializerInThread():
                ctrl = auto.ControlFromPoint(item.center[0], item.center[1])
                if ctrl is not None:
                    vp = ctrl.GetValuePattern()
                    if vp is not None:
                        vp.SetValue(text)
                        return True, "uia_value"
        except Exception:
            pass
        if item.hwnd:
            user32 = ctypes.windll.user32
            for ch in text:
                user32.PostMessageW(wt.HWND(item.hwnd), 0x0102, ord(ch), 0)
            return True, "postmessage_wm_char"
        return False, "value_pattern_unavailable"

    @staticmethod
    def postmessage_click(hwnd: int, screen_x: int, screen_y: int) -> tuple[bool, str]:
        if os.name != "nt" or not hwnd:
            return False, "no_hwnd"
        user32 = ctypes.windll.user32
        pt = wt.POINT(int(screen_x), int(screen_y))
        if not user32.ScreenToClient(wt.HWND(hwnd), ctypes.byref(pt)):
            return False, "screen_to_client_failed"
        lparam = ((pt.y & 0xFFFF) << 16) | (pt.x & 0xFFFF)
        user32.PostMessageW(wt.HWND(hwnd), 0x0201, 0x0001, lparam)
        time.sleep(0.02)
        user32.PostMessageW(wt.HWND(hwnd), 0x0202, 0x0000, lparam)
        return True, "postmessage_click"


@dataclass
class ParsedCommand:
    verb: str
    args: dict[str, Any]
    raw_line: str


class StreamGuard:
    """Deduplicate retried/out-of-order streaming command batches across turns."""

    def __init__(self) -> None:
        self._seen_turns: set[int] = set()
        self._emitted_by_turn: dict[int, list[str]] = {}

    def accept_line(self, turn: int, idx: int, line: str) -> bool:
        buf = self._emitted_by_turn.setdefault(turn, [])
        if idx < len(buf):
            return False
        if turn in self._seen_turns:
            return False
        buf.append(line)
        return True

    def close_turn(self, turn: int) -> None:
        self._seen_turns.add(turn)
        if len(self._emitted_by_turn) > 64:
            oldest = min(self._emitted_by_turn)
            self._emitted_by_turn.pop(oldest, None)
            self._seen_turns.discard(oldest)


def parse_pilot_line(line: str) -> ParsedCommand | None:
    """Parse one streaming Pilot/Guide command line into structured verb + args."""
    s = line.strip()
    if not s or s.startswith("#") or s.startswith("```"):
        return None

    m = re.match(r'^([a-z_]+)\s*(.*)$', s, re.I)
    if not m:
        return None
    verb = m.group(1).lower()
    rest = m.group(2).strip()

    def _unquote(t: str) -> str:
        t = t.strip()
        if (t.startswith('"') and t.endswith('"')) or (t.startswith("'") and t.endswith("'")):
            t = t[1:-1]
        return t.replace("\\n", "\n").replace("\\t", "\t").replace('\\"', '"')

    if verb in ("click", "double", "right", "move"):
        if rest.startswith(("#", "@")):
            return ParsedCommand(verb=verb, args={"ref": rest.split()[0]}, raw_line=s)
        nums = re.findall(r"-?\d+(?:\.\d+)?", rest)
        if len(nums) >= 2:
            return ParsedCommand(
                verb=verb,
                args={"x": float(nums[0]), "y": float(nums[1])},
                raw_line=s,
            )
    if verb in ("press_el", "focus", "focus_el"):
        return ParsedCommand(verb=verb, args={"ref": rest}, raw_line=s)
    if verb == "type":
        if rest.startswith(("#", "@")):
            ref_m = re.match(r'^([^\s]+)\s+(.+)$', rest)
            if ref_m:
                return ParsedCommand(
                    verb="type_el",
                    args={"ref": ref_m.group(1), "text": _unquote(ref_m.group(2))},
                    raw_line=s,
                )
        return ParsedCommand(verb="type", args={"text": _unquote(rest)}, raw_line=s)
    if verb == "press":
        if rest.startswith(("#", "@")):
            return ParsedCommand(verb="press_el", args={"ref": rest}, raw_line=s)
        return ParsedCommand(verb="press", args={"combo": _unquote(rest)}, raw_line=s)
    if verb == "scroll":
        low_r = rest.lower()
        if "up" in low_r and not re.search(r"\d", low_r):
            return ParsedCommand(verb="scroll", args={"x": 500.0, "y": 500.0, "dx": 0.0, "dy": -420.0}, raw_line=s)
        if "down" in low_r and not re.search(r"\d", low_r):
            return ParsedCommand(verb="scroll", args={"x": 500.0, "y": 500.0, "dx": 0.0, "dy": 420.0}, raw_line=s)
        nums = re.findall(r"-?\d+(?:\.\d+)?", rest)
        if len(nums) >= 4:
            return ParsedCommand(
                verb="scroll",
                args={"x": float(nums[0]), "y": float(nums[1]), "dx": float(nums[2]), "dy": float(nums[3])},
                raw_line=s,
            )
        if len(nums) == 1:
            return ParsedCommand(verb="scroll", args={"x": 500.0, "y": 500.0, "dx": 0.0, "dy": float(nums[0])}, raw_line=s)
    if verb == "drag":
        nums = re.findall(r"-?\d+(?:\.\d+)?", rest)
        if len(nums) >= 4:
            return ParsedCommand(
                verb="drag",
                args={"x1": float(nums[0]), "y1": float(nums[1]), "x2": float(nums[2]), "y2": float(nums[3])},
                raw_line=s,
            )
    if verb in ("open", "say", "note", "done", "point"):
        return ParsedCommand(verb=verb, args={"text": _unquote(rest)}, raw_line=s)
    if verb == "wait":
        ms_val = re.search(r"\d+", rest)
        return ParsedCommand(verb="wait", args={"ms": min(10000, int(ms_val.group(0))) if ms_val else 400}, raw_line=s)
    if verb in ("box", "highlight", "circle", "ellipse", "arrow", "step", "label", "card", "answer", "erase", "clear", "stroke", "pen", "marker"):
        return ParsedCommand(verb="draw", args={"dsl": s}, raw_line=s)
    return ParsedCommand(verb=verb, args={"raw": rest}, raw_line=s)


class DesktopRuntimeV2:
    """Central runtime coordinating 4-mode execution, FrameRing, PatchGuard & Telemetry."""

    def __init__(self) -> None:
        self.clock = SessionClock()
        self.telemetry = TelemetryRecorder()
        self.frames = FrameRing()
        self.interrupt = Win32InterruptGuard()
        self.uia = UIAExecutor()
        self.stream_guard = StreamGuard()
        self._lock = threading.Lock()
        self._mode: ExecutionMode = "drive"
        self._bound_hwnd: int = 0
        self._bound_title: str = ""
        self._on_draw: Callable[[str], str] | None = None
        self._on_safety_check: Callable[[str, dict[str, Any]], tuple[bool, str]] | None = None

    def set_hooks(
        self,
        *,
        on_draw: Callable[[str], str] | None = None,
        on_safety_check: Callable[[str, dict[str, Any]], tuple[bool, str]] | None = None,
    ) -> None:
        self._on_draw = on_draw
        self._on_safety_check = on_safety_check

    @property
    def mode(self) -> ExecutionMode:
        with self._lock:
            return self._mode

    def set_mode(self, mode: ExecutionMode, drift_mode: DriftMode | None = None) -> dict[str, Any]:
        if mode not in ("dry-run", "background", "drive", "guide"):
            raise ValueError(f"Unsupported mode: {mode}")
        with self._lock:
            self._mode = mode
        if drift_mode:
            self.interrupt.set_drift_mode(drift_mode)
        return {"mode": self._mode}

    def bind_window(self, hwnd: int | None = None, private_isolate: bool = False) -> dict[str, Any]:
        cur_hwnd, cur_pid, cur_title, cur_proc = Win32WindowInspector.foreground_info()
        target_hwnd = hwnd or cur_hwnd
        with self._lock:
            self._bound_hwnd = target_hwnd
            self._bound_title = cur_title
        self.frames.set_private_app(cur_pid if private_isolate and cur_pid else None)
        return {
            "hwnd": target_hwnd,
            "pid": cur_pid,
            "title": cur_title,
            "process": cur_proc,
            "private_isolate": private_isolate,
        }

    def observe(self, include_uia: bool = True, max_uia: int = 60) -> dict[str, Any]:
        frame = self.frames.grab_once(force=True)
        controls = self.uia.snapshot(hwnd=frame.front_hwnd, fresh=True, limit=max_uia) if include_uia else []
        return {
            "seq": frame.seq,
            "mono_t": frame.mono_t,
            "width": frame.width,
            "height": frame.height,
            "front_hwnd": frame.front_hwnd,
            "front_title": frame.front_title,
            "front_process": frame.front_process,
            "masked_passwords": frame.masked_passwords,
            "data_url": frame.to_data_url(),
            "controls": [c.format_line() for c in controls],
        }

    def dispatch_command(
        self,
        cmd: ParsedCommand,
        *,
        turn: int = 1,
        index: int = 0,
        frame_t: float | None = None,
        request_t: float | None = None,
        headers_t: float | None = None,
        line_start_t: float | None = None,
        baseline_frame: FrameSample | None = None,
        confirm_frame: FrameSample | None = None,
    ) -> dict[str, Any]:
        line_done_t = self.clock.now()
        timing = ActionTiming(
            turn=turn,
            index=index,
            command=cmd.verb,
            mode=self.mode,
            frame_t=frame_t,
            request_t=request_t,
            headers_t=headers_t,
            line_start_t=line_start_t,
            line_done_t=line_done_t,
        )

        tripped, trip_reason = self.interrupt.tripped()
        if tripped:
            timing.outcome = f"interrupted:{trip_reason}"
            timing.dispatched_t = self.clock.now()
            self.telemetry.record(timing)
            return {"ok": False, "interrupted": True, "reason": trip_reason}

        if self.mode == "guide" and cmd.verb not in ("draw", "say", "note", "done", "wait", "point"):
            timing.outcome = "blocked_guide_mode"
            timing.dispatched_t = self.clock.now()
            self.telemetry.record(timing)
            return {
                "ok": False,
                "blocked": True,
                "reason": "Guide mode never operates inputs; emit arrow/box/step/answer instead.",
            }

        if self._on_safety_check is not None:
            safe, block_msg = self._on_safety_check(cmd.verb, cmd.args)
            if not safe:
                timing.outcome = f"blocked_safety:{block_msg}"
                timing.dispatched_t = self.clock.now()
                self.telemetry.record(timing)
                return {"ok": False, "blocked": True, "reason": block_msg}

        if cmd.verb == "draw":
            res_msg = self._on_draw(cmd.args["dsl"]) if self._on_draw else "overlay_unattached"
            timing.dispatched_t = self.clock.now()
            self.telemetry.record(timing)
            return {"ok": True, "mode": self.mode, "detail": res_msg}

        if cmd.verb == "wait":
            time.sleep(max(0.05, min(10.0, cmd.args.get("ms", 400) / 1000.0)))
            timing.dispatched_t = self.clock.now()
            self.telemetry.record(timing)
            return {"ok": True, "detail": "waited"}
        if cmd.verb in ("say", "note", "done"):
            timing.dispatched_t = self.clock.now()
            self.telemetry.record(timing)
            return {"ok": True, "detail": cmd.args.get("text", "")}

        if self.mode == "dry-run":
            timing.dispatched_t = self.clock.now()
            timing.outcome = "dry_run_preview"
            self.telemetry.record(timing)
            return {"ok": True, "mode": "dry-run", "would_run": cmd.raw_line}

        frame = baseline_frame or self.frames.latest() or self.frames.grab_once(force=True)
        norm_x = cmd.args.get("x")
        norm_y = cmd.args.get("y")
        el_item: UIControlItem | None = None
        if "ref" in cmd.args:
            ref_raw = cmd.args["ref"]
            el_item = self.uia.resolve_ref(ref_raw, hwnd=self._bound_hwnd or frame.front_hwnd)
            if el_item is None and ref_raw.startswith("@") and not ref_raw.startswith("@t"):
                try:
                    from ..overlay_and_pointing_v2 import OCR_POINTER
                    q_lbl = ref_raw.lstrip("@").strip().strip(chr(34) + chr(39))
                    ocr_pil = frame.to_pil()
                    ocr_hit = OCR_POINTER.find_target(ocr_pil, q_lbl)
                    if ocr_hit is not None:
                        norm_x = round((ocr_hit["cx"] * 1000.0) / max(1, ocr_pil.width), 1)
                        norm_y = round((ocr_hit["cy"] * 1000.0) / max(1, ocr_pil.height), 1)
                except Exception:
                    pass
            if el_item is None and norm_x is None:
                timing.outcome = "stale_target"
                timing.dispatched_t = self.clock.now()
                self.telemetry.record(timing)
                return {"ok": False, "error": "stale_target", "ref": ref_raw}
            if el_item is not None:
                norm_x = round((el_item.center[0] * 1000.0) / max(1, frame.width), 1)
                norm_y = round((el_item.center[1] * 1000.0) / max(1, frame.height), 1)

        if (
            confirm_frame is not None
            and norm_x is not None
            and norm_y is not None
            and cmd.verb in ("click", "double", "right", "press_el")
        ):
            latest_pil = self.frames.grab_once(force=True).to_pil()
            if not PatchGuard.patch_matches(confirm_frame.to_pil(), latest_pil, norm_x, norm_y):
                timing.outcome = "patch_moved"
                timing.dispatched_t = self.clock.now()
                self.telemetry.record(timing)
                return {
                    "ok": False,
                    "error": "target_moved",
                    "detail": "Screen changed at the click patch before execution.",
                }

        if (
            self.mode == "drive"
            and norm_x is not None
            and norm_y is not None
            and self._bound_hwnd
            and cmd.verb in ("click", "double", "right")
        ):
            px_chk = int((norm_x * frame.width) / 1000.0)
            py_chk = int((norm_y * frame.height) / 1000.0)
            if Win32WindowInspector.is_point_occluded(px_chk, py_chk, self._bound_hwnd):
                timing.outcome = "target_occluded"
                timing.dispatched_t = self.clock.now()
                self.telemetry.record(timing)
                return {
                    "ok": False,
                    "error": "target_occluded",
                    "detail": "Another window covers the target coordinates.",
                }

        self.frames.note_action()
        dispatch_mono = time.monotonic()

        if self.mode == "background":
            ok_bg, bg_detail = self._exec_background(cmd, frame, el_item, norm_x, norm_y)
            outcome_detail = bg_detail
            if not ok_bg:
                timing.outcome = f"bg_failed:{bg_detail}"
                timing.dispatched_t = self.clock.now()
                self.telemetry.record(timing)
                return {"ok": False, "error": bg_detail}
        else:
            self._exec_drive(cmd, frame, el_item, norm_x, norm_y)
            outcome_detail = f"drive:{cmd.verb}"

        timing.dispatched_t = self.clock.now()
        changed_frame = self.frames.wait_change_after(dispatch_mono, frame, timeout_s=1.1)
        if changed_frame is not None:
            timing.app_response_t = self.clock.from_mono(changed_frame.mono_t)
        self.telemetry.record(timing)

        return {
            "ok": True,
            "mode": self.mode,
            "detail": outcome_detail,
            "clocks_ms": timing.clocks(),
            "screen_changed": changed_frame is not None,
        }

    def _exec_background(
        self,
        cmd: ParsedCommand,
        frame: FrameSample,
        el_item: UIControlItem | None,
        norm_x: float | None,
        norm_y: float | None,
    ) -> tuple[bool, str]:
        target_hwnd = (el_item.hwnd if el_item else 0) or self._bound_hwnd or frame.front_hwnd
        if cmd.verb in ("click", "press_el") and el_item is not None:
            ok, msg = self.uia.background_invoke(el_item)
            if ok:
                return True, msg
            return self.uia.postmessage_click(target_hwnd, el_item.center[0], el_item.center[1])
        if cmd.verb == "click" and norm_x is not None and norm_y is not None:
            px = int((norm_x * frame.width) / 1000.0)
            py = int((norm_y * frame.height) / 1000.0)
            return self.uia.postmessage_click(target_hwnd, px, py)
        if cmd.verb == "type_el" and el_item is not None:
            return self.uia.background_set_value(el_item, cmd.args["text"])
        if cmd.verb == "type" and target_hwnd and os.name == "nt":
            for ch in cmd.args["text"]:
                ctypes.windll.user32.PostMessageW(wt.HWND(target_hwnd), 0x0102, ord(ch), 0)
                time.sleep(0.005)
            return True, "postmessage_wm_char"
        return False, f"unsupported_in_background:{cmd.verb}"

    def _exec_drive(
        self,
        cmd: ParsedCommand,
        frame: FrameSample,
        el_item: UIControlItem | None,
        norm_x: float | None,
        norm_y: float | None,
    ) -> None:
        focus_hwnd = (el_item.hwnd if el_item else 0) or self._bound_hwnd or frame.front_hwnd
        if focus_hwnd and os.name == "nt":
            try:
                from . import desktop_control as _dc
                _dc.focus(focus_hwnd)
            except Exception:
                pass
        if norm_x is not None and norm_y is not None:
            px = int((norm_x * frame.width) / 1000.0)
            py = int((norm_y * frame.height) / 1000.0)
            if cmd.verb == "click":
                send_tagged_mouse(px, py, "click", guard=self.interrupt)
            elif cmd.verb == "double":
                send_tagged_mouse(px, py, "double", guard=self.interrupt)
            elif cmd.verb == "right":
                send_tagged_mouse(px, py, "right", guard=self.interrupt)
            elif cmd.verb == "move":
                send_tagged_mouse(px, py, "move", guard=self.interrupt)
            elif cmd.verb == "scroll":
                send_tagged_mouse(px, py, "scroll", dy=int(cmd.args.get("dy", 240)), guard=self.interrupt)
        elif cmd.verb == "press_el" and el_item is not None:
            ok, _ = self.uia.background_invoke(el_item)
            if not ok:
                send_tagged_mouse(el_item.center[0], el_item.center[1], "click", guard=self.interrupt)
        elif cmd.verb == "type_el" and el_item is not None:
            send_tagged_mouse(el_item.center[0], el_item.center[1], "click", guard=self.interrupt)
            time.sleep(0.05)
            send_tagged_text(cmd.args["text"])
        elif cmd.verb == "type":
            send_tagged_text(cmd.args["text"])
        elif cmd.verb == "press":
            send_tagged_combo(cmd.args["combo"])
        elif cmd.verb == "drag":
            x1 = int((cmd.args["x1"] * frame.width) / 1000.0)
            y1 = int((cmd.args["y1"] * frame.height) / 1000.0)
            x2 = int((cmd.args["x2"] * frame.width) / 1000.0)
            y2 = int((cmd.args["y2"] * frame.height) / 1000.0)
            self._drag_points(x1, y1, x2, y2)

    def _drag_points(self, x1: int, y1: int, x2: int, y2: int, steps: int = 12) -> None:
        if os.name != "nt":
            return
        user32 = ctypes.windll.user32

        def _send(x: int, y: int, flags: int) -> None:
            self.interrupt.reset_anchor(x, y)
            ax, ay = _to_abs_virtual_coords(user32, x, y)
            inp = _INPUT(
                type=INPUT_MOUSE,
                iu=_INPUT_UNION(
                    mi=_MOUSEINPUT(
                        dx=ax,
                        dy=ay,
                        mouseData=0,
                        dwFlags=flags | MOUSEEVENTF_ABSOLUTE | 0x4000,
                        time=0,
                        dwExtraInfo=OUR_TAG,
                    )
                ),
            )
            user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))

        _send(x1, y1, MOUSEEVENTF_MOVE)
        _send(x1, y1, MOUSEEVENTF_LEFTDOWN)
        for i in range(1, steps + 1):
            t = i / steps
            _send(int(x1 + (x2 - x1) * t), int(y1 + (y2 - y1) * t), MOUSEEVENTF_MOVE)
            time.sleep(0.012)
        _send(x2, y2, MOUSEEVENTF_LEFTUP)



def _dedupe_stitch(chunks: list[str]) -> str:
    """Merge overlapping multi-page OCR text chunks without duplicate lines."""
    lines_out: list[str] = []
    seen_tail: collections.deque[str] = collections.deque(maxlen=14)
    for block in chunks:
        for raw_ln in block.splitlines():
            clean = " ".join(raw_ln.split()).strip()
            if not clean:
                continue
            low = clean.lower()
            if low in seen_tail:
                continue
            seen_tail.append(low)
            lines_out.append(clean)
    return "\\n".join(lines_out)


def read_full_document(
    runtime: DesktopRuntimeV2,
    *,
    max_chars: int = 16000,
    max_scrolls: int = 3,
) -> dict[str, Any]:
    """Read complete document/email/webpage text via UIA TextPattern + multi-scroll OCR stitch."""
    hwnd, _pid, title, proc = Win32WindowInspector.foreground_info()
    uia_parts: list[str] = []
    if os.name == "nt" and auto is not None and hwnd:
        try:
            with auto.UIAutomationInitializerInThread():
                root = auto.ControlFromHandle(hwnd)
                if root is not None:
                    q = collections.deque([root])
                    visited = 0
                    seen_texts: set[str] = set()
                    while q and visited < 320 and sum(len(s) for s in uia_parts) < max_chars:
                        ctrl = q.popleft()
                        visited += 1
                        try:
                            if getattr(ctrl, "IsPassword", False):
                                continue
                            txt_block = ""
                            tp = None
                            try:
                                tp = ctrl.GetTextPattern()
                            except Exception:
                                tp = None
                            if tp is not None and getattr(tp, "DocumentRange", None) is not None:
                                txt_block = (tp.DocumentRange.GetText(max_chars) or "").strip()
                            if not txt_block:
                                try:
                                    vp = ctrl.GetValuePattern()
                                    if vp and vp.Value:
                                        txt_block = str(vp.Value).strip()
                                except Exception:
                                    pass
                            if txt_block and len(txt_block) > 12 and txt_block not in seen_texts:
                                seen_texts.add(txt_block)
                                uia_parts.append(txt_block)
                            for ch in ctrl.GetChildren():
                                q.append(ch)
                        except Exception:
                            continue
        except Exception:
            pass

    joined_uia = "\\n\\n".join(uia_parts)[:max_chars]
    if len(joined_uia) >= 240:
        return {
            "ok": True,
            "source": "uia_text_pattern",
            "title": title,
            "process": proc,
            "chars": len(joined_uia),
            "text": joined_uia,
        }

    # Multi-scroll OCR fallback when webmail/PDF/canvas hides TextPattern
    ocr_pages: list[str] = []
    scrolled = 0
    try:
        from ..overlay_and_pointing_v2 import OCR_POINTER

        for step_i in range(max_scrolls + 1):
            frame = runtime.frames.grab_once(force=True)
            words = OCR_POINTER.ocr_words(frame.to_pil())
            if words:
                # Reconstruct visual rows by vertical y bucket
                rows: dict[int, list[tuple[int, str]]] = {}
                for w in words:
                    row_k = int(w["y"] // 18)
                    rows.setdefault(row_k, []).append((int(w["x"]), str(w["text"])))
                page_txt = "\\n".join(
                    " ".join(t for _x, t in sorted(rows[k])) for k in sorted(rows)
                )
                ocr_pages.append(page_txt)
            if step_i < max_scrolls:
                send_tagged_mouse(frame.width // 2, frame.height // 2, "scroll", dy=650, guard=runtime.interrupt)
                scrolled += 1
                time.sleep(0.32)
        for _ in range(scrolled):
            send_tagged_mouse(500, 500, "scroll", dy=-650, guard=runtime.interrupt)
            time.sleep(0.15)
    except Exception:
        pass

    stitched = _dedupe_stitch(ocr_pages)[:max_chars]
    final_txt = stitched if len(stitched) >= len(joined_uia) else joined_uia
    return {
        "ok": bool(final_txt),
        "source": "scroll_ocr_stitch" if len(stitched) >= len(joined_uia) else "uia_partial",
        "title": title,
        "process": proc,
        "scroll_pages": scrolled + 1,
        "chars": len(final_txt),
        "text": final_txt,
    }


def _launch_app_if_needed(app_hint: str) -> None:
    low = app_hint.strip().lower()
    if not low:
        return
    _hwnd, _pid, title, proc = Win32WindowInspector.foreground_info()
    if low in proc.lower() or low in title.lower():
        return
    import subprocess
    exe_map = {
        "notepad": "notepad.exe",
        "wordpad": "write.exe",
        "word": "winword.exe",
        "calc": "calc.exe",
        "calculator": "calc.exe",
        "edge": "msedge.exe",
        "chrome": "chrome.exe",
    }
    cmd = exe_map.get(low, low)
    try:
        subprocess.Popen([cmd], shell=True)
        time.sleep(0.95)
    except Exception:
        try:
            from . import pc_control
            pc_control.run("open_app", {"name": app_hint}, app_hint)
            time.sleep(0.9)
        except Exception:
            pass


def _paste_clipboard_text(text: str) -> None:
    """Place UTF-16 text on Win32 clipboard cleanly for ultra-fast Ctrl+V large typing."""
    if os.name != "nt":
        return
    import subprocess
    ps = "Set-Clipboard -Value ([Console]::In.ReadToEnd())"
    subprocess.run(
        ["powershell", "-NoProfile", "-Command", ps],
        input=text,
        text=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    send_tagged_combo("ctrl+v")


def write_in_app(
    runtime: DesktopRuntimeV2,
    *,
    app: str = "notepad",
    text: str,
    new_document: bool = False,
    field_hint: str = "",
) -> dict[str, Any]:
    """Open/focus app or web compose field, place cursor in editor, and type cleanly via Win32 keyboard."""
    from .safety_and_deciders_v2 import check_shell_or_secret_block
    blocked, blk_msg = check_shell_or_secret_block(text)
    if blocked:
        return {"ok": False, "blocked": True, "reason": blk_msg}

    if app:
        _launch_app_if_needed(app)

    hwnd, _pid, title, proc = Win32WindowInspector.foreground_info()
    if new_document and "notepad" in proc.lower():
        send_tagged_combo("ctrl+n")
        time.sleep(0.35)
        hwnd, _pid, title, proc = Win32WindowInspector.foreground_info()

    # Focus target field (explicit field_hint, else Edit/Document editor body)
    controls = runtime.uia.snapshot(hwnd=hwnd, fresh=True, limit=90)
    target_el: UIControlItem | None = None
    if field_hint:
        target_el = runtime.uia.resolve_ref(f"@\"{field_hint}\"", hwnd=hwnd)
    if target_el is None:
        editors = [c for c in controls if c.role in ("document", "edit") and not c.is_password]
        if editors:
            target_el = max(editors, key=lambda c: (c.rect[2] - c.rect[0]) * (c.rect[3] - c.rect[1]))

    if target_el is not None:
        send_tagged_mouse(target_el.center[0], target_el.center[1], "click", guard=runtime.interrupt)
        time.sleep(0.12)

    try:
        from ..overlay_and_pointing_v2 import OVERLAY
        OVERLAY.apply_dsl(f'card 24 24 "Typing in {proc or app} ({len(text)} chars) - Esc x2 to stop" @typing_hud color=cyan')
    except Exception:
        pass

    try:
        if len(text) > 900:
            _paste_clipboard_text(text)
        else:
            send_tagged_text(text, gap_s=0.008)
    finally:
        try:
            from ..overlay_and_pointing_v2 import OVERLAY
            OVERLAY.apply_dsl("erase @typing_hud")
        except Exception:
            pass

    return {
        "ok": True,
        "app": proc or app,
        "title": title,
        "chars_typed": len(text),
        "method": "clipboard_paste_fast" if len(text) > 900 else "win32_unicode_keystrokes",
    }


RUNTIME = DesktopRuntimeV2()

TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "desktop_set_mode",
            "description": "Switch Ultron desktop execution mode between dry-run, background (no cursor steal), drive (real pointer), and guide (draw annotations only).",
            "parameters": {
                "type": "object",
                "properties": {
                    "mode": {"type": "string", "enum": ["dry-run", "background", "drive", "guide"]},
                    "drift_mode": {"type": "string", "enum": ["sensitive", "standard", "controller"]},
                },
                "required": ["mode"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "desktop_observe_live",
            "description": "Capture current screen (with password fields masked) and structured UIA controls with stable @tN tokens.",
            "parameters": {
                "type": "object",
                "properties": {
                    "include_uia": {"type": "boolean"},
                    "private_isolate": {"type": "boolean"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "desktop_read_document",
            "description": "Read the ENTIRE visible document, email thread, or webpage (not just cropped snippet) using UIA TextPattern plus multi-scroll OCR stitching.",
            "parameters": {
                "type": "object",
                "properties": {
                    "max_chars": {"type": "integer"},
                    "max_scrolls": {"type": "integer"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "desktop_write_in_app",
            "description": "Open or focus an app (e.g. Notepad, Word, Edge/Chrome mail compose), focus the actual editor pane or named field, and type complete multi-line text using real Win32 keyboard input.",
            "parameters": {
                "type": "object",
                "properties": {
                    "app": {"type": "string", "description": "App name e.g. notepad, msedge, winword, or empty for active window"},
                    "text": {"type": "string", "description": "Full text or letter/application/code to type"},
                    "new_document": {"type": "boolean", "description": "Open fresh tab/document (Ctrl+N) first in Notepad"},
                    "field_hint": {"type": "string", "description": "Optional field label such as Subject, To, Search, or Message Body"},
                },
                "required": ["text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "desktop_telemetry",
            "description": "Return p50/p95 millisecond statistics for the six action clocks (observation, transport, inference, dispatch, app_response, feedback).",
            "parameters": {"type": "object", "properties": {}},
        },
    },
]

NAMES: set[str] = {t["function"]["name"] for t in TOOLS}


def run(name: str, args: dict[str, Any], said: str = "") -> str | dict[str, Any]:
    if name == "desktop_set_mode":
        return json.dumps(RUNTIME.set_mode(args["mode"], args.get("drift_mode")))
    if name == "desktop_observe_live":
        if args.get("private_isolate"):
            RUNTIME.bind_window(private_isolate=True)
        obs = RUNTIME.observe(include_uia=bool(args.get("include_uia", True)))
        return json.dumps(
            {
                "seq": obs["seq"],
                "front_title": obs["front_title"],
                "front_process": obs["front_process"],
                "masked_passwords": obs["masked_passwords"],
                "controls": obs["controls"][:45],
            },
            ensure_ascii=False,
        )
    if name == "desktop_read_document":
        return json.dumps(
            read_full_document(
                RUNTIME,
                max_chars=int(args.get("max_chars", 16000)),
                max_scrolls=int(args.get("max_scrolls", 3)),
            ),
            ensure_ascii=False,
        )
    if name == "desktop_write_in_app":
        return json.dumps(
            write_in_app(
                RUNTIME,
                app=str(args.get("app", "")),
                text=str(args["text"]),
                new_document=bool(args.get("new_document", False)),
                field_hint=str(args.get("field_hint", "")),
            ),
            ensure_ascii=False,
        )
    if name == "desktop_telemetry":
        return json.dumps(RUNTIME.telemetry.summary(), ensure_ascii=False)
    return json.dumps({"error": f"unknown tool {name}"})


def execute(action: str, args: dict[str, Any]) -> str:
    return run(action, args)