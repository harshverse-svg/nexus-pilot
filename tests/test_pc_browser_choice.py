"""Ultron opens a site in the user's Edge once, not a new tab each time."""

import sys

import pytest

from ultron.server import pc_control


def test_open_website_does_not_reopen_the_same_site(monkeypatch):
    opened = []
    monkeypatch.setattr(pc_control.webbrowser, "open", opened.append)
    monkeypatch.setattr(pc_control, "_OPENED", {})
    monkeypatch.setattr(pc_control, "_showing", lambda site: False)
    said = "open github.com"
    assert (
        pc_control.run("open_website", {"url_or_search": "github.com"}, said)
        == "Opened github.com."
    )
    again = pc_control.run("open_website", {"url_or_search": "github.com"}, said)
    assert "already open" in again and "desktop_click" in again
    assert opened == ["https://github.com"]


@pytest.mark.skipif(sys.platform != "win32", reason="desktop control is Windows-only")
def test_click_prefers_the_link_over_the_list_holding_it(monkeypatch):
    from ultron.server import desktop_control as dc

    box = dc._El("Top repositories a/OpenUltron a/zenvoy", "Group", 1, 1, False)
    link = dc._El("a/OpenUltron", "Hyperlink", 2, 2, False)
    monkeypatch.setattr(dc, "_snapshot", lambda win, fresh=False: [box, link])
    assert dc._find(None, "OpenUltron") is link


def test_mentions_of_the_users_browser_read_their_page_first():
    from ultron.server.ultron_brain import _OWN_PAGE

    for said in (
        "Can you see my edge browser where I have open github.com?",
        "click it in Chrome",
    ):
        assert _OWN_PAGE.search(said), said
    assert not _OWN_PAGE.search("what's the weather in Pune")


@pytest.mark.skipif(sys.platform != "win32", reason="desktop control is Windows-only")
def test_follow_ups_stay_on_the_users_page_and_own_browser_needs_asking(monkeypatch):
    from ultron.server import ultron_brain as b

    monkeypatch.setattr(b, "desktop_control_enabled", lambda: True)
    monkeypatch.setattr(b, "_run_tool", lambda conv, name, args, said: f"{name} {args}")
    before = "It's already open in Edge. Just check it."
    got = b._prefetch(
        "t", "On the same web page, can you click on discussions?", before
    )
    assert got and got.startswith("desktop_elements {'app': 'Edge'}")
    assert b._prefetch("t", "tell me a joke", before) is None
    names = {t["function"]["name"] for t in b._tools(own_browser=False)}
    assert "desktop_click" in names and not any(n.startswith("browser_") for n in names)


def test_named_pages_count_as_the_users_page():
    from ultron.server.ultron_brain import _OWN_PAGE

    assert _OWN_PAGE.search(
        "Can you open the first discussion now from the discussion page?"
    )


def test_brain_falls_back_to_the_combo_when_its_model_fails(monkeypatch):
    import contextlib

    from ultron.server import ultron_brain as b

    asked = []

    @contextlib.contextmanager
    def fake_stream(method, url, json, timeout, headers=None):
        asked.append(json["model"])
        if json["model"] == "some/other-model":
            raise b.httpx.ConnectError("down")

        class R:
            def raise_for_status(self):
                pass

            def iter_lines(self):
                yield 'data: {"choices":[{"delta":{"content":"Hi."}}]}'
                yield "data: [DONE]"

        yield R()

    monkeypatch.setattr(b.httpx, "stream", fake_stream)
    gen = b._chat_stream([{"role": "user", "content": "hi"}], model="some/other-model")
    assert next(gen) == "Hi."
    assert asked == ["some/other-model", b.CLOUD_MODEL]


def test_claimed_actions_without_a_tool_are_caught():
    from ultron.server import ultron_brain as b

    for said in [
        "Unmuted the reel.",
        "I've clicked it.",
        "Done.",
        "Opening GitHub now, sir.",
    ]:
        assert b._CLAIMED_DONE.match(said) or b._ANNOUNCED.search(said), said
    for said in ["Indeed, it is 28 degrees.", "Paris is the capital of France."]:
        assert not (b._CLAIMED_DONE.match(said) or b._ANNOUNCED.search(said)), said


def test_pause_and_resume_a_reel_use_the_media_key_and_bare_calls_run():
    from ultron.server import ultron_brain as b

    def routed(said):
        for p, f in b._INSTANT:
            m = p.fullmatch(said)
            if m:
                return f(m)
        return None

    for said in ["Pause the reel", "Play it again", "resume the video", "pause"]:
        assert routed(said) == ("media_control", {"action": "play_pause"}), said
    for said in ["Play the first video", "Play lofi music on YouTube"]:
        assert routed(said) is None, said
    call = b._bare_call("media_control action=play_pause")[0]["function"]
    assert call["name"] == "media_control" and "play_pause" in call["arguments"]
    assert b._bare_call("The weather is nice.") == []
