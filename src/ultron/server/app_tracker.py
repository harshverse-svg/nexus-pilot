"""Windows app-usage tracker for Ultron ("what apps did I use today?").

Every 5 s, records which app is in the foreground, unless the user has been
idle for 2+ minutes. Only app names are stored (never window titles: they can
hold email subjects or document names that would then reach the cloud model).
Data stays in ~/.openjarvis/app_usage.db as seconds per app per day.
"""

from __future__ import annotations

import logging
import sqlite3
import sys
import threading
import time
from datetime import date, timedelta
from typing import Any

from ultron.core.paths import get_config_dir

logger = logging.getLogger(__name__)

DB_PATH = get_config_dir() / "app_usage.db"
INTERVAL_S = 5
IDLE_LIMIT_S = 120

# Friendly names for common executables; anything else is title-cased.
_NAMES = {
    "msedge": "Microsoft Edge",
    "chrome": "Google Chrome",
    "firefox": "Firefox",
    "brave": "Brave",
    "code": "VS Code",
    "cursor": "Cursor",
    "devenv": "Visual Studio",
    "idea64": "IntelliJ IDEA",
    "pycharm64": "PyCharm",
    "windowsterminal": "Windows Terminal",
    "cmd": "Command Prompt",
    "powershell": "PowerShell",
    "pwsh": "PowerShell",
    "explorer": "File Explorer",
    "claude": "Claude",
    "winword": "Word",
    "excel": "Excel",
    "powerpnt": "PowerPoint",
    "outlook": "Outlook",
    "olk": "Outlook",
    "onenote": "OneNote",
    "teams": "Microsoft Teams",
    "ms-teams": "Microsoft Teams",
    "telegram": "Telegram",
    "whatsapp": "WhatsApp",
    "spotify": "Spotify",
    "vlc": "VLC",
    "notepad": "Notepad",
    "unity": "Unity",
    "slack": "Slack",
    "discord": "Discord",
    "zoom": "Zoom",
    "obs64": "OBS Studio",
    "photoshop": "Photoshop",
    "afterfx": "After Effects",
    "premiere": "Premiere Pro",
}
_IGNORE = {
    "lockapp",
    "searchhost",
    "shellexperiencehost",
    "startmenuexperiencehost",
    "applicationframehost",
}

_started = False
_lock = threading.Lock()
_current = ""


def _db() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH, timeout=10)
    con.execute(
        "CREATE TABLE IF NOT EXISTS usage (day TEXT, app TEXT, seconds INTEGER, PRIMARY KEY (day, app))"
    )
    return con


def _foreground_app() -> str | None:
    """Friendly name of the foreground app, or None if idle/locked/unknown."""
    import ctypes
    import ctypes.wintypes as w

    import psutil

    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32

    class LASTINPUTINFO(ctypes.Structure):
        _fields_ = [("cbSize", w.UINT), ("dwTime", w.DWORD)]

    info = LASTINPUTINFO(cbSize=ctypes.sizeof(LASTINPUTINFO))
    if user32.GetLastInputInfo(ctypes.byref(info)):
        if (kernel32.GetTickCount() - info.dwTime) / 1000 > IDLE_LIMIT_S:
            return None
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return None
    pid = w.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    try:
        exe = psutil.Process(pid.value).name()
    except (psutil.Error, ValueError):
        return None
    key = exe.lower().removesuffix(".exe")
    if key in _IGNORE:
        return None
    return _NAMES.get(key, key.replace("_", " ").title())


def _loop() -> None:
    global _current
    con = _db()
    while True:
        try:
            app = _foreground_app()
            _current = app or ""
            if app:
                con.execute(
                    "INSERT INTO usage VALUES (?, ?, ?) ON CONFLICT(day, app) DO UPDATE SET seconds = seconds + ?",
                    (date.today().isoformat(), app, INTERVAL_S, INTERVAL_S),
                )
                con.commit()
        except Exception:
            logger.debug("App tracker sample failed", exc_info=True)
        time.sleep(INTERVAL_S)


def start() -> None:
    """Start the background sampler once (Windows only)."""
    global _started
    with _lock:
        if _started or sys.platform != "win32":
            return
        _started = True
    threading.Thread(target=_loop, name="ultron-app-tracker", daemon=True).start()


def usage(day: str = "today", top: int = 10) -> dict[str, Any]:
    """Minutes per app for 'today', 'yesterday' or an ISO date (YYYY-MM-DD)."""
    d = {"today": date.today(), "yesterday": date.today() - timedelta(days=1)}.get(
        str(day).lower().strip()
    )
    if d is None:
        try:
            d = date.fromisoformat(str(day).strip())
        except ValueError:
            d = date.today()
    with _db() as con:
        rows = con.execute(
            "SELECT app, seconds FROM usage WHERE day = ? ORDER BY seconds DESC LIMIT ?",
            (d.isoformat(), max(1, min(int(top or 10), 30))),
        ).fetchall()
    return {
        "day": d.isoformat(),
        "total_minutes": round(sum(s for _, s in rows) / 60),
        "apps": [{"app": a, "minutes": round(s / 60, 1)} for a, s in rows],
        "current_app": _current or None,
    }


if __name__ == "__main__":  # self-check: one sample, then today's totals
    print("foreground now:", _foreground_app())
    print(usage("today", 5))
