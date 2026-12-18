"""Ultron browser control: a visible, separate "Ultron Edge" (own profile).

The user signs in to sites once, by hand, in this window; Ultron reuses those
sessions but never types passwords (password fields are refused in code) and
never touches the user's everyday Edge profile.

Safety (OWASP LLM01/LLM06): page text is untrusted. Opening a site the user
didn't name, and clicking anything that looks like buy/pay/send/delete/submit,
is only *prepared* ({"confirm": ...}) and runs after the user's "yes".

Playwright's sync API is bound to one thread, so a single worker thread owns
the browser and other threads hand it jobs through a queue.
"""

from __future__ import annotations

import os
import queue
import re
import threading
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from ultron.core.paths import get_config_dir

PROFILE_DIR = get_config_dir() / "ultron-edge-profile"


def _browser_binary() -> dict[str, str]:
    """Edge if installed, else Brave (same engine). Ultron keeps its own profile."""
    roots = [
        root
        for key in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA")
        if (root := os.environ.get(key))
    ]
    if any(Path(r, "Microsoft/Edge/Application/msedge.exe").exists() for r in roots):
        return {"channel": "msedge"}
    for root in roots:
        exe = Path(root, "BraveSoftware/Brave-Browser/Application/brave.exe")
        if exe.exists():
            return {"executable_path": str(exe)}
    return {"channel": "msedge"}


TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "browser_open",
            "description": (
                "Open a URL in Ultron's OWN separate browser window (not signed in to the user's accounts). Only when "
                "the user says 'your browser'/'Ultron browser', or for DevTools (F12). For the user's own browser "
                "(Edge, 'my browser', a page already open) use open_website, desktop_elements and desktop_click."
            ),
            "parameters": {
                "type": "object",
                "properties": {"url": {"type": "string"}},
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_read",
            "description": "Read the current page in Ultron's browser: title, URL, visible text and the clickable buttons/links.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_click",
            "description": "Click a button or link on the current page by its visible text.",
            "parameters": {
                "type": "object",
                "properties": {"text": {"type": "string"}},
                "required": ["text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_type",
            "description": "Type text into a field on the current page, found by its label or placeholder; optionally press Enter after.",
            "parameters": {
                "type": "object",
                "properties": {
                    "field": {"type": "string"},
                    "text": {"type": "string"},
                    "press_enter": {"type": "boolean"},
                },
                "required": ["field", "text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_key",
            "description": "Press a key in the page, e.g. Enter, Tab, Escape, PageDown, PageUp, ArrowDown.",
            "parameters": {
                "type": "object",
                "properties": {"key": {"type": "string"}},
                "required": ["key"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_devtools",
            "description": "Open the browser developer tools (F12) for the current page.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
]
NAMES = {t["function"]["name"] for t in TOOLS}

_RISKY_CLICK = re.compile(
    r"\b(buy|pay|purchase|order|checkout|place order|book|donate|subscribe|send|post|publish|submit|"
    r"delete|remove|transfer|confirm|accept|agree|sign out|log ?out|unsubscribe|withdraw|deposit)\b",
    re.I,
)
_KEYS = {
    "enter",
    "tab",
    "escape",
    "pagedown",
    "pageup",
    "arrowdown",
    "arrowup",
    "arrowleft",
    "arrowright",
    "home",
    "end",
    "backspace",
    "space",
    "f5",
}


class _Worker:
    """Owns Playwright + the persistent Edge context on one thread."""

    def __init__(self) -> None:
        self._jobs: queue.Queue = queue.Queue()
        self._ctx: Any = None
        self._devtools = False
        threading.Thread(target=self._loop, name="ultron-browser", daemon=True).start()

    def call(self, fn: Callable[[Any], Any], timeout: float = 60) -> Any:
        done: queue.Queue = queue.Queue(maxsize=1)
        self._jobs.put((fn, done))
        ok, value = done.get(timeout=timeout)
        if not ok:
            raise value
        return value

    def _page(self, devtools: bool = False) -> Any:
        from playwright.sync_api import sync_playwright

        alive = False
        if self._ctx is not None:
            try:
                alive = bool(self._ctx.pages) or self._ctx.new_page() is not None
            except Exception:
                alive = False
        if not alive or (devtools and not self._devtools):
            if self._ctx is not None:
                try:
                    self._ctx.close()
                except Exception:
                    pass
            if not hasattr(self, "_pw"):
                self._pw = sync_playwright().start()
            PROFILE_DIR.mkdir(parents=True, exist_ok=True)
            self._ctx = self._pw.chromium.launch_persistent_context(
                str(PROFILE_DIR),
                **_browser_binary(),
                headless=False,
                no_viewport=True,
                # Keep Edge's sandbox ON (Playwright disables it by default):
                # this browser visits untrusted pages.
                chromium_sandbox=True,
                # No "Restore pages" bubble after an unclean exit: it's a separate
                # window that can steal keys meant for the page.
                args=["--start-maximized", "--hide-crash-restore-bubble"]
                + (["--auto-open-devtools-for-tabs"] if devtools else []),
            )
            self._devtools = devtools
            # One clean tab: drop tabs restored from the last session so Ultron
            # never acts on a tab the user can't see.
            for extra in self._ctx.pages[1:]:
                extra.close()
            self._active = (
                self._ctx.pages[0] if self._ctx.pages else self._ctx.new_page()
            )
            # Links that open a new tab become the tab Ultron works on.
            self._ctx.on("page", lambda p: setattr(self, "_active", p))
        active = getattr(self, "_active", None)
        if active is None or active.is_closed():
            pages = self._ctx.pages
            active = self._active = pages[-1] if pages else self._ctx.new_page()
        return active

    def _loop(self) -> None:
        while True:
            fn, done = self._jobs.get()
            try:
                done.put((True, fn(self)))
            except Exception as exc:  # report back, keep the worker alive
                done.put((False, exc))


_worker: _Worker | None = None
_wlock = threading.Lock()
_last_f12 = 0.0


def _w() -> _Worker:
    global _worker
    with _wlock:
        if _worker is None:
            _worker = _Worker()
        return _worker


def _ultron_edge_hwnd() -> int | None:
    """Top-level window of the Ultron Edge (the msedge process using PROFILE_DIR)."""
    import ctypes
    import ctypes.wintypes as w

    import psutil

    user32 = ctypes.windll.user32
    profile = str(PROFILE_DIR).lower()
    pids = set()
    for p in psutil.process_iter(["name", "cmdline"]):
        try:
            if (p.info["name"] or "").lower() in (
                "msedge.exe",
                "brave.exe",
            ) and profile in " ".join(p.info["cmdline"] or []).lower():
                pids.add(p.pid)
        except psutil.Error:
            pass
    found: list[int] = []

    @ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    def each(hwnd: int, _lp: int) -> bool:
        pid = w.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if (
            pid.value in pids
            and user32.IsWindowVisible(hwnd)
            and user32.GetWindowTextLengthW(hwnd)
        ):
            n = user32.GetWindowTextLengthW(hwnd)
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            # The main browser window's title ends in "Microsoft Edge"; pop-ups
            # (restore bubble, prompts) don't. Prefer the main window.
            (
                found.insert(0, hwnd)
                if "edge" in buf.value.lower()
                else found.append(hwnd)
            )
        return True

    user32.EnumWindows(each, 0)
    return found[0] if found else None


def _confirm_f12_prompt() -> None:
    """Edge asks "Open DevTools?" the first time F12 is pressed in a profile.

    The user asked Ultron to press F12, so answer Edge's own prompt for them
    with real clicks: tick "Remember my decision" (so it never asks again in
    the Ultron profile) and click "Open DevTools". Only this exact prompt.
    """
    import time

    import uiautomation as auto

    from ultron.server import desktop_control as d

    with auto.UIAutomationInitializerInThread():
        for _ in range(10):  # the prompt takes a moment to appear
            time.sleep(0.2)
            win = auto.ControlFromHandle(d._user32.GetForegroundWindow())
            els = (
                {e.name.lower(): e for e in d._snapshot(win, fresh=True)} if win else {}
            )
            if "open devtools" in els:
                if "remember my decision" in els:
                    d.click_at(
                        els["remember my decision"].x, els["remember my decision"].y
                    )
                    time.sleep(0.15)
                d.click_at(els["open devtools"].x, els["open devtools"].y)
                return


def _named_by_user(host: str, said: str) -> bool:
    base = host.lower().removeprefix("www.")
    return bool(base) and (base in said.lower() or base.split(".")[0] in said.lower())


def _locate(page: Any, text: str) -> Any:
    pat = re.compile(re.escape(text), re.I)
    for loc in (
        page.get_by_role("button", name=pat),
        page.get_by_role("link", name=pat),
        page.get_by_role("menuitem", name=pat),
        page.get_by_role("tab", name=pat),
        page.get_by_text(pat),
    ):
        if loc.count():
            return loc.first
    return None


# -- tools ------------------------------------------------------------------------


def run(name: str, args: dict[str, Any], said: str) -> Any:
    if name == "browser_open":
        raw = str(args.get("url", "")).strip()[:500]
        url = raw if raw.startswith(("http://", "https://")) else f"https://{raw}"
        host = urlparse(url).hostname or ""
        if urlparse(url).scheme not in ("http", "https") or not host:
            return "That isn't a web address I can open."
        if not _named_by_user(host, said):
            return {
                "confirm": f"I'd like to open {host} in the Ultron browser. Say yes to open it, or cancel.",
                "action": "browser_goto",
                "args": {"url": url},
            }
        return execute("browser_goto", {"url": url})

    if name == "browser_read":

        def read(w: _Worker) -> dict[str, Any]:
            page = w._page()
            text = (
                page.inner_text("body", timeout=10000)
                if page.url != "about:blank"
                else ""
            )
            clickable = page.eval_on_selector_all(
                "a, button, [role=button], input[type=submit]",
                "els => els.filter(e => e.offsetParent !== null)"
                ".map(e => (e.innerText || e.value || e.getAttribute('aria-label') || '').trim())"
                ".filter(t => t && t.length < 60).slice(0, 40)",
            )
            return {
                "title": page.title(),
                "url": page.url,
                "text": re.sub(r"\s+", " ", text)[:3000],
                "clickable": list(dict.fromkeys(clickable)),
            }

        return {"page": _w().call(read)}

    if name == "browser_click":
        target = str(args.get("text", "")).strip()[:100]
        if not target:
            return "What should I click?"
        if _RISKY_CLICK.search(target):
            return {
                "confirm": f"I'm about to click “{target}” in the Ultron browser. That may buy, send, submit or "
                "change something. Say yes to click it, or cancel.",
                "action": "browser_click",
                "args": {"text": target},
            }
        return execute("browser_click", {"text": target})

    if name == "browser_type":
        field, text = (
            str(args.get("field", "")).strip()[:100],
            str(args.get("text", ""))[:2000],
        )
        if re.search(r"pass(word|code)|\bpin\b|otp|cvv|card number", field, re.I):
            return "I don't type passwords, PINs, codes or card numbers. Please type that yourself in the Ultron browser."

        def type_(w: _Worker) -> str:
            page = w._page()
            pat = re.compile(re.escape(field), re.I)
            loc = None
            for cand in (
                page.get_by_label(pat),
                page.get_by_placeholder(pat),
                page.get_by_role("textbox", name=pat),
                page.get_by_role("searchbox", name=pat),
                page.get_by_role("combobox", name=pat),
            ):
                if cand.count():
                    loc = cand.first
                    break
            if loc is None:
                return f"I couldn't find a field called {field} on this page."
            if (loc.get_attribute("type") or "").lower() == "password" or re.search(
                r"pass(word|code)|\bpin\b|otp|cvv", field, re.I
            ):
                return "I don't type passwords, PINs or codes. Please type that one yourself in the Ultron browser."
            loc.fill(text)
            if args.get("press_enter"):
                loc.press("Enter")
            return f"Typed into {field}."

        return _w().call(type_)

    if name == "browser_key":
        key = str(args.get("key", "")).strip().lower().replace(" ", "")
        if key == "f12":
            return execute("browser_devtools", {})
        if key not in _KEYS:
            return f"I can press {', '.join(sorted(_KEYS))}."
        canon = {
            "pagedown": "PageDown",
            "pageup": "PageUp",
            "arrowdown": "ArrowDown",
            "arrowup": "ArrowUp",
            "arrowleft": "ArrowLeft",
            "arrowright": "ArrowRight",
        }.get(key, key.capitalize())
        return _w().call(
            lambda w: (w._page().keyboard.press(canon), f"Pressed {canon}.")[1]
        )

    if name == "browser_devtools":
        return execute("browser_devtools", {})

    return f"Unknown browser tool {name}"


def execute(action: str, args: dict[str, Any]) -> str:
    if action == "browser_goto":

        def go(w: _Worker) -> str:
            page = w._page()
            page.goto(args["url"], wait_until="domcontentloaded", timeout=30000)
            page.bring_to_front()
            return f"Opened {page.title() or urlparse(args['url']).hostname} in the Ultron browser."

        return _w().call(go)

    if action == "browser_click":

        def click(w: _Worker) -> str:
            page = w._page()
            loc = _locate(page, args["text"])
            if loc is None:
                return f"I couldn't find “{args['text']}” on this page."
            loc.click(timeout=10000)
            page.wait_for_load_state("domcontentloaded", timeout=15000)
            return f"Clicked “{args['text']}”. Now on: {page.title()}."

        return _w().call(click)

    if action == "browser_devtools":
        import time

        # F12 toggles: if the model fires two F12-ish tools in one go, the
        # second would close DevTools again. Ignore repeats within 3 s.
        global _last_f12
        if time.monotonic() - _last_f12 < 3:
            return "Developer tools are already open in the Ultron browser."
        _last_f12 = time.monotonic()
        from ultron.server.ultron_brain import desktop_control_enabled

        if desktop_control_enabled():
            # Real F12: bring the Ultron Edge to the front and press F12 at the OS
            # level (instant, keeps the page and its state).
            from ultron.server import desktop_control

            _w().call(lambda w: w._page().bring_to_front())
            hwnd = _ultron_edge_hwnd()
            if hwnd and desktop_control.focus(hwnd):
                desktop_control.press("f12")
                _confirm_f12_prompt()
                return "Pressed F12: developer tools toggled in the Ultron browser."
        # Desktop control off (ULTRON_DISABLE_DESKTOP_CONTROL), or Windows refused
        # focus: relaunch with DevTools on through Playwright, open tabs restored.
        # No OS-level input on this path (issue #30).

        def dev(w: _Worker) -> str:
            open_urls: list[str] = []
            active_idx = 0
            was_devtools_alive = False
            if w._ctx is not None:
                try:
                    live_pages = [p for p in w._ctx.pages if not p.is_closed()]
                    open_urls = [p.url for p in live_pages]
                    active = getattr(w, "_active", None)
                    if active in live_pages:
                        active_idx = live_pages.index(active)
                    was_devtools_alive = bool(
                        getattr(w, "_devtools", False) and live_pages
                    )
                except Exception:
                    open_urls = []

            first_page = w._page(devtools=True)
            if was_devtools_alive:
                first_page.bring_to_front()
                return "Developer tools are open in the Ultron browser."

            restored = [first_page]
            if open_urls:
                if open_urls[0] and open_urls[0] != "about:blank":
                    first_page.goto(
                        open_urls[0], wait_until="domcontentloaded", timeout=30000
                    )
                for tab_url in open_urls[1:]:
                    tab = w._ctx.new_page()
                    if tab_url and tab_url != "about:blank":
                        tab.goto(tab_url, wait_until="domcontentloaded", timeout=30000)
                    restored.append(tab)
                target = (
                    restored[active_idx] if active_idx < len(restored) else restored[0]
                )
                w._active = target
                target.bring_to_front()
            return "Developer tools are open in the Ultron browser."

        return _w().call(dev, timeout=90)

    return f"Unknown browser action {action}"
