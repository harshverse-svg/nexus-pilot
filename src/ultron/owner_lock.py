"""Owner lock: a local secret that marks this Ultron as its owner's.

Open Ultron is open source, so anyone can fork the code. The lock is a random
key kept in ~/.openjarvis/owner.key, never in the repo. When the lock is on,
the owner-only actions (changing Ultron, restarting it) need a request that
carries this key, so a fork -- which has the code but not the key -- cannot act
as the owner or pass itself off as this instance. The owner turns it on or off
from Settings; off, Ultron runs open for anyone, like plain open source.
"""

from __future__ import annotations

import secrets
from contextvars import ContextVar

from ultron.core.paths import get_config_dir

KEY = get_config_dir() / "owner.key"
# Tools/actions gated when the lock is on. Keep this list tight: only the ones
# that change or control Ultron itself, never everyday answers.
OWNER_ONLY = {"self_dev", "restart"}
# Set per request from the X-Ultron-Owner header (see _check); read by allowed().
owner_ok: ContextVar[bool] = ContextVar("owner_ok", default=False)


def locked() -> bool:
    return KEY.exists()


def enable() -> str:
    """Turn the lock on (idempotent); return the key for this window to keep."""
    if not KEY.exists():
        KEY.parent.mkdir(parents=True, exist_ok=True)
        KEY.write_text(secrets.token_hex(32), encoding="utf-8")
    return KEY.read_text(encoding="utf-8").strip()


def disable() -> None:
    KEY.unlink(missing_ok=True)


def verify(token: str | None) -> bool:
    if not token or not KEY.exists():
        return False
    return secrets.compare_digest(
        token.strip(), KEY.read_text(encoding="utf-8").strip()
    )


def allowed(name: str) -> bool:
    """May this action run? Open actions always; owner-only ones need the key
    when the lock is on."""
    return name not in OWNER_ONLY or not locked() or owner_ok.get()
