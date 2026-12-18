"""Phone link: only the paired phone gets in from off the PC; shared history."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ultron import phone_link

LOCAL = {"origin": "http://localhost:5173", "host": "localhost"}
PHONE = {"origin": "http://tauri.localhost", "host": "pc.tail1234.ts.net"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    from ultron.server import ultron_brain

    monkeypatch.setattr(phone_link, "KEY", tmp_path / "phone.key")
    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path))
    monkeypatch.setattr(ultron_brain, "_tailnet_address", lambda: None)
    app = FastAPI()
    app.include_router(ultron_brain.ultron_router)

    @app.get("/v1/models")  # stands in for every non-Ultron route
    def models():
        return {"ok": True}

    app.add_middleware(phone_link.guard_middleware)
    return TestClient(app)


def test_phone_needs_key_everywhere(client):
    # Not paired: the phone host is refused, on Ultron and non-Ultron routes.
    assert client.get("/v1/ultron/history", headers=PHONE).status_code == 403
    assert client.get("/v1/models", headers=PHONE).status_code == 403
    # Relayed by tailscale serve with a local Host: still remote.
    relayed = {**LOCAL, "x-forwarded-for": "100.64.0.7"}
    assert client.get("/v1/models", headers=relayed).status_code == 403
    # The phone cannot pair itself; only this PC can.
    assert client.post("/v1/ultron/phone", headers=PHONE).status_code == 403

    key = client.post("/v1/ultron/phone", headers=LOCAL).json()["key"]
    good = {**PHONE, "x-ultron-phone": key}
    assert client.get("/v1/ultron/history", headers=good).status_code == 200
    assert client.get("/v1/models", headers=good).status_code == 200
    wrong = {**PHONE, "x-ultron-phone": "x"}
    assert client.get("/v1/models", headers=wrong).status_code == 403
    # Still can't pair or unpair from the phone, even with the key.
    assert client.delete("/v1/ultron/phone", headers=good).status_code == 403

    client.delete("/v1/ultron/phone", headers=LOCAL)
    # Unpairing locks the phone out.
    assert client.get("/v1/models", headers=good).status_code == 403


def test_history_dedups_by_id(client):
    e = [
        {"id": "a1", "role": "user", "text": "hi", "from": "phone", "ts": 1},
        {"id": "a2", "role": "ultron", "text": "Hello sir.", "from": "phone", "ts": 2},
        {"id": "bad", "role": "system", "text": "nope"},
    ]

    def add():
        r = client.post("/v1/ultron/history", json={"entries": e}, headers=LOCAL)
        return r.json()["added"]

    assert add() == 2
    assert add() == 0  # same ids again: nothing stored twice
    got = client.get("/v1/ultron/history", headers=LOCAL).json()["entries"]
    assert [x["text"] for x in got] == ["hi", "Hello sir."]
    assert got[0]["from"] == "phone"
