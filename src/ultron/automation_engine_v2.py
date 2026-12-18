"""OpenUltron Autonomous Automation Engine v2.

Adds deep end-to-end Windows automation capabilities on top of DesktopRuntimeV2,
WorkflowManager, RoutineRecorder, OverlayEngineV2 & LocalOCRPointer:

1. AutomationSchedulerV2 (SQLite + croniter):
   - Cron expressions ("0 9 * * 1-5")
   - Fixed intervals (every N seconds)
   - Folder Watchers (triggers workflow with {{file_path}}, {{file_name}}, {{file_ext}})
   - Window-Focus Context Rules (auto-switches Ultron mode / triggers on app activation)
   - Opt-in Clipboard Entity Watcher (detects errors/URLs/paths without stealing focus)

2. MacroRecorderV2 (Passive WH_MOUSE_LL / WH_KEYBOARD_LL -> Deterministic Workflow):
   - Records user's physical clicks + UIA control metadata (role, name, process) and
     coalesces printable keystrokes into safe Workflow steps.
   - Automatically scrubs typing inside UIA `IsPassword` fields to prevent secret capture.
   - Inserts `wait_for` UIA guards across window/app transitions.

3. SemanticRecallV2 (`embeddinggemma:latest` local vector memory + TF fallback):
   - Indexes workflows, saved routines, and per-app notes into local SQLite cosine vectors
     using local Ollama `embeddinggemma:latest` (zero cloud egress, <1s offline recall).

4. RollbackManagerV2 & StepVerifierV2:
   - Atomic pre-automation file undo manifests (`get_config_dir()/checkpoints/<id>`).
   - Post-step UIA/OCR assertion verification reducing silent multi-step workflow drift.
"""

from __future__ import annotations

import collections
import ctypes
import ctypes.wintypes as wt
import hashlib
import json
import math
import os
import re
import shutil
import sqlite3
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

import httpx
from fastapi import APIRouter, HTTPException, Request

from ultron.core.paths import get_config_dir

from .overlay_and_pointing_v2 import OCR_POINTER
from .server.desktop_runtime_v2 import (
    OUR_TAG,
    RUNTIME,
    Win32WindowInspector,
)
from .voice_workflows_routines_v2 import (
    APP_NOTES,
    ROUTINES,
    WORKFLOWS,
)

try:
    from croniter import croniter  # type: ignore
except ImportError:
    croniter = None

try:
    import uiautomation as auto  # type: ignore
except ImportError:
    auto = None


TriggerKind = Literal["cron", "interval", "folder_watch", "window_focus", "clipboard_pattern"]
TargetKind = Literal["workflow", "pilot_goal", "mode_switch"]


# ---------------------------------------------------------------------------
# 1. Local Semantic Recall (Ollama `embeddinggemma:latest` + Lexical Fallback)
# ---------------------------------------------------------------------------


def _cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na <= 1e-12 or nb <= 1e-12:
        return 0.0
    return dot / (na * nb)


class SemanticRecallV2:
    """Indexes workflows, routines & app notes locally with embeddinggemma:latest."""

    def __init__(self, db_path: Path | None = None) -> None:
        self._db_path = db_path or (get_config_dir() / "semantic_v2.db")
        self._lock = threading.Lock()
        self._ollama_emb_url = "http://127.0.0.1:11434/api/embeddings"
        self._model = "embeddinggemma:latest"
        self._init_db()

    def _conn(self) -> sqlite3.Connection:
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self._db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._lock, self._conn() as c:
            c.execute(
                """
                CREATE TABLE IF NOT EXISTS items (
                    item_id TEXT PRIMARY KEY,
                    kind TEXT NOT NULL,
                    title TEXT NOT NULL,
                    body TEXT NOT NULL,
                    vector_json TEXT NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )

    def _embed(self, text: str) -> tuple[list[float], bool]:
        try:
            with httpx.Client(timeout=httpx.Timeout(2.5, connect=0.6)) as client:
                r = client.post(
                    self._ollama_emb_url,
                    json={"model": self._model, "prompt": text[:1500]},
                )
                if r.status_code == 200:
                    vec = r.json().get("embedding")
                    if isinstance(vec, list) and vec:
                        return [float(x) for x in vec], True
        except Exception:
            pass
        return [], False

    @staticmethod
    def _trigram_score(q: str, text: str) -> float:
        def _ngrams(s: str) -> set[str]:
            clean = re.sub(r"\s+", " ", s.lower()).strip()
            words = set(re.findall(r"[a-z0-9]{2,}", clean))
            tris = {clean[i : i + 3] for i in range(max(0, len(clean) - 2))}
            return words | tris

        qa = _ngrams(q)
        tb = _ngrams(text)
        if not qa or not tb:
            return 0.0
        return len(qa & tb) / float(math.sqrt(len(qa) * len(tb)))

    def upsert(self, item_id: str, kind: str, title: str, body: str) -> None:
        vec, _ = self._embed(f"{kind}: {title}\n{body}")
        with self._lock, self._conn() as c:
            c.execute(
                """
                INSERT INTO items(item_id, kind, title, body, vector_json, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(item_id) DO UPDATE SET
                    kind=excluded.kind,
                    title=excluded.title,
                    body=excluded.body,
                    vector_json=excluded.vector_json,
                    updated_at=excluded.updated_at
                """,
                (item_id, kind, title[:200], body[:1800], json.dumps(vec), time.time()),
            )

    def reindex_all(self) -> dict[str, int]:
        counts = {"workflows": 0, "routines": 0, "app_notes": 0}
        for wf in WORKFLOWS.list_workflows():
            desc = f"trigger={wf.get('trigger', '')} app={wf.get('app', '')} steps={len(wf.get('steps', []))}"
            self.upsert(f"wf:{wf['name']}", "workflow", wf["name"], desc)
            counts["workflows"] += 1

        try:
            rfile = get_config_dir() / "routines.json"
            if rfile.exists():
                for r in json.loads(rfile.read_text(encoding="utf-8")):
                    self.upsert(
                        f"rt:{r.get('id', r.get('goal', '')[:16])}",
                        "routine",
                        r.get("goal", "Saved routine"),
                        json.dumps(r.get("steps", [])[:8], ensure_ascii=False),
                    )
                    counts["routines"] += 1
        except Exception:
            pass

        for app, notes in APP_NOTES.list_all().items():
            self.upsert(f"an:{app}", "app_note", app, "; ".join(notes))
            counts["app_notes"] += 1

        return counts

    def search(self, query: str, limit: int = 5) -> list[dict[str, Any]]:
        q_vec, has_emb = self._embed(query)
        with self._lock, self._conn() as c:
            rows = c.execute("SELECT item_id, kind, title, body, vector_json FROM items").fetchall()
        scored: list[tuple[float, dict[str, Any]]] = []
        for row in rows:
            vec = json.loads(row["vector_json"] or "[]")
            text_blob = f"{row['title']} {row['body']}"
            sim = (
                _cosine(q_vec, vec)
                if has_emb and vec
                else self._trigram_score(query, text_blob)
            )
            if sim >= 0.22:
                scored.append(
                    (
                        sim,
                        {
                            "item_id": row["item_id"],
                            "kind": row["kind"],
                            "title": row["title"],
                            "body": row["body"],
                            "score": round(sim, 3),
                            "method": "embeddinggemma" if (has_emb and vec) else "trigram",
                        },
                    )
                )
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [it for _s, it in scored[:limit]]


# ---------------------------------------------------------------------------
# 2. Atomic Rollback Checkpoints for File-Based Automations
# ---------------------------------------------------------------------------

MAX_CHECKPOINT_BYTES = 50 * 1024 * 1024  # 50 MB total safety cap per batch


class RollbackManagerV2:
    """Snapshots affected file paths before batch automation so Undo restores cleanly."""

    def __init__(self, root: Path | None = None) -> None:
        self._root = root or (get_config_dir() / "checkpoints")
        self._lock = threading.Lock()

    def snapshot_files(self, label: str, paths: list[str]) -> dict[str, Any]:
        batch_id = f"chk_{int(time.time())}_{uuid.uuid4().hex[:6]}"
        batch_dir = self._root / batch_id
        batch_dir.mkdir(parents=True, exist_ok=True)
        entries: list[dict[str, Any]] = []
        total_bytes = 0

        for idx, raw_p in enumerate(paths):
            src = Path(raw_p).expanduser().resolve()
            if not src.exists() or not src.is_file():
                entries.append({"orig_path": str(src), "existed": False, "backup": None})
                continue
            sz = src.stat().st_size
            if total_bytes + sz > MAX_CHECKPOINT_BYTES:
                entries.append({"orig_path": str(src), "existed": True, "backup": None, "skipped": "exceeds_50mb_cap"})
                continue
            bak = batch_dir / f"{idx}_{src.name}"
            shutil.copy2(src, bak)
            total_bytes += sz
            entries.append({"orig_path": str(src), "existed": True, "backup": str(bak)})

        manifest = {
            "batch_id": batch_id,
            "label": label[:120],
            "created_at": time.time(),
            "total_bytes": total_bytes,
            "entries": entries,
            "restored": False,
        }
        (batch_dir / "manifest.json").write_text(
            json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        return {"batch_id": batch_id, "files_backed_up": len([e for e in entries if e.get("backup")]), "bytes": total_bytes}

    def list_checkpoints(self, limit: int = 12) -> list[dict[str, Any]]:
        if not self._root.exists():
            return []
        items: list[dict[str, Any]] = []
        for d in sorted(self._root.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
            mf = d / "manifest.json"
            if mf.exists():
                try:
                    data = json.loads(mf.read_text(encoding="utf-8"))
                    items.append(
                        {
                            "batch_id": data["batch_id"],
                            "label": data["label"],
                            "created_at": data["created_at"],
                            "total_bytes": data["total_bytes"],
                            "count": len(data.get("entries", [])),
                            "restored": data.get("restored", False),
                        }
                    )
                except Exception:
                    continue
            if len(items) >= limit:
                break
        return items

    def rollback(self, batch_id: str) -> dict[str, Any]:
        with self._lock:
            mf = self._root / batch_id / "manifest.json"
            if not mf.exists():
                return {"ok": False, "error": f"checkpoint_not_found:{batch_id}"}
            data = json.loads(mf.read_text(encoding="utf-8"))
            restored = 0
            for ent in data.get("entries", []):
                orig = Path(ent["orig_path"])
                bak = ent.get("backup")
                if bak and Path(bak).exists():
                    orig.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(bak, orig)
                    restored += 1
            data["restored"] = True
            data["restored_at"] = time.time()
            mf.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
            return {"ok": True, "batch_id": batch_id, "restored_files": restored}


# ---------------------------------------------------------------------------
# 3. Post-Step Visual Assertion Verifier
# ---------------------------------------------------------------------------


class StepVerifierV2:
    """Confirms expected UI control or text appeared after executing a workflow/Pilot step."""

    @staticmethod
    def verify_expected(
        *,
        expected_control: str = "",
        expected_text: str = "",
        timeout_s: float = 4.0,
    ) -> dict[str, Any]:
        deadline = time.monotonic() + max(0.3, min(15.0, timeout_s))
        while time.monotonic() < deadline:
            if expected_control:
                if RUNTIME.uia.resolve_ref(expected_control) is not None:
                    return {"verified": True, "via": "uia_control", "target": expected_control}
            if expected_text:
                frame = RUNTIME.frames.grab_once(force=True)
                hit = OCR_POINTER.find_target(frame.to_pil(), expected_text)
                if hit is not None:
                    return {"verified": True, "via": "windows_media_ocr", "target": expected_text, "match": hit}
            time.sleep(0.25)
        return {
            "verified": False,
            "expected_control": expected_control,
            "expected_text": expected_text,
        }


# ---------------------------------------------------------------------------
# 4. Passive GUI Macro Recorder -> Deterministic Workflows Compiler
# ---------------------------------------------------------------------------

_WH_KEYBOARD_LL = 13
_WH_MOUSE_LL = 14
_WM_LBUTTONDOWN = 0x0201
_WM_KEYDOWN = 0x0100
_VK_CTRL = 0x11
_VK_SHIFT = 0x10
_VK_ALT = 0x12
_VK_RETURN = 0x0D
_VK_TAB = 0x09
_VK_BACK = 0x08
_VK_ESCAPE = 0x1B


class _M_STRUCT(ctypes.Structure):
    _fields_ = [
        ("pt", wt.POINT),
        ("mouseData", wt.DWORD),
        ("flags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _K_STRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wt.DWORD),
        ("scanCode", wt.DWORD),
        ("flags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


def _inspect_point_uia(x: int, y: int) -> tuple[str, str, bool]:
    """Return (role, name, is_password) under (x, y) safely."""
    if os.name != "nt" or auto is None:
        return "", "", False
    try:
        with auto.UIAutomationInitializerInThread():
            c = auto.ControlFromPoint(int(x), int(y))
            if c is None:
                return "", "", False
            role = (c.ControlTypeName or "").replace("Control", "").lower()
            name = (c.Name or "").strip()[:80]
            is_pwd = bool(getattr(c, "IsPassword", False))
            return role, ("[PASSWORD]" if is_pwd else name), is_pwd
    except Exception:
        return "", "", False


def _focused_is_password() -> bool:
    if os.name != "nt" or auto is None:
        return False
    try:
        with auto.UIAutomationInitializerInThread():
            c = auto.GetFocusedControl()
            return bool(c and getattr(c, "IsPassword", False))
    except Exception:
        return False


class MacroRecorderV2:
    """Passively records user mouse/keyboard demos and compiles portable Workflows."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._recording = False
        self._events: list[dict[str, Any]] = []
        self._char_buf: list[str] = []
        self._last_app: str = ""
        self._stop_evt = threading.Event()
        self._thread: threading.Thread | None = None
        self._thread_id: int = 0

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "recording": self._recording,
                "event_count": len(self._events),
                "preview": list(self._events[-8:]),
            }

    def start(self) -> dict[str, Any]:
        with self._lock:
            if self._recording:
                return {"recording": True, "already_running": True}
            self._events.clear()
            self._char_buf.clear()
            self._recording = True
            self._stop_evt.clear()
        self._thread = threading.Thread(target=self._pump, name="ultron-macro-rec", daemon=True)
        self._thread.start()
        return {"recording": True}

    def stop_and_compile(self, workflow_name: str = "", trigger: str = "", save: bool = True) -> dict[str, Any]:
        with self._lock:
            self._flush_chars_locked()
            self._recording = False
            recorded = list(self._events)
        self._stop_evt.set()
        if os.name == "nt" and self._thread_id:
            try:
                ctypes.windll.user32.PostThreadMessageW(self._thread_id, 0x0012, 0, 0)
            except Exception:
                pass

        steps: list[dict[str, Any]] = []
        prev_proc = ""
        for ev in recorded:
            proc = ev.get("process", "")
            if proc and prev_proc and proc != prev_proc and ev.get("target"):
                steps.append({"action": "wait_for", "target": ev["target"], "timeout_s": 5.0})
            if ev["action"] == "click":
                steps.append({"action": "click", "target": ev.get("target") or f"{ev['x']} {ev['y']}"})
            elif ev["action"] == "type":
                steps.append({"action": "type", "text": ev["text"], "target": ev.get("target", "")})
            elif ev["action"] == "press":
                steps.append({"action": "press", "text": ev["combo"]})
            prev_proc = proc

        saved_info: dict[str, Any] = {}
        if save and workflow_name.strip() and steps:
            primary_app = recorded[0].get("process", "") if recorded else ""
            saved_info = WORKFLOWS.save_workflow(
                workflow_name.strip(),
                trigger.strip() or f"run {workflow_name.strip()}",
                steps,
                app=primary_app,
            )
        return {"recording": False, "steps": steps, "saved": saved_info}

    def _flush_chars_locked(self) -> None:
        if self._char_buf:
            txt = "".join(self._char_buf)
            self._char_buf.clear()
            self._events.append({"action": "type", "text": txt, "process": self._last_app})

    def _pump(self) -> None:
        if os.name != "nt":
            return
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        self._thread_id = int(kernel32.GetCurrentThreadId())
        HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wt.WPARAM, wt.LPARAM)

        def _ms_cb(code: int, wp: int, lp: int) -> int:
            if code >= 0 and wp == _WM_LBUTTONDOWN:
                ms = ctypes.cast(lp, ctypes.POINTER(_M_STRUCT)).contents
                if ms.dwExtraInfo != OUR_TAG:
                    px, py = int(ms.pt.x), int(ms.pt.y)
                    threading.Thread(target=self._record_click, args=(px, py), daemon=True).start()
            return user32.CallNextHookEx(None, code, wp, lp)

        def _kb_cb(code: int, wp: int, lp: int) -> int:
            if code >= 0 and wp == _WM_KEYDOWN:
                kb = ctypes.cast(lp, ctypes.POINTER(_K_STRUCT)).contents
                if kb.dwExtraInfo != OUR_TAG:
                    self._record_key(int(kb.vkCode), int(kb.scanCode), user32)
            return user32.CallNextHookEx(None, code, wp, lp)

        m_proc = HOOKPROC(_ms_cb)
        k_proc = HOOKPROC(_kb_cb)
        hmod = kernel32.GetModuleHandleW(None)
        hm = user32.SetWindowsHookExW(_WH_MOUSE_LL, m_proc, hmod, 0)
        hk = user32.SetWindowsHookExW(_WH_KEYBOARD_LL, k_proc, hmod, 0)
        msg = wt.MSG()
        try:
            while not self._stop_evt.is_set():
                if user32.GetMessageW(ctypes.byref(msg), None, 0, 0) <= 0:
                    break
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            if hm:
                user32.UnhookWindowsHookEx(hm)
            if hk:
                user32.UnhookWindowsHookEx(hk)
            self._thread_id = 0

    def _record_click(self, x: int, y: int) -> None:
        _, _, _, proc = Win32WindowInspector.foreground_info()
        role, name, _is_pwd = _inspect_point_uia(x, y)
        target = f'@{name}' if name and name != "[PASSWORD]" else ""
        with self._lock:
            if not self._recording:
                return
            self._flush_chars_locked()
            self._last_app = proc
            self._events.append(
                {
                    "action": "click",
                    "x": x,
                    "y": y,
                    "role": role,
                    "target": target,
                    "process": proc,
                }
            )

    def _record_key(self, vk: int, sc: int, user32: Any) -> None:
        if vk in (_VK_CTRL, _VK_SHIFT, _VK_ALT, 0x5B, 0x5C, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5):
            return
        if _focused_is_password():
            with self._lock:
                self._flush_chars_locked()
                if not self._events or self._events[-1].get("text") != "{{secret_input}}":
                    self._events.append({"action": "type", "text": "{{secret_input}}", "process": self._last_app})
            return

        _, _, _, proc = Win32WindowInspector.foreground_info()
        ctrl_down = bool(user32.GetAsyncKeyState(_VK_CTRL) & 0x8000)
        alt_down = bool(user32.GetAsyncKeyState(_VK_ALT) & 0x8000)

        with self._lock:
            if not self._recording:
                return
            self._last_app = proc
            if ctrl_down or alt_down or vk in (_VK_RETURN, _VK_TAB, _VK_ESCAPE, _VK_BACK):
                self._flush_chars_locked()
                mods = (["ctrl"] if ctrl_down else []) + (["alt"] if alt_down else [])
                key_map = {_VK_RETURN: "enter", _VK_TAB: "tab", _VK_ESCAPE: "esc", _VK_BACK: "backspace"}
                kname = key_map.get(vk, chr(vk).lower() if 48 <= vk <= 90 else f"vk_{vk}")
                self._events.append({"action": "press", "combo": "+".join([*mods, kname]), "process": proc})
                return

            # Translate printable character via ToUnicode
            kb_state = (ctypes.c_ubyte * 256)()
            if user32.GetAsyncKeyState(_VK_SHIFT) & 0x8000:
                kb_state[0x10] = 0x80
            buf = ctypes.create_unicode_buffer(8)
            n = user32.ToUnicode(vk, sc, kb_state, buf, 8, 0)
            if n > 0 and buf.value.isprintable():
                self._char_buf.append(buf.value[:n])


# ---------------------------------------------------------------------------
# 5. Autonomous Multi-Trigger Automation Scheduler (SQLite + croniter)
# ---------------------------------------------------------------------------


def _read_clipboard_text() -> str:
    if os.name != "nt":
        return ""
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    if not user32.OpenClipboard(None):
        return ""
    try:
        # CF_UNICODETEXT = 13
        handle = user32.GetClipboardData(13)
        if not handle:
            return ""
        ptr = kernel32.GlobalLock(handle)
        if not ptr:
            return ""
        try:
            return ctypes.wstring_at(ptr) or ""
        finally:
            kernel32.GlobalUnlock(handle)
    except Exception:
        return ""
    finally:
        user32.CloseClipboard()


class AutomationSchedulerV2:
    """Runs cron, interval, folder-watch, window-focus & clipboard-pattern triggers."""

    def __init__(self, db_path: Path | None = None) -> None:
        self._db_path = db_path or (get_config_dir() / "automations_v2.db")
        self._lock = threading.Lock()
        self._running = False
        self._thread: threading.Thread | None = None
        self._folder_seen: dict[str, dict[str, float]] = {}
        self._last_focus_key: str = ""
        self._last_clip_hash: str = ""
        self._clipboard_watch_enabled: bool = False
        self._init_db()

    def _conn(self) -> sqlite3.Connection:
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        c = sqlite3.connect(self._db_path, check_same_thread=False)
        c.row_factory = sqlite3.Row
        return c

    def _init_db(self) -> None:
        with self._lock, self._conn() as c:
            c.execute(
                """
                CREATE TABLE IF NOT EXISTS rules (
                    rule_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    trigger_kind TEXT NOT NULL,
                    trigger_spec_json TEXT NOT NULL,
                    target_kind TEXT NOT NULL,
                    target_spec_json TEXT NOT NULL,
                    last_run_at REAL NOT NULL DEFAULT 0.0,
                    next_run_at REAL NOT NULL DEFAULT 0.0,
                    created_at REAL NOT NULL
                )
                """
            )
            c.execute(
                """
                CREATE TABLE IF NOT EXISTS runs (
                    run_id TEXT PRIMARY KEY,
                    rule_id TEXT NOT NULL,
                    rule_name TEXT NOT NULL,
                    fired_at REAL NOT NULL,
                    reason TEXT NOT NULL,
                    outcome_json TEXT NOT NULL
                )
                """
            )

    def create_rule(
        self,
        *,
        name: str,
        trigger_kind: TriggerKind,
        trigger_spec: dict[str, Any],
        target_kind: TargetKind,
        target_spec: dict[str, Any],
        enabled: bool = True,
    ) -> dict[str, Any]:
        rule_id = uuid.uuid4().hex[:10]
        now = time.time()
        next_at = self._compute_next_run(trigger_kind, trigger_spec, now)
        with self._lock, self._conn() as c:
            c.execute(
                """
                INSERT INTO rules(rule_id, name, enabled, trigger_kind, trigger_spec_json,
                                  target_kind, target_spec_json, last_run_at, next_run_at, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 0.0, ?, ?)
                """,
                (
                    rule_id,
                    name.strip()[:80],
                    1 if enabled else 0,
                    trigger_kind,
                    json.dumps(trigger_spec),
                    target_kind,
                    json.dumps(target_spec),
                    next_at,
                    now,
                ),
            )
        return {"rule_id": rule_id, "name": name.strip(), "next_run_at": next_at}

    @staticmethod
    def _compute_next_run(kind: str, spec: dict[str, Any], base_ts: float) -> float:
        if kind == "interval":
            secs = max(5.0, float(spec.get("seconds", 60.0)))
            return base_ts + secs
        if kind == "cron" and croniter is not None:
            expr = str(spec.get("expr", "0 9 * * *"))
            try:
                return float(croniter(expr, base_ts).get_next(float))
            except Exception:
                return base_ts + 3600.0
        return 0.0

    def list_rules(self) -> list[dict[str, Any]]:
        with self._lock, self._conn() as c:
            rows = c.execute("SELECT * FROM rules ORDER BY created_at DESC").fetchall()
        return [
            {
                "rule_id": r["rule_id"],
                "name": r["name"],
                "enabled": bool(r["enabled"]),
                "trigger_kind": r["trigger_kind"],
                "trigger_spec": json.loads(r["trigger_spec_json"]),
                "target_kind": r["target_kind"],
                "target_spec": json.loads(r["target_spec_json"]),
                "last_run_at": r["last_run_at"],
                "next_run_at": r["next_run_at"],
            }
            for r in rows
        ]

    def set_enabled(self, rule_id: str, enabled: bool) -> bool:
        with self._lock, self._conn() as c:
            cur = c.execute("UPDATE rules SET enabled = ? WHERE rule_id = ?", (1 if enabled else 0, rule_id))
            return cur.rowcount > 0

    def delete_rule(self, rule_id: str) -> bool:
        with self._lock, self._conn() as c:
            cur = c.execute("DELETE FROM rules WHERE rule_id = ?", (rule_id,))
            return cur.rowcount > 0

    def recent_runs(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock, self._conn() as c:
            rows = c.execute(
                "SELECT * FROM runs ORDER BY fired_at DESC LIMIT ?", (max(1, min(100, limit)),)
            ).fetchall()
        return [
            {
                "run_id": r["run_id"],
                "rule_id": r["rule_id"],
                "rule_name": r["rule_name"],
                "fired_at": r["fired_at"],
                "reason": r["reason"],
                "outcome": json.loads(r["outcome_json"]),
            }
            for r in rows
        ]

    def set_clipboard_watch(self, enabled: bool) -> bool:
        with self._lock:
            self._clipboard_watch_enabled = bool(enabled)
            return self._clipboard_watch_enabled

    def start(self) -> None:
        with self._lock:
            if self._running:
                return
            self._running = True
        self._thread = threading.Thread(target=self._loop, name="ultron-auto-sched", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        with self._lock:
            self._running = False

    def _loop(self) -> None:
        while True:
            with self._lock:
                if not self._running:
                    return
                clip_on = self._clipboard_watch_enabled
            try:
                self._tick(clip_on)
            except Exception:
                pass
            time.sleep(2.0)

    def _tick(self, clip_on: bool) -> None:
        now = time.time()
        rules = [r for r in self.list_rules() if r["enabled"]]
        if not rules:
            return

        _hwnd, _pid, front_title, front_proc = Win32WindowInspector.foreground_info()
        focus_key = f"{front_proc}:{front_title}".lower()

        clip_text = ""
        if clip_on:
            raw_clip = _read_clipboard_text().strip()
            if raw_clip:
                h = hashlib.sha1(raw_clip.encode("utf-8", errors="ignore")).hexdigest()
                if h != self._last_clip_hash:
                    self._last_clip_hash = h
                    clip_text = raw_clip[:1200]

        for r in rules:
            kind = r["trigger_kind"]
            spec = r["trigger_spec"]
            fired_reason = ""
            extra_params: dict[str, str] = {}

            if kind in ("cron", "interval"):
                nxt = float(r["next_run_at"] or 0.0)
                if nxt > 0 and now >= nxt:
                    fired_reason = f"{kind} schedule due"
                    next_ts = self._compute_next_run(kind, spec, now)
                    with self._lock, self._conn() as c:
                        c.execute("UPDATE rules SET last_run_at = ?, next_run_at = ? WHERE rule_id = ?", (now, next_ts, r["rule_id"]))

            elif kind == "folder_watch":
                folder = Path(str(spec.get("path", ""))).expanduser()
                glob_pat = str(spec.get("glob", "*"))
                if folder.is_dir():
                    cur_snap = {
                        str(p): p.stat().st_mtime
                        for p in folder.glob(glob_pat)
                        if p.is_file()
                    }
                    prev_snap = self._folder_seen.get(r["rule_id"])
                    self._folder_seen[r["rule_id"]] = cur_snap
                    if prev_snap is not None:
                        changed = [p for p, mt in cur_snap.items() if prev_snap.get(p, -1) < mt]
                        if changed:
                            first = Path(changed[0])
                            fired_reason = f"folder_watch file: {first.name}"
                            extra_params = {
                                "file_path": str(first),
                                "file_name": first.name,
                                "file_ext": first.suffix,
                            }

            elif kind == "window_focus" and focus_key != self._last_focus_key:
                match_txt = str(spec.get("match", "")).lower()
                if match_txt and match_txt in focus_key:
                    fired_reason = f"window_focus matched {front_proc}"
                    extra_params = {"front_process": front_proc, "front_title": front_title}

            elif kind == "clipboard_pattern" and clip_text:
                rx_pat = str(spec.get("regex", ""))
                if rx_pat and re.search(rx_pat, clip_text, re.I):
                    fired_reason = f"clipboard_pattern matched {rx_pat}"
                    extra_params = {"clipboard": clip_text[:300]}

            if fired_reason:
                self._execute_target(r, fired_reason, extra_params, now)

        self._last_focus_key = focus_key

    def _execute_target(
        self,
        rule: dict[str, Any],
        reason: str,
        params: dict[str, str],
        now: float,
    ) -> None:
        tkind = rule["target_kind"]
        tspec = rule["target_spec"]
        outcome: dict[str, Any] = {}
        try:
            if tkind == "workflow":
                merged = {**(tspec.get("params") or {}), **params}
                outcome = WORKFLOWS.run_workflow(str(tspec.get("name", "")), merged)
            elif tkind == "mode_switch":
                outcome = RUNTIME.set_mode(tspec.get("mode", "background"), tspec.get("drift_mode"))
            elif tkind == "pilot_goal":
                from .live_mcp_and_bridge_v2 import ORCHESTRATOR
                goal = str(tspec.get("goal", ""))
                for k, v in params.items():
                    goal = goal.replace(f"{{{{{k}}}}}", v)
                outcome = ORCHESTRATOR.start_task_async(goal, max_turns=int(tspec.get("max_turns", 6)))
        except Exception as exc:
            outcome = {"ok": False, "error": str(exc)}

        with self._lock, self._conn() as c:
            c.execute(
                "INSERT INTO runs(run_id, rule_id, rule_name, fired_at, reason, outcome_json) VALUES (?, ?, ?, ?, ?, ?)",
                (uuid.uuid4().hex[:10], rule["rule_id"], rule["name"], now, reason, json.dumps(outcome, ensure_ascii=False)),
            )


SEMANTIC = SemanticRecallV2()
ROLLBACKS = RollbackManagerV2()
MACRO_REC = MacroRecorderV2()
AUTOMATIONS = AutomationSchedulerV2()


# ---------------------------------------------------------------------------
# FastAPI Router + OpenUltron _modules() Plugin Exports
# ---------------------------------------------------------------------------


def _local_guard(request: Request, json_body: bool = False) -> None:
    from ultron.live_mcp_and_bridge_v2 import _verify_local_request
    _verify_local_request(request, json_body=json_body)


automation_v2_router = APIRouter(prefix="/v1/ultron/v2", tags=["ultron-automations-v2"])


@automation_v2_router.get("/automations")
async def api_list_automations(request: Request) -> dict[str, Any]:
    _local_guard(request)
    return {
        "rules": AUTOMATIONS.list_rules(),
        "runs": AUTOMATIONS.recent_runs(20),
        "clipboard_watch": AUTOMATIONS._clipboard_watch_enabled,
        "croniter_available": croniter is not None,
    }


@automation_v2_router.post("/automations")
async def api_create_automation(request: Request) -> dict[str, Any]:
    _local_guard(request)
    body = await request.json()
    return AUTOMATIONS.create_rule(
        name=body["name"],
        trigger_kind=body["trigger_kind"],
        trigger_spec=body.get("trigger_spec", {}),
        target_kind=body["target_kind"],
        target_spec=body.get("target_spec", {}),
        enabled=bool(body.get("enabled", True)),
    )


@automation_v2_router.post("/automations/{rule_id}/toggle")
async def api_toggle_automation(rule_id: str, request: Request) -> dict[str, Any]:
    _local_guard(request)
    body = await request.json()
    return {"ok": AUTOMATIONS.set_enabled(rule_id, bool(body.get("enabled", True)))}


@automation_v2_router.delete("/automations/{rule_id}")
async def api_delete_automation(rule_id: str, request: Request) -> dict[str, Any]:
    _local_guard(request)
    return {"deleted": AUTOMATIONS.delete_rule(rule_id)}


@automation_v2_router.post("/automations/clipboard-watch")
async def api_clipboard_watch(request: Request) -> dict[str, Any]:
    _local_guard(request)
    body = await request.json()
    return {"clipboard_watch": AUTOMATIONS.set_clipboard_watch(bool(body.get("enabled", False)))}


@automation_v2_router.get("/macro/status")
async def api_macro_status(request: Request) -> dict[str, Any]:
    _local_guard(request)
    return MACRO_REC.status()


@automation_v2_router.post("/macro/start")
async def api_macro_start(request: Request) -> dict[str, Any]:
    _local_guard(request)
    return MACRO_REC.start()


@automation_v2_router.post("/macro/stop")
async def api_macro_stop(request: Request) -> dict[str, Any]:
    _local_guard(request)
    body = await request.json()
    res = MACRO_REC.stop_and_compile(
        workflow_name=str(body.get("workflow_name", "")),
        trigger=str(body.get("trigger", "")),
        save=bool(body.get("save", True)),
    )
    if res.get("saved"):
        SEMANTIC.reindex_all()
    return res


@automation_v2_router.post("/semantic/reindex")
async def api_semantic_reindex(request: Request) -> dict[str, Any]:
    _local_guard(request)
    return {"indexed": SEMANTIC.reindex_all()}


@automation_v2_router.get("/semantic/search")
async def api_semantic_search(request: Request, q: str = "", limit: int = 5) -> dict[str, Any]:
    _local_guard(request)
    if not q.strip():
        return {"results": []}
    return {"results": SEMANTIC.search(q, limit=limit)}


@automation_v2_router.get("/rollback")
async def api_list_rollbacks(request: Request) -> dict[str, Any]:
    _local_guard(request)
    return {"checkpoints": ROLLBACKS.list_checkpoints()}


@automation_v2_router.post("/rollback/snapshot")
async def api_snapshot_files(request: Request) -> dict[str, Any]:
    _local_guard(request)
    body = await request.json()
    return ROLLBACKS.snapshot_files(str(body.get("label", "Manual snapshot")), list(body.get("paths", [])))


@automation_v2_router.post("/rollback/{batch_id}/restore")
async def api_restore_rollback(batch_id: str, request: Request) -> dict[str, Any]:
    _local_guard(request)
    return ROLLBACKS.rollback(batch_id)


@automation_v2_router.post("/verify-step")
async def api_verify_step(request: Request) -> dict[str, Any]:
    _local_guard(request)
    body = await request.json()
    return StepVerifierV2.verify_expected(
        expected_control=str(body.get("expected_control", "")),
        expected_text=str(body.get("expected_text", "")),
        timeout_s=float(body.get("timeout_s", 4.0)),
    )


TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "automation_manage",
            "description": "Create, list, toggle, or delete scheduled/event-driven background automations (cron, interval, folder_watch, window_focus, clipboard_pattern).",
            "parameters": {
                "type": "object",
                "properties": {
                    "op": {"type": "string", "enum": ["list", "create", "delete", "toggle"]},
                    "rule_id": {"type": "string"},
                    "name": {"type": "string"},
                    "trigger_kind": {"type": "string", "enum": ["cron", "interval", "folder_watch", "window_focus", "clipboard_pattern"]},
                    "trigger_spec": {"type": "object"},
                    "target_kind": {"type": "string", "enum": ["workflow", "pilot_goal", "mode_switch"]},
                    "target_spec": {"type": "object"},
                    "enabled": {"type": "boolean"},
                },
                "required": ["op"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "macro_record",
            "description": "Start or stop passive GUI demonstration recording and compile non-secret user actions into a reusable local Workflow.",
            "parameters": {
                "type": "object",
                "properties": {
                    "op": {"type": "string", "enum": ["start", "stop", "status"]},
                    "workflow_name": {"type": "string"},
                    "trigger": {"type": "string"},
                },
                "required": ["op"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "semantic_workflow_recall",
            "description": "Semantically search saved Workflows, Routines & App Notes using local Ollama embeddinggemma:latest.",
            "parameters": {
                "type": "object",
                "properties": {
                    "op": {"type": "string", "enum": ["search", "reindex"]},
                    "query": {"type": "string"},
                    "limit": {"type": "integer"},
                },
                "required": ["op"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "rollback_manage",
            "description": "Snapshot files before bulk automation or undo a previous file automation checkpoint.",
            "parameters": {
                "type": "object",
                "properties": {
                    "op": {"type": "string", "enum": ["list", "snapshot", "restore"]},
                    "label": {"type": "string"},
                    "paths": {"type": "array", "items": {"type": "string"}},
                    "batch_id": {"type": "string"},
                },
                "required": ["op"],
            },
        },
    },
]

NAMES: set[str] = {t["function"]["name"] for t in TOOLS}


def run(name: str, args: dict[str, Any], said: str = "") -> str | dict[str, Any]:
    if name == "automation_manage":
        op = args["op"]
        if op == "list":
            return json.dumps({"rules": AUTOMATIONS.list_rules(), "runs": AUTOMATIONS.recent_runs(10)}, ensure_ascii=False)
        if op == "create":
            return json.dumps(
                AUTOMATIONS.create_rule(
                    name=args["name"],
                    trigger_kind=args["trigger_kind"],
                    trigger_spec=args.get("trigger_spec", {}),
                    target_kind=args["target_kind"],
                    target_spec=args.get("target_spec", {}),
                    enabled=bool(args.get("enabled", True)),
                ),
                ensure_ascii=False,
            )
        if op == "toggle":
            return json.dumps({"ok": AUTOMATIONS.set_enabled(args["rule_id"], bool(args.get("enabled", True)))})
        if op == "delete":
            return json.dumps({"deleted": AUTOMATIONS.delete_rule(args["rule_id"])})

    if name == "macro_record":
        op = args["op"]
        if op == "status":
            return json.dumps(MACRO_REC.status(), ensure_ascii=False)
        if op == "start":
            return json.dumps(MACRO_REC.start(), ensure_ascii=False)
        if op == "stop":
            res = MACRO_REC.stop_and_compile(
                workflow_name=args.get("workflow_name", ""),
                trigger=args.get("trigger", ""),
                save=bool(args.get("workflow_name")),
            )
            if res.get("saved"):
                SEMANTIC.reindex_all()
            return json.dumps(res, ensure_ascii=False)

    if name == "semantic_workflow_recall":
        if args["op"] == "reindex":
            return json.dumps({"indexed": SEMANTIC.reindex_all()}, ensure_ascii=False)
        return json.dumps({"results": SEMANTIC.search(args.get("query", said), limit=int(args.get("limit", 5)))}, ensure_ascii=False)

    if name == "rollback_manage":
        op = args["op"]
        if op == "list":
            return json.dumps({"checkpoints": ROLLBACKS.list_checkpoints()}, ensure_ascii=False)
        if op == "snapshot":
            return json.dumps(ROLLBACKS.snapshot_files(args.get("label", "Agent snapshot"), args.get("paths", [])), ensure_ascii=False)
        if op == "restore":
            return json.dumps(ROLLBACKS.rollback(args["batch_id"]), ensure_ascii=False)

    return json.dumps({"error": f"unknown tool {name}"})


def execute(action: str, args: dict[str, Any]) -> str:
    return run(action, args)
