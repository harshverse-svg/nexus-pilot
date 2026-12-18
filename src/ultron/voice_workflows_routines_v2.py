"""OpenUltron Voice Speculative Pipeline, Instant Grammar, Workflows, Routines & App Notes v2.

Unifies:
- Freefall `audio/early.py` & `audio/local_speech.py` + OpenSky `speech.js`: Adaptive dBFS
  early speculative STT (NVIDIA Parakeet-TDT-0.6B-v3 / Canary-180M-Flash via optional
  `onnx_asr`, seamlessly falling back to OpenUltron's installed CPU `faster_whisper`).
- Freefall `instant.py` + OpenSky `commands.js`: Stateful 15s scroll follow-up,
  `BROWSER_ONLY` tab/nav guards, smart `open <domain.tld>`, multilingual quick commands,
  and clipboard region copy / timed screen recording.
- OpenSky `workflows.js`: Safe parameterized local JSON workflows with `{{field}}`
  literal substitution, `wait_for`/`expect` UIA assertions, and cross-step window locks.
- Freefall `tasks/routines.py`: Automatic coordinate-free portable Routine synthesis from
  succeeded tasks (strictly excluding secrets/passwords).
- Freefall `app_notes.py`: Thread/atomic-file-safe per-app instructions (max 10 apps x
  5 sanitized single-line rules) injected ONLY when the bound/front app matches.
"""

from __future__ import annotations

import collections
import hashlib
import json
import os
import re
import subprocess
import tempfile
import threading
import time
import urllib.parse
import webbrowser
from dataclasses import asdict, dataclass, field
from pathlib import Path

from ultron.core.paths import get_config_dir
from typing import Any, Callable, Literal

import numpy as np

from .overlay_and_pointing_v2 import OCR_POINTER, OVERLAY
from .server.desktop_runtime_v2 import (
    RUNTIME,
    ParsedCommand,
    Win32WindowInspector,
    send_tagged_combo,
    send_tagged_mouse,
)

try:
    import onnx_asr  # type: ignore
except ImportError:
    onnx_asr = None

try:
    from faster_whisper import WhisperModel  # type: ignore
except ImportError:
    WhisperModel = None


DATA_DIR = get_config_dir()

_BROWSER_PROCS = frozenset(
    {
        "msedge.exe",
        "chrome.exe",
        "brave.exe",
        "firefox.exe",
        "opera.exe",
        "vivaldi.exe",
        "arc.exe",
    }
)

# Prompt-injection / fake chat-template sanitizer (Freefall prompt.py plain_note)
_NOTE_MARKERS = re.compile(
    r"`{3,}|~{3,}|<\|[^|<>]*\|>|</?\s*(?:system|user|assistant|developer|instructions?|tool)\b[^>]*>|"
    r"\[/?INST\]|<<\s*/?\s*SYS\s*>>|^[#>\s]+|[-=_*]{3,}",
    re.I,
)


def plain_note(text: str) -> str:
    """Sanitize a per-app note into a single harmless line stripping markup & role tags."""
    out = " ".join(str(text).split())
    while True:
        cleaned = " ".join(_NOTE_MARKERS.sub(" ", out).split())
        if cleaned == out:
            return cleaned[:160]
        out = cleaned


# ---------------------------------------------------------------------------
# Early Speculative STT + CPU ONNX Parakeet / Canary / Faster-Whisper Engine
# ---------------------------------------------------------------------------

SUPPORTED_ASR_MODELS = {
    "faster-whisper-base.en": {"backend": "faster_whisper", "id": "base.en", "vram_gb": 0.0},
    "faster-whisper-tiny.en": {"backend": "faster_whisper", "id": "tiny.en", "vram_gb": 0.0},
    "parakeet-tdt-0.6b-v3": {"backend": "onnx_asr", "id": "nemo-parakeet-tdt-0.6b-v3", "vram_gb": 0.0},
    "canary-180m-flash": {"backend": "onnx_asr", "id": "nemo-canary-180m-flash", "vram_gb": 0.0},
}


class ASREngineV2:
    """CPU-resident multi-backend ASR preserving RTX 3050 6GB VRAM for Gemma/vision."""

    def __init__(self, preferred_model: str = "faster-whisper-base.en") -> None:
        self._lock = threading.Lock()
        self.preferred_model = preferred_model
        self._model_obj: Any = None
        self._loaded_name: str = ""

    def status(self) -> dict[str, Any]:
        return {
            "preferred": self.preferred_model,
            "loaded": self._loaded_name or None,
            "onnx_asr_installed": onnx_asr is not None,
            "faster_whisper_installed": WhisperModel is not None,
            "available_profiles": list(SUPPORTED_ASR_MODELS.keys()),
        }

    def select_model(self, name: str) -> dict[str, Any]:
        if name not in SUPPORTED_ASR_MODELS:
            raise ValueError(f"Unsupported ASR profile: {name}")
        with self._lock:
            self.preferred_model = name
            self._model_obj = None
            self._loaded_name = ""
        return self.status()

    def _ensure_loaded(self) -> tuple[str, Any]:
        with self._lock:
            if self._model_obj is not None and self._loaded_name == self.preferred_model:
                return SUPPORTED_ASR_MODELS[self.preferred_model]["backend"], self._model_obj

            spec = SUPPORTED_ASR_MODELS.get(self.preferred_model, SUPPORTED_ASR_MODELS["faster-whisper-base.en"])
            if spec["backend"] == "onnx_asr" and onnx_asr is not None:
                try:
                    self._model_obj = onnx_asr.load_model(spec["id"], quantization="int8")
                    self._loaded_name = self.preferred_model
                    return "onnx_asr", self._model_obj
                except Exception:
                    pass

            if WhisperModel is not None:
                fw_id = spec["id"] if spec["backend"] == "faster_whisper" else "base.en"
                self._model_obj = WhisperModel(fw_id, device="cpu", compute_type="int8")
                self._loaded_name = f"faster-whisper-{fw_id}"
                return "faster_whisper", self._model_obj

            return "none", None

    def transcribe(self, pcm_f32: np.ndarray, sample_rate: int = 16000) -> str:
        if pcm_f32.size < int(sample_rate * 0.12):
            return ""
        backend, model = self._ensure_loaded()
        if model is None:
            return ""
        if sample_rate != 16000:
            # Lightweight linear resample to 16 kHz mono
            n_out = int(len(pcm_f32) * 16000 / sample_rate)
            idx = np.linspace(0, len(pcm_f32) - 1, max(1, n_out))
            pcm_f32 = np.interp(idx, np.arange(len(pcm_f32)), pcm_f32).astype(np.float32)

        if backend == "onnx_asr":
            try:
                res = model.recognize(pcm_f32, sample_rate=16000)
                return str(res or "").strip()
            except Exception:
                return ""
        if backend == "faster_whisper":
            try:
                segs, _info = model.transcribe(pcm_f32, beam_size=1, vad_filter=True)
                return " ".join(s.text.strip() for s in segs if s.text).strip()
            except Exception:
                return ""
        return ""


class EarlySpeculativeSTT:
    """Adaptive dBFS VAD + early speculative decoding before utterance end."""

    def __init__(
        self,
        asr: ASREngineV2,
        *,
        sample_rate: int = 16000,
        pause_ms: int = 260,
        partial_interval_ms: int = 420,
    ) -> None:
        self.asr = asr
        self.sample_rate = sample_rate
        self.pause_ms = pause_ms
        self.partial_interval_ms = partial_interval_ms
        self._lock = threading.Lock()
        self._chunks: list[np.ndarray] = []
        self._noise_dbfs = -52.0
        self._speaking = False
        self._last_voice_t = 0.0
        self._last_spec_t = 0.0
        self._spec_text = ""
        self._spec_epoch = 0

    def push_audio_block(self, block: np.ndarray) -> dict[str, Any]:
        """Feed 20-40ms float32 audio block; emits partial/speculative/final events."""
        now = time.monotonic()
        rms = float(np.sqrt(np.mean(np.square(block)) + 1e-12))
        dbfs = 20.0 * np.log10(rms + 1e-9)

        with self._lock:
            is_voice = dbfs > max(-42.0, self._noise_dbfs + 9.0)
            if not is_voice and not self._speaking:
                # Slow EMA noise-floor adaptation during quiet ambient intervals
                self._noise_dbfs = 0.96 * self._noise_dbfs + 0.04 * dbfs
                return {"state": "idle", "dbfs": round(dbfs, 1)}

            if is_voice:
                if not self._speaking:
                    self._chunks.clear()
                    self._spec_text = ""
                    self._spec_epoch += 1
                    self._speaking = True
                self._chunks.append(block.astype(np.float32, copy=False))
                self._last_voice_t = now
                if (now - self._last_spec_t) * 1000.0 >= self.partial_interval_ms:
                    self._last_spec_t = now
                    audio = np.concatenate(self._chunks)
                    ep = self._spec_epoch
                    threading.Thread(
                        target=self._run_speculative, args=(audio, ep), daemon=True
                    ).start()
                return {"state": "listening", "partial": self._spec_text, "dbfs": round(dbfs, 1)}

            # Trailing pause while speaking
            self._chunks.append(block.astype(np.float32, copy=False))
            quiet_ms = (now - self._last_voice_t) * 1000.0
            if quiet_ms >= self.pause_ms:
                audio = np.concatenate(self._chunks)
                self._chunks.clear()
                self._speaking = False
                cached = self._spec_text
                final = self.asr.transcribe(audio, self.sample_rate) or cached
                return {"state": "final", "text": final.strip(), "used_speculative": bool(cached)}

            return {"state": "trailing_pause", "quiet_ms": round(quiet_ms, 0), "partial": self._spec_text}

    def _run_speculative(self, audio: np.ndarray, epoch: int) -> None:
        txt = self.asr.transcribe(audio, self.sample_rate)
        with self._lock:
            if epoch == self._spec_epoch and txt:
                self._spec_text = txt


# ---------------------------------------------------------------------------
# Instant Grammar v2 (Stateful Scroll, BROWSER_ONLY Guard, Smart URL, Region/Record)
# ---------------------------------------------------------------------------


def _screen_record_ffmpeg(seconds: int, out_path: Path) -> tuple[bool, str]:
    """Capture timed desktop video via ffmpeg gdigrab if installed."""
    secs = max(2, min(60, int(seconds)))
    cmd = [
        "ffmpeg",
        "-y",
        "-f",
        "gdigrab",
        "-framerate",
        "15",
        "-t",
        str(secs),
        "-i",
        "desktop",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-pix_fmt",
        "yuv420p",
        str(out_path),
    ]
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if os.name == "nt" else 0
    try:
        res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=secs + 12, creationflags=flags)
        return (res.returncode == 0 and out_path.exists()), str(out_path)
    except Exception as e:
        return False, str(e)


class InstantGrammarV2:
    """Fast offline command matcher before invoking any LLM planner."""

    _REPEAT_WORDS = re.compile(
        r"^(?:more|again|a little more|keep going|another page|scroll more|aur|phir se|और)$", re.I
    )
    _SCROLL_RE = re.compile(
        r"^(?:scroll|go)\s+(down|up)(?:\s+(a\s+little|half|one\s+page|page))?$", re.I
    )
    _TAB_NUM_RE = re.compile(r"^(?:switch\s+to\s+|go\s+to\s+)?tab\s+([1-9])$", re.I)
    _DOMAIN_RE = re.compile(r"^(?:open|go\s+to|visit)\s+([a-z0-9-]+(?:\.[a-z0-9-]+)+(?:/[^\s]*)?)$", re.I)
    _POINT_TO_RE = re.compile(r"^(?:point\s+to|find|highlight|show\s+me)\s+(.+)$", re.I)
    _RECORD_RE = re.compile(r"^record\s+(?:the\s+screen\s+(?:for\s+)?)?(\d+)\s*(?:s|sec|seconds?)?$", re.I)

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._last_cmd: tuple[str, Any, float] | None = None

    def _record_last(self, kind: str, payload: Any) -> None:
        with self._lock:
            self._last_cmd = (kind, payload, time.monotonic())

    def _recent_last(self, ttl_s: float = 15.0) -> tuple[str, Any] | None:
        with self._lock:
            if not self._last_cmd:
                return None
            kind, payload, ts = self._last_cmd
            if (time.monotonic() - ts) <= ttl_s:
                return kind, payload
            return None

    def match(self, raw_text: str) -> dict[str, Any] | None:
        """Execute zero-LLM quick command if confidently matched; otherwise return None."""
        txt = raw_text.strip()
        low = txt.lower()
        _, _, _, proc = Win32WindowInspector.foreground_info()
        in_browser = proc.lower() in _BROWSER_PROCS

        # 1. Stateful 15s repeat ("a little more", "another page", "again")
        if self._REPEAT_WORDS.match(low):
            prev = self._recent_last(15.0)
            if prev and prev[0] == "scroll":
                dy = prev[1] * (0.45 if "little" in low else 1.8 if "page" in low else 1.0)
                send_tagged_mouse(500, 500, "scroll", dy=int(dy), guard=RUNTIME.interrupt)
                return {"handled": True, "action": "scroll_repeat", "dy": int(dy)}

        # 2. Directional scroll
        m_sc = self._SCROLL_RE.match(low)
        if m_sc:
            direction = 1 if m_sc.group(1).lower() == "down" else -1
            mod = (m_sc.group(2) or "").lower()
            mag = 160 if "little" in mod else 720 if "page" in mod else 380
            dy = direction * mag
            send_tagged_mouse(500, 500, "scroll", dy=dy, guard=RUNTIME.interrupt)
            self._record_last("scroll", dy)
            return {"handled": True, "action": "scroll", "dy": dy}

        # 3. Numbered control overlays
        if low in ("show numbers", "number controls", "show badges"):
            frame = RUNTIME.frames.grab_once(force=True)
            controls = RUNTIME.uia.snapshot(hwnd=frame.front_hwnd, fresh=True, limit=48)
            badges = OVERLAY.show_numbers(controls, frame.width, frame.height)
            return {"handled": True, "action": "show_numbers", "count": len(badges)}
        if low in ("hide numbers", "clear numbers", "clear overlay", "clear drawings"):
            OVERLAY.hide_numbers()
            OVERLAY.apply_dsl("clear")
            return {"handled": True, "action": "clear_overlay"}

        # 4. BROWSER_ONLY guarded commands (prevents Ctrl+W/T misfires inside IDE/Terminal!)
        m_tab = self._TAB_NUM_RE.match(low)
        if m_tab:
            if not in_browser:
                return {"handled": True, "blocked": True, "reason": "Tab switching only runs when a browser is focused."}
            send_tagged_combo(f"ctrl+{m_tab.group(1)}")
            return {"handled": True, "action": "switch_tab", "tab": int(m_tab.group(1))}

        if low in ("reopen closed tab", "undo close tab", "reopen tab"):
            if not in_browser:
                return {"handled": True, "blocked": True, "reason": "Reopen tab only applies inside browsers."}
            send_tagged_combo("ctrl+shift+t")
            return {"handled": True, "action": "reopen_closed_tab"}

        if low in ("zoom reset", "reset zoom", "normal zoom"):
            if not in_browser:
                return {"handled": True, "blocked": True, "reason": "Zoom reset applies inside browsers."}
            send_tagged_combo("ctrl+0")
            return {"handled": True, "action": "zoom_reset"}

        # 5. Smart safe URL opening (https only; strips unsafe javascript:/file: schemes)
        m_dom = self._DOMAIN_RE.match(txt)
        if m_dom:
            dom = m_dom.group(1)
            url = f"https://{dom}"
            parsed = urllib.parse.urlparse(url)
            if parsed.scheme in ("http", "https") and parsed.netloc:
                webbrowser.open(url)
                return {"handled": True, "action": "open_url", "url": url}

        # 6. Zero-cloud local OCR pointing ("point to Settings")
        m_pt = self._POINT_TO_RE.match(txt)
        if m_pt:
            query = m_pt.group(1).strip().strip("\"'")
            frame = RUNTIME.frames.grab_once(force=True)
            hit = OCR_POINTER.find_target(frame.to_pil(), query)
            if hit:
                OVERLAY.apply_dsl(
                    f'box {hit["rect"][0]} {hit["rect"][1]} {hit["rect"][2] - hit["rect"][0]} {hit["rect"][3] - hit["rect"][1]} "{query}" color=cyan'
                )
                return {"handled": True, "action": "local_ocr_point", "target": hit}

        # 7. Screen clip to clipboard (copy center region)
        if low in ("copy screen", "screenshot to clipboard", "copy region"):
            frame = RUNTIME.frames.grab_once(force=True)
            snap_file = Path(tempfile.gettempdir()) / "ultron_clip.png"
            frame.to_pil().save(snap_file, format="PNG")
            if os.name == "nt":
                ps = f"Add-Type -AssemblyName System.Windows.Forms; [System.Windows.Forms.Clipboard]::SetImage([System.Drawing.Image]::FromFile('{str(snap_file)}'))"
                subprocess.run(["powershell", "-NoProfile", "-Command", ps], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return {"handled": True, "action": "copy_screen_clipboard"}

        # 8. Timed screen recording ("record 10s")
        m_rec = self._RECORD_RE.match(low)
        if m_rec:
            secs = int(m_rec.group(1))
            out_dir = Path.home() / "Videos"
            out_dir.mkdir(parents=True, exist_ok=True)
            out_mp4 = out_dir / f"Ultron-{int(time.time())}.mp4"
            ok, detail = _screen_record_ffmpeg(secs, out_mp4)
            return {"handled": True, "action": "record_screen", "ok": ok, "path": detail}

        return None


# ---------------------------------------------------------------------------
# Parameterized Local Workflows (OpenSky workflows.js)
# ---------------------------------------------------------------------------


def _substitute_params(template: str, values: dict[str, str]) -> str:
    """Safely substitute {{field}} placeholders literally without eval."""

    def _repl(match: re.Match[str]) -> str:
        key = match.group(1).strip()
        return str(values.get(key, "")).replace("\r", " ")

    return re.sub(r"\{\{\s*([a-zA-Z0-9_\-]+)\s*\}\}", _repl, str(template))


@dataclass
class WorkflowStep:
    action: str  # click | type | press | wait | wait_for | expect | open | draw
    target: str = ""
    text: str = ""
    timeout_s: float = 5.0


class WorkflowManager:
    """Manages and executes deterministic local workflows stored in workflows.json."""

    def __init__(self, path: Path | None = None) -> None:
        self._path = path or (DATA_DIR / "workflows.json")
        self._lock = threading.Lock()

    def _load(self) -> dict[str, Any]:
        if not self._path.exists():
            return {"workflows": {}}
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("workflows"), dict):
                return data
        except Exception:
            pass
        return {"workflows": {}}

    def _save(self, payload: dict[str, Any]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self._path)

    def list_workflows(self) -> list[dict[str, Any]]:
        with self._lock:
            data = self._load()
            return [
                {"name": name, **spec}
                for name, spec in data["workflows"].items()
            ]

    def save_workflow(self, name: str, trigger: str, steps: list[dict[str, Any]], app: str = "") -> dict[str, Any]:
        clean = name.strip()
        if not clean:
            raise ValueError("Workflow name cannot be empty")
        with self._lock:
            data = self._load()
            data["workflows"][clean] = {
                "trigger": trigger.strip(),
                "app": app.strip(),
                "steps": steps,
                "updated_at": int(time.time()),
            }
            self._save(data)
        return {"saved": clean, "steps": len(steps)}

    def run_workflow(self, name: str, params: dict[str, str] | None = None) -> dict[str, Any]:
        params = params or {}
        with self._lock:
            spec = self._load()["workflows"].get(name)
        if not spec:
            return {"ok": False, "error": f"workflow_not_found:{name}"}

        start_hwnd, _, start_title, start_proc = Win32WindowInspector.foreground_info()
        locked_app = (spec.get("app") or "").lower()
        results: list[dict[str, Any]] = []

        for idx, raw_step in enumerate(spec.get("steps", [])):
            cur_hwnd, _, cur_title, cur_proc = Win32WindowInspector.foreground_info()
            act = str(raw_step.get("action", "")).lower()

            # Window-lock guard across steps (OpenSky workflows.js): abort if user switched away
            if idx > 0 and act != "open":
                if locked_app and locked_app not in cur_proc and locked_app not in cur_title.lower():
                    return {
                        "ok": False,
                        "error": "window_lock_changed",
                        "expected_app": locked_app,
                        "actual": f"{cur_proc} ({cur_title})",
                        "completed_steps": idx,
                    }
                if not locked_app and start_hwnd and cur_hwnd != start_hwnd:
                    return {
                        "ok": False,
                        "error": "foreground_window_changed",
                        "completed_steps": idx,
                    }

            target = _substitute_params(raw_step.get("target", ""), params)
            text = _substitute_params(raw_step.get("text", ""), params)
            timeout_s = float(raw_step.get("timeout_s", 5.0))

            if act in ("wait_for", "expect"):
                deadline = time.monotonic() + min(20.0, timeout_s)
                found = False
                while time.monotonic() < deadline:
                    hit = RUNTIME.uia.resolve_ref(target)
                    if hit is not None:
                        found = True
                        break
                    time.sleep(0.2)
                if not found:
                    return {
                        "ok": False,
                        "error": f"assertion_failed:{act}:{target}",
                        "completed_steps": idx,
                    }
                results.append({"step": idx, "action": act, "target": target, "ok": True})
                continue

            if act == "click":
                cmd = ParsedCommand("click", {"ref": target} if not target.replace(" ", "").isdigit() else {}, "")
                if not cmd.args:
                    pts = target.split()
                    cmd = ParsedCommand("click", {"x": float(pts[0]), "y": float(pts[1])}, target)
            elif act == "type":
                cmd = ParsedCommand("type_el" if target else "type", {"ref": target, "text": text} if target else {"text": text}, text)
            elif act == "press":
                cmd = ParsedCommand("press", {"combo": text}, text)
            elif act == "wait":
                cmd = ParsedCommand("wait", {"ms": int(float(text or 400))}, text)
            elif act == "draw":
                cmd = ParsedCommand("draw", {"dsl": text}, text)
            else:
                results.append({"step": idx, "skipped": act})
                continue

            res = RUNTIME.dispatch_command(cmd, turn=1, index=idx)
            results.append({"step": idx, "action": act, **res})
            if not res.get("ok"):
                return {"ok": False, "failed_step": idx, "results": results}

        return {"ok": True, "workflow": name, "results": results}


# ---------------------------------------------------------------------------
# Coordinate-Free Portable Routine Recorder (Freefall tasks/routines.py)
# ---------------------------------------------------------------------------

_SECRET_FIELD_HINTS = re.compile(r"(?:password|passcode|pin|cvv|secret|token|otp)", re.I)


class RoutineRecorder:
    """Stores portable (role, label, word-index) routines without saving coordinates or secrets."""

    def __init__(self, path: Path | None = None) -> None:
        self._path = path or (DATA_DIR / "routines.json")
        self._lock = threading.Lock()

    def _load(self) -> list[dict[str, Any]]:
        if not self._path.exists():
            return []
        try:
            d = json.loads(self._path.read_text(encoding="utf-8"))
            return d if isinstance(d, list) else []
        except Exception:
            return []

    def _save(self, items: list[dict[str, Any]]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(".tmp")
        tmp.write_text(json.dumps(items[-60:], indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self._path)

    def record_task(self, goal: str, app_process: str, events: list[dict[str, Any]]) -> dict[str, Any] | None:
        """Normalize trace events into portable role+label steps (no raw xy, no secrets)."""
        portable: list[dict[str, Any]] = []
        goal_words = goal.split()
        for ev in events:
            verb = str(ev.get("verb", ""))
            role = str(ev.get("role", ""))
            label = str(ev.get("label", ""))
            text = str(ev.get("text", ""))
            if _SECRET_FIELD_HINTS.search(label) or _SECRET_FIELD_HINTS.search(role):
                continue
            step: dict[str, Any] = {"verb": verb}
            if role:
                step["role"] = role
            if label:
                step["label"] = label[:80]
            if text:
                if _SECRET_FIELD_HINTS.search(text):
                    continue
                # Parameterize if typed phrase appears verbatim in the goal
                idx = next((i for i, w in enumerate(goal_words) if w.lower() == text.lower()), None)
                if idx is not None:
                    step["goal_word_index"] = idx
                else:
                    step["text"] = text[:120]
            if len(step) > 1 or verb in ("press", "wait"):
                portable.append(step)

        if not portable:
            return None
        entry = {
            "id": hashlib.sha1(f"{goal}:{time.time()}".encode("utf-8")).hexdigest()[:10],
            "goal": goal[:180],
            "app": app_process.lower(),
            "steps": portable,
            "created_at": int(time.time()),
        }
        with self._lock:
            items = self._load()
            items.append(entry)
            self._save(items)
        return entry

    def find_matching(self, goal: str, app_process: str = "") -> list[dict[str, Any]]:
        tokens = {w.lower() for w in re.findall(r"[a-zA-Z0-9]{3,}", goal)}
        if not tokens:
            return []
        with self._lock:
            items = self._load()
        scored: list[tuple[int, dict[str, Any]]] = []
        for it in items:
            it_tokens = {w.lower() for w in re.findall(r"[a-zA-Z0-9]{3,}", it.get("goal", ""))}
            overlap = len(tokens & it_tokens)
            if app_process and it.get("app") == app_process.lower():
                overlap += 1
            if overlap >= 2:
                scored.append((overlap, it))
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [it for _s, it in scored[:5]]


# ---------------------------------------------------------------------------
# File-Locked Per-App Notes Store (Freefall app_notes.py)
# ---------------------------------------------------------------------------

MAX_APPS_WITH_NOTES = 10
MAX_NOTES_PER_APP = 5


class AppNotesStore:
    """Atomic per-app prompt rules injected ONLY when bound/front app matches."""

    def __init__(self, path: Path | None = None) -> None:
        self._path = path or (DATA_DIR / "app_notes.json")
        self._lock = threading.Lock()

    def _load(self) -> dict[str, list[str]]:
        if not self._path.exists():
            return {}
        try:
            d = json.loads(self._path.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                return {str(k): [str(v) for v in vs] for k, vs in d.items() if isinstance(vs, list)}
        except Exception:
            pass
        return {}

    def _save(self, notes: dict[str, list[str]]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(".tmp")
        tmp.write_text(json.dumps(notes, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self._path)

    def list_all(self) -> dict[str, list[str]]:
        with self._lock:
            return self._load()

    def add_note(self, app_name: str, note: str) -> dict[str, Any]:
        app_key = plain_note(app_name).lower()[:60]
        clean = plain_note(note)
        if not app_key or not clean:
            raise ValueError("App name and sanitized note cannot be empty")
        with self._lock:
            notes = self._load()
            if app_key not in notes and len(notes) >= MAX_APPS_WITH_NOTES:
                raise ValueError(f"App notes cap reached ({MAX_APPS_WITH_NOTES} apps max)")
            cur = notes.setdefault(app_key, [])
            if clean not in cur:
                if len(cur) >= MAX_NOTES_PER_APP:
                    cur.pop(0)
                cur.append(clean)
            self._save(notes)
            return {"app": app_key, "notes": list(cur)}

    def remove_app(self, app_name: str) -> bool:
        app_key = plain_note(app_name).lower()
        with self._lock:
            notes = self._load()
            if app_key in notes:
                notes.pop(app_key)
                self._save(notes)
                return True
        return False

    def prompt_context_for_app(self, proc_or_title: str) -> str:
        """Return safe prompt reminder ONLY if currently scoped app matches."""
        hay = proc_or_title.lower()
        if not hay:
            return ""
        with self._lock:
            notes = self._load()
        matched: list[str] = []
        for app_key, lines in notes.items():
            if app_key in hay:
                for ln in lines[:MAX_NOTES_PER_APP]:
                    matched.append(f"- [{app_key}] {plain_note(ln)}")
        if not matched:
            return ""
        return "App-specific user preferences (for active window only):\n" + "\n".join(matched)


# ---------------------------------------------------------------------------
# Singletons & OpenUltron _modules() Plugin Contract
# ---------------------------------------------------------------------------

ASR_ENGINE = ASREngineV2()
EARLY_STT = EarlySpeculativeSTT(ASR_ENGINE)
INSTANT_V2 = InstantGrammarV2()
WORKFLOWS = WorkflowManager()
ROUTINES = RoutineRecorder()
APP_NOTES = AppNotesStore()

TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "workflow_run_or_manage",
            "description": "List, save, or execute deterministic parameterized local workflows (with wait_for UIA checks and window locks).",
            "parameters": {
                "type": "object",
                "properties": {
                    "op": {"type": "string", "enum": ["list", "save", "run"]},
                    "name": {"type": "string"},
                    "trigger": {"type": "string"},
                    "app": {"type": "string"},
                    "steps": {"type": "array", "items": {"type": "object"}},
                    "params": {"type": "object"},
                },
                "required": ["op"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "app_notes_manage",
            "description": "List or add safe single-line user preferences scoped strictly to one app (e.g., Mail, Outlook, Excel).",
            "parameters": {
                "type": "object",
                "properties": {
                    "op": {"type": "string", "enum": ["list", "add", "remove"]},
                    "app": {"type": "string"},
                    "note": {"type": "string"},
                },
                "required": ["op"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "routine_recall",
            "description": "Find coordinate-free saved UI routines matching a user task goal.",
            "parameters": {
                "type": "object",
                "properties": {"goal": {"type": "string"}, "app": {"type": "string"}},
                "required": ["goal"],
            },
        },
    },
]

NAMES: set[str] = {t["function"]["name"] for t in TOOLS}


def run(name: str, args: dict[str, Any], said: str = "") -> str | dict[str, Any]:
    if name == "workflow_run_or_manage":
        op = args["op"]
        if op == "list":
            return json.dumps({"workflows": WORKFLOWS.list_workflows()}, ensure_ascii=False)
        if op == "save":
            res = WORKFLOWS.save_workflow(
                args["name"], args.get("trigger", ""), args.get("steps", []), args.get("app", "")
            )
            return json.dumps(res, ensure_ascii=False)
        if op == "run":
            res = WORKFLOWS.run_workflow(args["name"], args.get("params"))
            return json.dumps(res, ensure_ascii=False)
    if name == "app_notes_manage":
        op = args["op"]
        if op == "list":
            return json.dumps(APP_NOTES.list_all(), ensure_ascii=False)
        if op == "add":
            return json.dumps(APP_NOTES.add_note(args["app"], args["note"]), ensure_ascii=False)
        if op == "remove":
            return json.dumps({"removed": APP_NOTES.remove_app(args["app"])}, ensure_ascii=False)
    if name == "routine_recall":
        matches = ROUTINES.find_matching(args["goal"], args.get("app", ""))
        return json.dumps({"matches": matches}, ensure_ascii=False)
    return json.dumps({"error": f"unknown tool {name}"})


def execute(action: str, args: dict[str, Any]) -> str:
    return run(action, args)
