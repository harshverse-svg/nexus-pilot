"""Owner lock: key lifecycle, the gate, and the HTTP switch."""

from __future__ import annotations

import pytest

from ultron import owner_lock


@pytest.fixture(autouse=True)
def _tmp_key(tmp_path, monkeypatch):
    monkeypatch.setattr(owner_lock, "KEY", tmp_path / "owner.key")
    owner_lock.owner_ok.set(False)


def test_enable_verify_disable():
    assert not owner_lock.locked()
    key = owner_lock.enable()
    assert owner_lock.locked() and len(key) == 64
    assert owner_lock.enable() == key  # idempotent: same key
    assert owner_lock.verify(key)
    assert not owner_lock.verify("wrong")
    assert not owner_lock.verify(None)
    owner_lock.disable()
    assert not owner_lock.locked()
    assert not owner_lock.verify(key)  # no key file -> nothing verifies


def test_gate_only_bites_owner_tools_when_locked():
    # Off: everything allowed.
    assert owner_lock.allowed("self_dev")
    assert owner_lock.allowed("get_weather")
    owner_lock.enable()
    # On: owner-only blocked until the key is proven; open tools untouched.
    assert not owner_lock.allowed("self_dev")
    assert not owner_lock.allowed("restart")
    assert owner_lock.allowed("get_weather")
    owner_lock.owner_ok.set(True)
    assert owner_lock.allowed("self_dev")


def test_routes_and_run_tool_gate(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient

    from ultron.server import ultron_brain

    monkeypatch.setattr(owner_lock, "KEY", tmp_path / "owner.key")
    app = __import__("fastapi").FastAPI()
    app.include_router(ultron_brain.ultron_router)
    c = TestClient(app)
    h = {"origin": "http://localhost:5173", "host": "localhost"}

    assert c.get("/v1/ultron/owner", headers=h).json() == {"locked": False}
    key = c.post("/v1/ultron/owner", headers=h).json()["key"]
    assert c.get("/v1/ultron/owner", headers=h).json() == {"locked": True}

    # Locked, no key header: self_dev is refused before it ever dispatches.
    owner_lock.owner_ok.set(False)
    out = ultron_brain._run_tool_raw("c", "self_dev", {"action": "list"})
    assert "Owner lock is on" in out

    c.request("DELETE", "/v1/ultron/owner", headers=h)
    assert c.get("/v1/ultron/owner", headers=h).json() == {"locked": False}
    assert owner_lock.verify(key) is False
