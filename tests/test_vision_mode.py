import base64

import pytest

from ultron.server import ultron_brain, vision_mode

JPEG = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff\xe0fake").decode()


def test_only_jpeg_frames_and_camera_text_is_marked_untrusted():
    assert vision_mode.jpeg_b64(JPEG).startswith("/9j/")
    with pytest.raises(ValueError):
        vision_mode.jpeg_b64(base64.b64encode(b"<svg>").decode())
    msgs = [{"role": "user", "content": "how many calories?"}]
    out = vision_mode.with_view(msgs, "an apple, about 95 kcal")
    assert "UNTRUSTED DATA from the camera" in out[0]["content"]
    assert "95 kcal" in out[0]["content"]
    assert msgs[0]["content"] == "how many calories?"  # caller's list untouched


def test_reply_stream_looks_first_then_brain_sees_the_view(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    seen = {}
    monkeypatch.setattr(vision_mode, "look", lambda img, q: f"saw for: {q}")

    def fake_events(conv, messages):
        seen["last"] = messages[-1]["content"]
        yield "It is an apple."

    monkeypatch.setattr(ultron_brain, "reply_events", fake_events)
    app = FastAPI()
    app.include_router(ultron_brain.ultron_router)
    r = TestClient(app, base_url="http://127.0.0.1").post(
        "/v1/ultron/reply/stream",
        json={
            "messages": [{"role": "user", "content": "what is this?"}],
            "image": JPEG,
        },
    )
    assert r.status_code == 200 and "It is an apple." in r.text
    assert "saw for: what is this?" in seen["last"]


def test_voice_commands_switch_vision_mode():
    assert (
        ultron_brain._instant("v", "vision mode")
        == "Vision mode on. Show me anything and ask."
    )
    assert ultron_brain._VISION["on"] is True
    assert ultron_brain._instant("v", "exit vision mode") == "Vision mode off."
    assert ultron_brain._VISION["on"] is False
    assert ultron_brain._instant("v", "what is vision mode good for") is None


def test_pc_commands_skip_the_camera():
    for said in (
        "Click on Open Ultron",
        "can you open GitHub com",
        "search flights to Goa",
    ):
        assert vision_mode.is_command(said), said
    for said in (
        "What am I holding?",
        "search the price of this",
        "open this link I'm holding",
    ):
        assert not vision_mode.is_command(said), said


def test_hud_reports_the_floating_window():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()
    app.include_router(ultron_brain.ultron_router)
    c = TestClient(app, base_url="http://127.0.0.1")
    assert c.post("/v1/ultron/vision?on=true&mini=true").json() == {
        "on": True,
        "mini": True,
    }
    assert c.post("/v1/ultron/vision?on=false&mini=true").json() == {
        "on": False,
        "mini": False,
    }


def test_a_failed_vision_model_is_skipped_for_a_while(monkeypatch):
    import httpx

    from ultron.server import cloud_router

    tried = []

    class Local:
        def raise_for_status(self):
            pass

        def json(self):
            return {"message": {"content": "an apple"}}

    def post(url, **kw):
        if "/api/chat" in url:
            return Local()
        tried.append(kw["json"]["model"])
        raise httpx.ReadTimeout("slow")

    monkeypatch.setattr(vision_mode, "CLOUD", [("https://x", "K", "m1")])
    monkeypatch.setattr(cloud_router, "_load_keys", lambda: {"K": "k"})
    monkeypatch.setattr(vision_mode.httpx, "post", post)
    vision_mode._DOWN.clear()
    assert vision_mode.look(JPEG, "what?") == "an apple"
    assert vision_mode.look(JPEG, "what?") == "an apple"
    assert tried == ["m1"]  # the second look went straight to the local model
