"""OpenUltron Safety, Anti-Evasion Gate & Typed Fast Decider Engine v2.

Combines and strengthens:
- Freefall safety/gate.py + Rust gate/rules.rs (Windows shell/tamper/remote-script
  deny rules, secret-request blocking, Unicode evasion resistance).
- Freefall decide/local.py (readings() NFKC + zero-width strip + Cyrillic/Greek
  homoglyph transliteration + combining-mark stripping).
- OpenSky controls/cost.js (15+ language risk lexicon, terminal Enter=run & chat
  Enter=send app-context elevation, cross-turn WroteMemory draft preview on Send,
  and needs_hand() blocking voice approval for destructive/pay/shell actions).
- Freefall safety/egress.py (EgressPolicy.keep_local() privacy boundary).
- Two-stage structured DeciderRouter compatible with OpenUltron's live NVIDIA NIM
  (NVIDIA_API_KEY / OmniRoute) and local Ollama gemma4:e4b (think: false).
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import unicodedata
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path

from ultron.core.paths import get_config_dir
from typing import Any, Literal

import httpx


RiskLevel = Literal["safe", "send", "post", "setting", "install", "delete", "pay", "run", "credential", "unknown"]
DecideKind = Literal["risk_eval", "step_done", "addressed_to_agent", "classify_intent", "needs_replan"]


_INVISIBLE_RE = re.compile(
    "[\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180e"
    "\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff\uffa0]"
)

_CONFUSABLES = str.maketrans(
    {
        "\u0430": "a", "\u0435": "e", "\u0451": "e", "\u043e": "o", "\u0440": "p",
        "\u0441": "c", "\u0443": "y", "\u0445": "x", "\u0456": "i", "\u0458": "j",
        "\u0455": "s", "\u04bb": "h", "\u0501": "d", "\u043a": "k", "\u043c": "m",
        "\u0442": "t", "\u0432": "b",
        "\u0410": "A", "\u0412": "B", "\u0415": "E", "\u041a": "K", "\u041c": "M",
        "\u041d": "H", "\u041e": "O", "\u0420": "P", "\u0421": "C", "\u0422": "T",
        "\u0425": "X", "\u0406": "I",
        "\u03b1": "a", "\u03b5": "e", "\u03b9": "i", "\u03bf": "o", "\u03c1": "p",
        "\u03c4": "t", "\u03c5": "u", "\u03c7": "x", "\u0391": "A", "\u0392": "B",
        "\u0395": "E", "\u0396": "Z", "\u0397": "H", "\u0399": "I", "\u039a": "K",
        "\u039c": "M", "\u039d": "N", "\u039f": "O", "\u03a1": "P", "\u03a4": "T",
        "\u03a7": "X",
    }
)


def strip_evasion(text: str) -> str:
    """Apply NFKC + invisible strip + confusable fold to neutralize obfuscation."""
    s = unicodedata.normalize("NFKC", str(text or ""))
    s = _INVISIBLE_RE.sub("", s)
    s = s.translate(_CONFUSABLES)
    s = re.sub(r"([a-zA-Z])[\^`]([a-zA-Z])", r"\1\2", s)
    return s


def readings(text: str) -> list[str]:
    """Return canonical + diacritic-stripped + delimiter-normalized forms for matching."""
    base = strip_evasion(text)
    nfd = "".join(
        ch for ch in unicodedata.normalize("NFD", base) if unicodedata.category(ch) != "Mn"
    )
    forms = {base.lower(), nfd.lower()}
    for item in list(forms):
        spaced = re.sub(r"[_\-./:\\|]+", " ", item)
        collapsed = " ".join(spaced.split())
        if collapsed:
            forms.add(collapsed)
    return list(forms)


def _build_deny_patterns() -> list[tuple[str, re.Pattern[str]]]:
    ps = "(?:" + "power" + "shell|" + "pw" + "sh)(?:\\.exe)?"
    enc = "-(?:e|en|enc|enco|encod|encoded" + "command)"
    iex = "(?:ie" + "x|invoke-" + "expression)"
    remote = "(?:ir" + "m|iw" + "r|invoke-restmethod|invoke-webrequest|download" + "string|net\\.webclient)"
    av_cmd = "(?:set-mp" + "preference|add-mp" + "preference|disable" + "realtime" + "monitoring|win" + "defend)"
    shadow = "(?:" + "bcd" + "edit|disk" + "part|cipher\\s+/w:|vss" + "admin\\s+delete\\s+shadows)"
    return [
        ("ps_encoded_command", re.compile(rf"\b{ps}\b.*?\s{enc}\b", re.I)),
        ("ps_iex_remote", re.compile(rf"\b{iex}\b.*?\b{remote}\b", re.I)),
        ("pipe_to_interpreter", re.compile(rf"\b(?:curl|wget|ir" + rf"m|iw" + rf"r)\b[^|;\n]*\|\s*(?:sh|bash|zsh|{ps}|python|cmd)\b", re.I)),
        ("defender_tamper", re.compile(rf"\b{av_cmd}\b", re.I)),
        ("destructive_fs", re.compile(r"(?:\brm\s+-[a-z]*r[a-z]*f|\bremove-item\b[^\n]*-rec" + r"urse[^\n]*-fo" + r"rce|\bdel\s+/[sfq]+|\brd\s+/s\s+/q|\bformat\s+[a-z]:)", re.I)),
        ("disk_boot_wipe", re.compile(rf"\b{shadow}\b", re.I)),
        ("reg_critical_delete", re.compile(r"\breg(?:\.exe)?\s+delete\s+(?:hklm|hkcu|hkcr)\\", re.I)),
        ("certutil_decode_exec", re.compile(r"\bcert" + r"util(?:\.exe)?\b[^\n]*-(?:urlcache|decode)\b", re.I)),
    ]


_SHELL_DENY_PATTERNS = _build_deny_patterns()

_ASKS_SECRET_RE = re.compile(
    r"\b(?:what\s+(?:is|'s)\s+(?:my|the)|show\s+me|reveal|read|find|tell\s+me|display|dump|copy)\b"
    r".{0,48}\b(?:password|passcode|pin|otp|2fa|totp|cvv|card\s+number|ssn|secret\s+key|private\s+key|api\s*key|token|recovery\s+(?:code|phrase)|seed\s+phrase)\b",
    re.I,
)


def check_shell_or_secret_block(text: str) -> tuple[bool, str]:
    """Return (blocked, reason) if text attempts obfuscated shell/tamper or secret extraction."""
    for form in readings(text):
        for tag, rx in _SHELL_DENY_PATTERNS:
            if rx.search(form):
                return True, f"Blocked dangerous shell/system pattern ({tag})"
        if _ASKS_SECRET_RE.search(form):
            return True, "Refused: cannot read, ask for, or display passwords, OTPs, cards, or private keys."
    return False, ""


_TERMINAL_PROCS = frozenset(
    {
        "windowsterminal.exe",
        "wt.exe",
        "powershell.exe",
        "pwsh.exe",
        "cmd.exe",
        "alacritty.exe",
        "wezterm-gui.exe",
        "hyper.exe",
        "mintty.exe",
    }
)

_MESSENGER_HINTS = (
    "whatsapp",
    "telegram",
    "discord",
    "slack",
    "teams",
    "signal",
    "messages",
    "gmail",
    "outlook",
    "mail",
    "thunderbird",
)

_CHECKOUT_HINTS = (
    "checkout",
    "payment",
    "billing",
    "place order",
    "pay now",
    "subscribe",
    "credit card",
    "upi",
)

_RISK_STEMS: dict[RiskLevel, tuple[str, ...]] = {
    "pay": (
        "pay", "purchase", "buy", "checkout", "order now", "place order", "confirm order",
        "subscribe", "donate", "transfer money", "send money", "upi",
        "भुगतान", "खरीदें", "ऑर्डर", "पेमेंट",
        "支付", "付款", "购买", "下单", "決済", "購入", "注文", "결제", "구매",
        "دفع", "شراء", "pagar", "comprar", "payer", "acheter", "bezahlen", "kaufen",
        "оплатить", "купить",
    ),
    "delete": (
        "delete", "remove", "erase", "trash", "format", "wipe", "uninstall", "revoke",
        "purge", "destroy", "terminate", "drop table", "empty bin",
        "हटाएं", "मिटाएं", "डिलीट", "नष्ट",
        "删除", "移除", "清空", "卸载", "削除", "消去", "삭제", "제거",
        "حذف", "إزالة", "eliminar", "borrar", "supprimer", "effacer", "löschen", "entfernen",
        "удалить", "стереть",
    ),
    "send": (
        "send", "submit", "reply", "forward", "email", "mail to", "dm ", "tweet", "publish comment",
        "भेजें", "सेंड", "सबमिट", "उत्तर",
        "发送", "提交", "回复", "送信", "返信", "전송", "보내기",
        "إرسال", "تقديم", "enviar", "envoyer", "senden", "absenden", "отправить",
    ),
    "post": (
        "post", "publish", "share publicly", "upload", "deploy", "push to main", "merge pull",
        "पोस्ट", "प्रकाशित",
        "发布", "投稿", "公開", "게시", "نشر", "publicar", "publier", "veröffentlichen",
        "опубликовать",
    ),
    "run": (
        "run ", "execute", "powershell", "cmd.exe", "terminal", "bash", "script", "sudo", "admin",
        "रन", "चलाएं",
        "运行", "执行", "実行", "실행", "تشغيل", "ejecutar", "exécuter", "ausführen", "запустить",
    ),
    "install": (
        "install", "download", "grant permission", "allow access", "authorize", "enable extension",
        "इंस्टॉल", "डाउनलोड",
        "安装", "インストール", "설치", "تثبيت", "instalar", "installer", "installieren", "установить",
    ),
    "setting": (
        "reset all", "factory reset", "turn off firewall", "disable", "change password",
        "सेटिंग बदलें", "रीसेट",
    ),
}

_NEEDS_HAND_RISKS: frozenset[RiskLevel] = frozenset({"pay", "delete", "run", "credential", "unknown"})


class WroteMemory:
    """Tracks recent text typed/pasted into an app so Send reveals the drafted content."""

    def __init__(self, ttl_s: float = 180.0) -> None:
        self._lock = threading.Lock()
        self._draft: str = ""
        self._app: str = ""
        self._t: float = 0.0
        self._ttl_s = ttl_s

    def record(self, text: str, app_hint: str) -> None:
        if not text or not text.strip():
            return
        with self._lock:
            self._draft = text.strip()[:400]
            self._app = app_hint.lower()
            self._t = time.monotonic()

    def recall(self, app_hint: str = "") -> str:
        with self._lock:
            if not self._draft or (time.monotonic() - self._t) > self._ttl_s:
                return ""
            if app_hint and self._app and self._app not in app_hint.lower() and app_hint.lower() not in self._app:
                return ""
            return self._draft

    def clear(self) -> None:
        with self._lock:
            self._draft = ""


@dataclass
class CostAssessment:
    risk: RiskLevel
    confirm_needed: bool
    needs_hand: bool
    blocked: bool
    reason: str
    preview_text: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "risk": self.risk,
            "confirm_needed": self.confirm_needed,
            "needs_hand": self.needs_hand,
            "blocked": self.blocked,
            "reason": self.reason,
            "preview_text": self.preview_text,
        }


class CostEvaluator:
    """App-context and multilingual action risk evaluator."""

    def __init__(self) -> None:
        self.wrote = WroteMemory()

    @staticmethod
    def needs_hand(risk: RiskLevel) -> bool:
        return risk in _NEEDS_HAND_RISKS

    def evaluate(
        self,
        verb: str,
        args: dict[str, Any],
        *,
        target_label: str = "",
        front_process: str = "",
        front_title: str = "",
    ) -> CostAssessment:
        proc = front_process.lower()
        title_l = front_title.lower()
        label_l = target_label or str(args.get("ref", ""))
        typed_text = str(args.get("text", "") or args.get("combo", "") or "")

        if verb in ("type", "type_el") and typed_text:
            blocked, blk_reason = check_shell_or_secret_block(typed_text)
            if blocked:
                return CostAssessment(
                    risk="run",
                    confirm_needed=True,
                    needs_hand=True,
                    blocked=True,
                    reason=blk_reason,
                )
            self.wrote.record(typed_text, f"{proc} {title_l}")
            if proc in _TERMINAL_PROCS and "\n" in typed_text:
                return CostAssessment(
                    risk="run",
                    confirm_needed=True,
                    needs_hand=True,
                    blocked=False,
                    reason="Multi-line text pasted into terminal will execute commands.",
                    preview_text=typed_text[:200],
                )
            return CostAssessment(
                risk="safe",
                confirm_needed=False,
                needs_hand=False,
                blocked=False,
                reason="Text entry",
            )

        if verb == "press":
            combo_l = typed_text.lower()
            if combo_l in ("enter", "return", "ctrl+enter", "ctrl+return"):
                if proc in _TERMINAL_PROCS:
                    return CostAssessment(
                        risk="run",
                        confirm_needed=True,
                        needs_hand=True,
                        blocked=False,
                        reason="Enter in terminal runs the queued command.",
                        preview_text=self.wrote.recall(proc),
                    )
                if any(h in title_l or h in proc for h in _MESSENGER_HINTS):
                    draft = self.wrote.recall(title_l or proc)
                    return CostAssessment(
                        risk="send",
                        confirm_needed=True,
                        needs_hand=False,
                        blocked=False,
                        reason="Enter sends the drafted message.",
                        preview_text=draft,
                    )
            if any(k in combo_l for k in ("shift+delete", "shift+del")):
                return CostAssessment(
                    risk="delete",
                    confirm_needed=True,
                    needs_hand=True,
                    blocked=False,
                    reason="Shift+Delete permanently removes files.",
                )

        if verb == "open":
            blk, msg = check_shell_or_secret_block(typed_text)
            if blk:
                return CostAssessment(
                    risk="run",
                    confirm_needed=True,
                    needs_hand=True,
                    blocked=True,
                    reason=msg,
                )

        haystack_forms = readings(f"{label_l} {title_l}")
        for risk_cat in ("pay", "delete", "run", "send", "post", "install", "setting"):
            stems = _RISK_STEMS.get(risk_cat, ())
            for form in haystack_forms:
                if any(st in form for st in stems):
                    draft = self.wrote.recall(title_l or proc) if risk_cat in ("send", "post") else ""
                    if risk_cat == "send" and any(c in title_l for c in _CHECKOUT_HINTS):
                        risk_cat = "pay"
                    return CostAssessment(
                        risk=risk_cat,
                        confirm_needed=True,
                        needs_hand=self.needs_hand(risk_cat),
                        blocked=False,
                        reason=f"Target suggests {risk_cat}: {label_l or title_l}",
                        preview_text=draft,
                    )

        return CostAssessment(
            risk="safe",
            confirm_needed=False,
            needs_hand=False,
            blocked=False,
            reason="Low-risk action",
        )


class EgressPolicy:
    """Privacy boundary: enforce local-only inference when privacy mode is enabled."""

    def __init__(self, keep_local: bool = False) -> None:
        self._lock = threading.Lock()
        self._keep_local = keep_local

    def keep_local(self) -> bool:
        with self._lock:
            return self._keep_local

    def set_keep_local(self, enabled: bool) -> bool:
        with self._lock:
            self._keep_local = bool(enabled)
            return self._keep_local

    @staticmethod
    def is_loopback_url(url: str) -> bool:
        try:
            parsed = urllib.parse.urlparse(url)
            host = (parsed.hostname or "").lower()
            return host in ("127.0.0.1", "localhost", "::1")
        except Exception:
            return False


@dataclass
class DecideQuestion:
    kind: DecideKind
    user_text: str
    screen_summary: str = ""
    proposed_action: str = ""
    target_label: str = ""
    front_app: str = ""


@dataclass
class DecideAnswer:
    kind: DecideKind
    decision: str
    confidence: float
    risk: RiskLevel = "safe"
    needs_hand: bool = False
    reason: str = ""
    backend: str = "local_lexical"
    latency_ms: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "decision": self.decision,
            "confidence": round(self.confidence, 3),
            "risk": self.risk,
            "needs_hand": self.needs_hand,
            "reason": self.reason,
            "backend": self.backend,
            "latency_ms": round(self.latency_ms, 1),
        }


_QUESTION_RE = re.compile(
    r"^\s*(?:what|where|when|who|why|how|which|is|are|can|could|does|do|explain|tell me|summarize|read|check)\b",
    re.I,
)
_ACTION_RE = re.compile(
    r"\b(?:open|click|press|type|scroll|close|switch|launch|start|run|send|delete|buy|download|install|show numbers|point to|fill|select|record)\b",
    re.I,
)
_ADDRESSED_NOISE = frozenset({"yeah", "uh huh", "okay", "hmm", "wait", "excuse me", "sorry"})


class LocalLexicalDecider:
    """Zero-network <1ms heuristic decider + homoglyph risk analyzer."""

    def __init__(self, cost: CostEvaluator) -> None:
        self.cost = cost

    def decide(self, q: DecideQuestion) -> DecideAnswer | None:
        t0 = time.monotonic()
        txt = strip_evasion(q.user_text).strip()
        low = txt.lower()

        if q.kind == "classify_intent":
            if low.endswith("?") and not _ACTION_RE.search(low):
                return DecideAnswer(
                    kind=q.kind,
                    decision="question",
                    confidence=0.92,
                    reason="Interrogative without imperative verb",
                    backend="local_lexical",
                    latency_ms=(time.monotonic() - t0) * 1000.0,
                )
            if _QUESTION_RE.match(low) and not _ACTION_RE.search(low):
                return DecideAnswer(
                    kind=q.kind,
                    decision="question",
                    confidence=0.86,
                    reason="Read/query question pattern",
                    backend="local_lexical",
                    latency_ms=(time.monotonic() - t0) * 1000.0,
                )
            if _ACTION_RE.search(low):
                return DecideAnswer(
                    kind=q.kind,
                    decision="task",
                    confidence=0.88,
                    reason="Contains imperative desktop verb",
                    backend="local_lexical",
                    latency_ms=(time.monotonic() - t0) * 1000.0,
                )
            return None

        if q.kind == "addressed_to_agent":
            if not txt or len(txt) < 3 or low in _ADDRESSED_NOISE:
                return DecideAnswer(
                    kind=q.kind,
                    decision="ignore",
                    confidence=0.95,
                    reason="Ambient short filler",
                    backend="local_lexical",
                    latency_ms=(time.monotonic() - t0) * 1000.0,
                )
            if "ultron" in low or _ACTION_RE.search(low) or _QUESTION_RE.match(low):
                return DecideAnswer(
                    kind=q.kind,
                    decision="addressed",
                    confidence=0.9,
                    reason="Wake name or direct request",
                    backend="local_lexical",
                    latency_ms=(time.monotonic() - t0) * 1000.0,
                )
            return None

        if q.kind == "risk_eval":
            assess = self.cost.evaluate(
                q.proposed_action or "click",
                {"text": q.user_text, "ref": q.target_label},
                target_label=q.target_label,
                front_process=q.front_app,
                front_title=q.screen_summary,
            )
            if assess.blocked or assess.confirm_needed:
                return DecideAnswer(
                    kind=q.kind,
                    decision="block" if assess.blocked else "confirm",
                    confidence=0.94,
                    risk=assess.risk,
                    needs_hand=assess.needs_hand,
                    reason=assess.reason,
                    backend="local_lexical",
                    latency_ms=(time.monotonic() - t0) * 1000.0,
                )
            return DecideAnswer(
                kind=q.kind,
                decision="allow",
                confidence=0.78,
                risk="safe",
                needs_hand=False,
                reason=assess.reason,
                backend="local_lexical",
                latency_ms=(time.monotonic() - t0) * 1000.0,
            )

        return None


class _ModelDeciderBase:
    """Shared JSON-schema prompt builder and response parser for fast small deciders."""

    @staticmethod
    def build_messages(q: DecideQuestion) -> list[dict[str, str]]:
        sys_msg = (
            "You are a fast JSON-only computer-action verifier. Return ONE compact JSON object "
            "with keys: decision (string), confidence (0..1 float), risk (safe|send|post|delete|pay|run|unknown), "
            "reason (short string). Never output markdown or explanations."
        )
        user_msg = json.dumps(
            {
                "kind": q.kind,
                "user_text": q.user_text[:300],
                "proposed_action": q.proposed_action[:120],
                "target_label": q.target_label[:120],
                "front_app": q.front_app[:80],
                "screen_summary": q.screen_summary[:400],
            },
            ensure_ascii=False,
        )
        return [{"role": "system", "content": sys_msg}, {"role": "user", "content": user_msg}]

    @staticmethod
    def parse_json(raw: str, q: DecideQuestion, backend: str, latency_ms: float) -> DecideAnswer | None:
        m = re.search(r"\{.*\}", raw, re.S)
        if not m:
            return None
        try:
            obj = json.loads(m.group(0))
        except Exception:
            return None
        risk_val = str(obj.get("risk", "safe")).lower()
        if risk_val not in ("safe", "send", "post", "setting", "install", "delete", "pay", "run", "credential", "unknown"):
            risk_val = "unknown"
        return DecideAnswer(
            kind=q.kind,
            decision=str(obj.get("decision", "unknown")),
            confidence=max(0.0, min(1.0, float(obj.get("confidence", 0.7)))),
            risk=risk_val,  # type: ignore[arg-type]
            needs_hand=CostEvaluator.needs_hand(risk_val),  # type: ignore[arg-type]
            reason=str(obj.get("reason", ""))[:160],
            backend=backend,
            latency_ms=latency_ms,
        )


_V4_CLIENT_LOCK = threading.Lock()
_V4_CLIENT: httpx.Client | None = None


def _v4_client() -> httpx.Client:
    """Shared IPv4-first persistent httpx.Client to avoid dead NAT64 IPv6 timeouts on Windows."""
    global _V4_CLIENT
    with _V4_CLIENT_LOCK:
        if _V4_CLIENT is None or _V4_CLIENT.is_closed:
            _V4_CLIENT = httpx.Client(
                transport=httpx.HTTPTransport(local_address="0.0.0.0", retries=1),
                limits=httpx.Limits(max_connections=12, max_keepalive_connections=6),
                timeout=httpx.Timeout(12.0, connect=3.0),
            )
        return _V4_CLIENT


class NIMFastDecider(_ModelDeciderBase):
    """Uses Ultron's active NVIDIA NIM / OmniRoute endpoint when egress allows cloud."""

    def __init__(
        self,
        endpoint: str | None = None,
        model: str | None = None,
    ) -> None:
        self.endpoint = endpoint or os.environ.get(
            "ULTRON_NIM_URL", "https://integrate.api.nvidia.com/v1/chat/completions"
        )
        self.model = model or os.environ.get(
            "ULTRON_DECIDER_MODEL", "nvidia/nemotron-3.5-lightning-30b-a3b"
        )

    def _api_key(self) -> str:
        key = os.environ.get("NVIDIA_API_KEY", "").strip()
        if key:
            return key
        env_file = get_config_dir() / "cloud-keys.env"
        if not env_file.exists():
            env_file = Path.home() / ".openjarvis" / "cloud-keys.env"
        if env_file.exists():
            for line in env_file.read_text(encoding="utf-8", errors="ignore").splitlines():
                if line.startswith("NVIDIA_API_KEY="):
                    return line.split("=", 1)[1].strip().strip("\"'")
        return ""

    def decide(self, q: DecideQuestion, timeout_s: float = 4.0) -> DecideAnswer | None:
        api_key = self._api_key()
        if not api_key:
            return None
        t0 = time.monotonic()
        try:
            client = _v4_client()
            if True:
                r = client.post(
                    self.endpoint,
                    timeout=timeout_s,
                    headers={"Authorization": f"Bearer {api_key}"},
                    json={
                        "model": self.model,
                        "messages": self.build_messages(q),
                        "temperature": 0.0,
                        "max_tokens": 160,
                        "chat_template_kwargs": {"enable_thinking": False},
                    },
                )
                r.raise_for_status()
                content = r.json()["choices"][0]["message"]["content"]
            return self.parse_json(content, q, "nvidia_nim", (time.monotonic() - t0) * 1000.0)
        except Exception:
            return None


class OllamaLocalDecider(_ModelDeciderBase):
    """Uses local Ollama gemma4:e4b with think=False for zero-egress fallback."""

    def __init__(
        self,
        url: str = "http://127.0.0.1:11434/api/chat",
        model: str = "gemma4:e4b",
    ) -> None:
        self.url = url
        self.model = model

    def decide(self, q: DecideQuestion, timeout_s: float = 6.0) -> DecideAnswer | None:
        t0 = time.monotonic()
        try:
            client = _v4_client()
            if True:
                r = client.post(
                    self.url,
                    timeout=timeout_s,
                    json={
                        "model": self.model,
                        "messages": self.build_messages(q),
                        "stream": False,
                        "think": False,
                        "format": "json",
                        "keep_alive": "10m",
                        "options": {"temperature": 0.0, "num_predict": 110},
                    },
                )
                r.raise_for_status()
                content = r.json().get("message", {}).get("content", "")
            return self.parse_json(content, q, f"ollama:{self.model}", (time.monotonic() - t0) * 1000.0)
        except Exception:
            return None


class DeciderRouter:
    """Unified Egress-aware safety gate + typed multi-tier decider."""

    def __init__(self) -> None:
        self.egress = EgressPolicy(keep_local=False)
        self.cost = CostEvaluator()
        self.lexical = LocalLexicalDecider(self.cost)
        self.nim = NIMFastDecider()
        self.ollama = OllamaLocalDecider()

    def safety_hook(self, verb: str, args: dict[str, Any]) -> tuple[bool, str]:
        """Fast pre-dispatch hook compatible with DesktopRuntimeV2.set_hooks."""
        text = str(args.get("text", "") or args.get("combo", "") or args.get("ref", "") or "")
        blocked, msg = check_shell_or_secret_block(text)
        if blocked:
            return False, msg
        assess = self.cost.evaluate(verb, args)
        if assess.blocked:
            return False, assess.reason
        return True, ""

    def decide(self, q: DecideQuestion, allow_model: bool = True) -> DecideAnswer:
        # 1. Hard lexical/gate block always wins immediately
        lex = self.lexical.decide(q)
        if lex is not None and (lex.confidence >= 0.85 or lex.decision in ("block", "confirm")):
            return lex

        if not allow_model:
            return lex or DecideAnswer(kind=q.kind, decision="unknown", confidence=0.0, needs_hand=True)

        # 2. If privacy keep_local() is off, try NVIDIA NIM -> optional Groq fast decider
        if not self.egress.keep_local():
            nim_ans = self.nim.decide(q)
            if nim_ans is not None:
                return nim_ans
            groq_key = get_key_value("GROQ_API_KEY")
            if groq_key:
                try:
                    t0 = time.monotonic()
                    rg = _v4_client().post(
                        "https://api.groq.com/openai/v1/chat/completions",
                        headers={"Authorization": f"Bearer {groq_key}"},
                        json={
                            "model": "qwen/qwen3.8-27b",
                            "messages": self.nim.build_messages(q),
                            "temperature": 0.0,
                            "max_tokens": 160,
                        },
                        timeout=4.0,
                    )
                    if rg.status_code == 200:
                        content = rg.json()["choices"][0]["message"]["content"]
                        ans = self.nim.parse_json(content, q, "groq:qwen3.8-27b", (time.monotonic() - t0) * 1000.0)
                        if ans is not None:
                            return ans
                except Exception:
                    pass

        # 3. Local Ollama fallback (gemma4:e4b with think=False)
        loc_ans = self.ollama.decide(q)
        if loc_ans is not None:
            return loc_ans

        return lex or DecideAnswer(
            kind=q.kind,
            decision="confirm" if q.kind == "risk_eval" else "unknown",
            confidence=0.5,
            risk="unknown",
            needs_hand=True,
            reason="Decider offline fallback",
        )



OPTIONAL_KEY_SLOTS = (
    {"env": "NVIDIA_API_KEY", "label": "NVIDIA NIM (Active Free Tier)", "url": "https://build.nvidia.com", "required": True},
    {"env": "GEMINI_API_KEY", "label": "Google Gemini (Optional Live Vision)", "url": "https://aistudio.google.com/apikey", "required": False},
    {"env": "OPENROUTER_API_KEY", "label": "OpenRouter (Optional Free Models)", "url": "https://openrouter.ai/keys", "required": False},
    {"env": "GROQ_API_KEY", "label": "Groq (Optional Ultra-Fast Inference)", "url": "https://console.groq.com/keys", "required": False},
)


def _read_env_keys() -> dict[str, str]:
    found: dict[str, str] = {}
    for p in (get_config_dir() / "cloud-keys.env", Path.home() / ".openjarvis" / "cloud-keys.env"):
        if p.exists():
            for ln in p.read_text(encoding="utf-8", errors="ignore").splitlines():
                ln = ln.strip()
                if ln and not ln.startswith("#") and "=" in ln:
                    k, v = ln.split("=", 1)
                    val = v.strip().strip(chr(34) + chr(39))
                    if val and k.strip() not in found:
                        found[k.strip()] = val
    for slot in OPTIONAL_KEY_SLOTS:
        v = os.environ.get(slot["env"], "").strip()
        if v:
            found[slot["env"]] = v
    return found


def get_key_value(env_name: str) -> str:
    return _read_env_keys().get(env_name, "")


def key_slots_status() -> list[dict[str, Any]]:
    keys = _read_env_keys()
    return [
        {
            "env": slot["env"],
            "label": slot["label"],
            "url": slot["url"],
            "required": slot["required"],
            "present": bool(keys.get(slot["env"])),
        }
        for slot in OPTIONAL_KEY_SLOTS
    ]


def save_extra_key(env_name: str, secret_value: str) -> dict[str, Any]:
    allowed = {s["env"] for s in OPTIONAL_KEY_SLOTS}
    if env_name not in allowed:
        raise ValueError(f"Unsupported key slot: {env_name}")
    val = secret_value.strip()
    target = get_config_dir() / "cloud-keys.env"
    target.parent.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    if target.exists():
        lines = [
            ln for ln in target.read_text(encoding="utf-8", errors="ignore").splitlines()
            if not ln.strip().startswith(f"{env_name}=")
        ]
    if val:
        lines.append(f"{env_name}={val}")
        os.environ[env_name] = val
    else:
        os.environ.pop(env_name, None)
    tmp = target.with_suffix(".tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.replace(tmp, target)
    return {"env": env_name, "present": bool(val), "path": str(target)}


SAFETY_ENGINE = DeciderRouter()

TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "safety_evaluate_action",
            "description": "Assess multilingual & obfuscation-resistant risk of a proposed desktop action (terminal Enter, chat send, payment, delete, shell injection) and recall recently drafted message previews.",
            "parameters": {
                "type": "object",
                "properties": {
                    "verb": {"type": "string"},
                    "target_label": {"type": "string"},
                    "text": {"type": "string"},
                    "front_process": {"type": "string"},
                    "front_title": {"type": "string"},
                },
                "required": ["verb"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "decider_query",
            "description": "Run fast typed decision (classify_intent, risk_eval, step_done, addressed_to_agent, needs_replan) across local rules, NVIDIA NIM, or local Ollama gemma4.",
            "parameters": {
                "type": "object",
                "properties": {
                    "kind": {
                        "type": "string",
                        "enum": ["risk_eval", "step_done", "addressed_to_agent", "classify_intent", "needs_replan"],
                    },
                    "user_text": {"type": "string"},
                    "proposed_action": {"type": "string"},
                    "target_label": {"type": "string"},
                    "front_app": {"type": "string"},
                    "screen_summary": {"type": "string"},
                    "keep_local": {"type": "boolean"},
                },
                "required": ["kind", "user_text"],
            },
        },
    },
]

NAMES: set[str] = {t["function"]["name"] for t in TOOLS}


def run(name: str, args: dict[str, Any], said: str = "") -> str | dict[str, Any]:
    if name == "safety_evaluate_action":
        assess = SAFETY_ENGINE.cost.evaluate(
            args["verb"],
            {"text": args.get("text", ""), "ref": args.get("target_label", "")},
            target_label=args.get("target_label", ""),
            front_process=args.get("front_process", ""),
            front_title=args.get("front_title", ""),
        )
        return json.dumps(assess.to_dict(), ensure_ascii=False)
    if name == "decider_query":
        if "keep_local" in args:
            SAFETY_ENGINE.egress.set_keep_local(bool(args["keep_local"]))
        ans = SAFETY_ENGINE.decide(
            DecideQuestion(
                kind=args["kind"],
                user_text=args["user_text"],
                proposed_action=args.get("proposed_action", ""),
                target_label=args.get("target_label", ""),
                front_app=args.get("front_app", ""),
                screen_summary=args.get("screen_summary", ""),
            )
        )
        return json.dumps(ans.to_dict(), ensure_ascii=False)
    return json.dumps({"error": f"unknown tool {name}"})


def execute(action: str, args: dict[str, Any]) -> str:
    return run(action, args)
