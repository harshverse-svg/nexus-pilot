"""The four ideas taken from Open Skydive: one-call page read, numbered items,
task-only context for PC actions, repeat guard + checked "done"."""

import json
from types import SimpleNamespace as NS

import pytest

pytest.importorskip("uiautomation")

from ultron.server import desktop_control as d  # noqa: E402
from ultron.server import ultron_brain as b  # noqa: E402


# -- 1. one cached read ------------------------------------------------------------
class _Node:
    def __init__(self, kind, name="", rect=(0, 0, 10, 10), kids=(), local=""):
        self.CachedControlType, self.CachedName = kind, name
        self.CachedBoundingRectangle = NS(
            left=rect[0], top=rect[1], right=rect[2], bottom=rect[3]
        )
        self.CachedIsPassword, self.CachedLocalizedControlType = False, local
        self._kids = list(kids)

    def GetCachedChildren(self):
        if not self._kids:
            return None
        return NS(Length=len(self._kids), GetElement=lambda i: self._kids[i])


def test_one_cached_read_keeps_page_items_first_and_names_video_players(monkeypatch):
    from uiautomation import uiautomation as U

    btn, link, doc, group = 50000, 50005, 50030, 50026
    tree = _Node(
        50032,
        "Edge",
        kids=[
            _Node(btn, "Back"),  # browser toolbar
            _Node(
                doc,
                "Page",
                kids=[
                    _Node(link, "Reels"),
                    _Node(
                        50020, "A video", local="heading", kids=[_Node(link, "A video")]
                    ),
                    _Node(group, "", (0, 0, 500, 800), local="Video player"),
                    _Node(
                        group, "just a box"
                    ),  # unnamed-type group with a name: not clickable
                    _Node(btn, "Unmute"),
                    _Node(
                        link, "Far below", (0, 5000, 10, 5010)
                    ),  # "on screen" per Edge
                ],
            ),
        ],
    )
    calls = []
    iu = NS(
        CreateCacheRequest=lambda: NS(AddProperty=lambda p: None),
        CreateAndCondition=lambda a, c: (a, c),
        CreatePropertyCondition=lambda p, v: (p, v),
        RawViewCondition="raw",
    )
    monkeypatch.setattr(
        U._AutomationClient, "instance", staticmethod(lambda: NS(IUIAutomation=iu))
    )
    win = NS(
        NativeWindowHandle=1,
        ClassName="Chrome_WidgetWin_1",  # a browser: the page itself isn't listed
        BoundingRectangle=NS(left=0, top=0, right=1920, bottom=1080),
        Element=NS(BuildUpdatedCache=lambda req: calls.append(1) or tree),
    )
    d._CACHE.clear()
    got = d._snapshot(win, fresh=True)
    names = [e.name for e in got]
    assert ("A video", "Hyperlink") in [
        (e.name, e.type) for e in got
    ]  # the link, not its heading
    assert names == [
        "Reels",
        "A video",
        "Video player",
        "Unmute",
        "Back",
    ]  # page items first, in order
    assert calls == [1]  # one call for the whole window


# -- 2. numbered items ---------------------------------------------------------------
def test_numbered_item_is_rechecked_and_refused_when_it_moved(monkeypatch):
    win = NS(NativeWindowHandle=7)
    reels = d._El("Reels", "Hyperlink", 100, 40, False)
    d._SHOWN[7] = [reels, d._El("Reels", "Hyperlink", 300, 400, False)]  # two namesakes
    monkeypatch.setattr(
        d,
        "_snapshot",
        lambda w, fresh=False: [reels, d._El("Reels", "Hyperlink", 300, 400, False)],
    )
    el, why = d._numbered(win, 2)
    assert (el.x, el.y) == (
        300,
        400,
    ) and not why  # the second one, not the first namesake
    monkeypatch.setattr(d, "_snapshot", lambda w, fresh=False: [reels])  # it went away
    el, why = d._numbered(win, 2)
    assert el is None and "no longer there" in why
    assert "no item #9" in d._numbered(win, 9)[1]


def test_click_reports_whether_the_page_changed(monkeypatch):
    pages = iter(
        [
            [d._El("Unmute", "Button", 5, 5, False)],
            [d._El("Mute", "Button", 5, 5, False)],
        ]
    )
    monkeypatch.setattr(d, "_window", lambda app: NS(NativeWindowHandle=1, Name="Edge"))
    monkeypatch.setattr(d, "_snapshot", lambda w, fresh=False: next(pages))
    monkeypatch.setattr(d, "focus", lambda h: True)
    monkeypatch.setattr(d, "click_at", lambda *a, **k: None)
    monkeypatch.setattr(d, "_dialogs", lambda w: set())
    monkeypatch.setattr(d.time, "sleep", lambda s: None)
    assert "; the page changed" in d.execute("click", {"name": "Unmute", "at": [5, 5]})
    # a slow page: unchanged on the first looks, changed by the third
    pages = iter(
        [[d._El("Issues", "Button", 5, 5, False)]] * 3
        + [[d._El("New issue", "Button", 5, 5, False)]]
    )
    assert "; the page changed" in d.execute("click", {"name": "Issues", "at": [5, 5]})
    pages = iter([[d._El("Play", "Button", 5, 5, False)]] * 6)  # before + 5 looks
    assert "nothing on the page changed" in d.execute(
        "click", {"name": "Play", "at": [5, 5]}
    )


# -- 3. task-only context, 4. repeat guard and checked done ----------------------------
def _brain(monkeypatch, replies, results):
    seen, ran = [], []

    def fake_stream(convo, own_browser=True, model=None, effort=None):
        seen.append([dict(m) for m in convo])
        return (yield from ()) or replies.pop(0)

    monkeypatch.setattr(b, "_chat_stream", fake_stream)
    monkeypatch.setattr(b, "_prefetch", lambda *a, **k: None)
    monkeypatch.setattr(b, "desktop_control_enabled", lambda: True)
    monkeypatch.setattr(
        b,
        "_run_tool",
        lambda conv, name, args, said="": ran.append(name) or results.pop(0),
    )
    return seen, ran


def _call(name, args):
    return {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {
                "id": "1",
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(args)},
            }
        ],
    }


HISTORY = [
    {"role": "system", "content": "You are Ultron."},
    {"role": "user", "content": "Click on Reels"},
    {
        "role": "assistant",
        "content": "Opening Reels now, sir.",
    },  # never done: must not leak
    {"role": "user", "content": "Unmute the reel"},
]


def test_pc_task_gets_the_task_and_earlier_words_not_the_old_chat(monkeypatch):
    done = {"role": "assistant", "content": "Unmuted."}
    seen, _ = _brain(
        monkeypatch, [done, done], []
    )  # a no-tool "Unmuted." is sent back once
    list(b.reply_events("t", HISTORY))
    text = json.dumps(seen[0])
    assert "Opening Reels now" not in text  # the old claimed-but-not-done reply is gone
    assert "Click on Reels" in text and "Unmute the reel" in text  # the words stay
    assert seen[0][-2]["role"] == "user" and seen[0][-2]["content"] == "Unmute the reel"


def test_chat_question_keeps_the_conversation(monkeypatch):
    seen, _ = _brain(monkeypatch, [{"role": "assistant", "content": "Paris."}], [])
    list(
        b.reply_events(
            "t",
            [
                *HISTORY[:3],
                {"role": "user", "content": "What is the capital of France?"},
            ],
        )
    )
    assert "Opening Reels now" in json.dumps(seen[0])


def test_an_action_that_changed_nothing_is_not_repeated_and_done_is_checked(
    monkeypatch,
):
    click = _call("desktop_click", {"id": 3, "app": "Edge"})
    replies = [
        click,
        click,
        {"role": "assistant", "content": "Done."},
        {"role": "assistant", "content": "It didn't unmute."},
    ]
    seen, ran = _brain(
        monkeypatch,
        replies,
        ["Clicked “Unmute” in Edge, but nothing on the page changed."],
    )
    out = "".join(x for x in b.reply_events("t", HISTORY) if isinstance(x, str))
    assert ran == ["desktop_click"]  # the identical second click was refused, not run
    assert "Skipped: you already did exactly this" in json.dumps(seen[2])
    assert "changed nothing on the page" in json.dumps(seen[3])  # "Done." was checked
    assert "Done." not in out and "didn't unmute" in out


def test_two_dead_clicks_in_a_row_stop_the_click_spray(monkeypatch):
    replies = [_call("desktop_click", {"id": n, "app": "Edge"}) for n in (1, 2, 3, 4)]
    replies.append(
        {
            "role": "assistant",
            "content": "Those clicks did nothing; a dialog may be open.",
        }
    )
    seen, ran = _brain(
        monkeypatch,
        replies,
        ["Clicked “x” in Edge, but nothing on the page changed."] * 4,
    )
    list(b.reply_events("t", HISTORY))
    assert ran == ["desktop_click", "desktop_click"]  # clicks 3 and 4 were refused
    assert "Stopped: your last two clicks" in json.dumps(seen[3])


def test_a_json_style_bare_call_runs_instead_of_being_spoken(monkeypatch):
    monkeypatch.setattr(b, "desktop_control_enabled", lambda: True)
    calls = b._bare_call('desktop_elements {"app":"Edge"}')
    assert calls and calls[0]["function"] == {
        "name": "desktop_elements",
        "arguments": '{"app":"Edge"}',
    }
    assert b._bare_call("desktop_elements {not json}") == []


def test_headings_and_the_browsers_close_button():
    assert d._RISKY.search("Close") and d._RISKY.search("Close tab")
    assert not d._RISKY.search("Close friends") and not d._RISKY.search(
        "Closed captions"
    )


def test_a_short_follow_up_reads_the_page_only_when_it_names_something_there(
    monkeypatch,
):
    monkeypatch.setattr(b, "desktop_control_enabled", lambda: True)
    page = '{"elements": ["#1 TabItem Issues", "#2 TabItem Pull requests"]}'
    monkeypatch.setattr(b, "_run_tool", lambda conv, name, args, said="": page)
    assert "Pull requests" in b._prefetch(
        "t", "Now the pull requests", "Open the issues tab"
    )
    assert "Pull requests" in b._prefetch("t", "Open the issues tab")
    assert b._prefetch("t", "open chrome") is None  # launching, not about its page
    assert b._prefetch("t", "a joke please", "Open the issues tab") is None


def test_a_call_written_as_text_is_never_spoken(monkeypatch):
    said = 'desktop_click {"id": 15, "app": "Edge"} Done.'
    first = {**_call("desktop_click", {"id": 15, "app": "Edge"}), "content": said[:39]}
    replies = [first, {"role": "assistant", "content": said}]

    def fake_stream(convo, own_browser=True, model=None, effort=None):
        msg = replies.pop(0)
        for i in range(0, len(msg["content"]), 7):  # streamed in small pieces
            yield msg["content"][i : i + 7]
        return msg

    monkeypatch.setattr(b, "_chat_stream", fake_stream)
    monkeypatch.setattr(b, "_prefetch", lambda *a, **k: None)
    monkeypatch.setattr(b, "desktop_control_enabled", lambda: True)
    monkeypatch.setattr(
        b, "_run_tool", lambda *a, **k: "Clicked “Unmute” in Edge; the page changed."
    )
    out = "".join(x for x in b.reply_events("t", HISTORY) if isinstance(x, str))
    assert "desktop_click" not in out and "Done." in out


def test_a_round_where_one_click_worked_is_not_doubted(monkeypatch):
    two = _call("desktop_click", {"id": 12, "app": "Edge"})
    two["tool_calls"].append(
        {
            "id": "2",
            "type": "function",
            "function": {"name": "desktop_click", "arguments": '{"id": 13}'},
        }
    )
    results = [
        "Clicked “History” in Edge; the page changed.",
        "Clicked “History” in Edge, but nothing on the page changed.",
    ]
    seen, ran = _brain(
        monkeypatch, [two, {"role": "assistant", "content": "Opened History."}], results
    )
    out = "".join(x for x in b.reply_events("t", HISTORY) if isinstance(x, str))
    assert out == "Opened History." and len(seen) == 2  # spoken, not sent back to check


def test_a_click_that_opens_a_dialog_says_so(monkeypatch):
    opened = iter([set(), {"Open"}])
    monkeypatch.setattr(d, "_window", lambda app: NS(NativeWindowHandle=1, Name="Edge"))
    monkeypatch.setattr(
        d, "_snapshot", lambda w, fresh=False: [d._El("Reel", "Button", 5, 5, False)]
    )
    monkeypatch.setattr(d, "_dialogs", lambda w: next(opened))
    monkeypatch.setattr(d, "focus", lambda h: True)
    monkeypatch.setattr(d, "click_at", lambda *a, **k: None)
    monkeypatch.setattr(d.time, "sleep", lambda s: None)
    got = d.execute("click", {"name": "Reel", "at": [5, 5]})
    assert "“Open” opened over the page" in got and "esc" in got


def test_the_users_words_point_at_the_item_they_name(monkeypatch):
    monkeypatch.setattr(b, "desktop_control_enabled", lambda: True)
    page = (
        '{"elements": ["#4 Hyperlink Reels", "#32 Button Reel", "#33 Heading Reels"]}'
    )
    monkeypatch.setattr(b, "_run_tool", lambda conv, name, args, said="": page)
    got = b._prefetch("t", "Click on Reels")
    assert (
        "name these items exactly: #4 Hyperlink Reels." in got
    )  # not "Reel", not the heading


# -- vision fallback: numbered tags on a screenshot ------------------------------------
def _point_setup(monkeypatch, reply, items):
    from PIL import Image, ImageGrab

    from ultron.server import vision_mode

    sent = {}
    monkeypatch.setattr(d, "_snapshot", lambda w, fresh=False, unnamed=False: items)
    monkeypatch.setattr(d, "focus", lambda h: True)
    monkeypatch.setattr(d.time, "sleep", lambda s: None)
    monkeypatch.setattr(
        ImageGrab, "grab", lambda bbox=None: Image.new("RGB", (400, 300))
    )
    monkeypatch.setattr(
        vision_mode, "look", lambda img, q, **k: sent.update(k) or reply
    )
    return NS(
        NativeWindowHandle=1,
        Name="Edge",
        BoundingRectangle=NS(left=0, top=0, right=400, bottom=300),
    ), sent


def test_the_tag_the_model_reads_maps_to_that_controls_exact_spot(monkeypatch):
    items = [
        d._El("Search", "Edit", 50, 20, False),
        d._El("", "Button", 380, 20, False),
    ]
    win, sent = _point_setup(monkeypatch, "2", items)
    assert d._locate(win, "the bell icon") == (380, 20)  # tag 2: an icon with no name
    assert sent["local"] is False and sent["prefer"] == "nano-omni"
    win, _ = _point_setup(monkeypatch, "NONE", items)
    assert d._locate(win, "a unicorn") is None
    win, _ = _point_setup(monkeypatch, "7", items)  # a tag that doesn't exist
    assert d._locate(win, "x") is None


def test_pointing_sends_no_picture_of_a_password_and_risky_targets_still_ask(
    monkeypatch,
):
    win, _ = _point_setup(monkeypatch, "1", [d._El("Password", "Edit", 5, 5, True)])
    assert "password" in d._point(win, "Edge", {"target": "the login button"})
    win, _ = _point_setup(monkeypatch, "1", [d._El("", "Button", 5, 5, False)])
    got = d._point(win, "Edge", {"target": "the delete icon"})
    assert isinstance(got, dict) and "confirm" in got and got["args"]["at"] == [5, 5]


def test_look_tries_the_preferred_model_first(monkeypatch):
    from ultron.server import vision_mode as v

    tried = []
    monkeypatch.setattr(v, "jpeg_b64", lambda s: s)
    monkeypatch.setattr(
        "ultron.server.cloud_router._load_keys",
        lambda: {"NVIDIA_API_KEY": "k", "OPENROUTER_API_KEY": "k"},
    )
    monkeypatch.setattr(v, "_DOWN", {})

    def post(url, **kw):
        tried.append(kw["json"]["model"])
        raise RuntimeError("offline")

    monkeypatch.setattr(v.httpx, "post", post)
    assert v.look("x", "q", prompt="p", local=False, prefer="nano-omni") == ""
    assert "nano-omni" in tried[0] and len(tried) == len(v.CLOUD)


def test_voice_id_lets_a_short_yes_in_a_long_silent_clip_through(monkeypatch):
    import numpy as np

    from ultron import voice_id

    monkeypatch.setattr(voice_id, "active", lambda: True)
    monkeypatch.setattr(voice_id, "embed", lambda a: np.zeros(2))
    monkeypatch.setattr(voice_id, "_owner", lambda: np.zeros(2))
    rng = np.random.default_rng(0)
    yes = np.concatenate([np.zeros(16000), rng.normal(0, 0.3, 6400), np.zeros(8000)])
    assert voice_id.score(yes.astype(np.float32)) is None  # 0.4 s of voice: not judged
    talk = rng.normal(0, 0.3, 32000).astype(np.float32)  # 2 s of voice: judged
    assert voice_id.score(talk) == 0.0


def test_a_text_box_named_post_is_typed_into_but_a_post_button_waits_for_yes(
    monkeypatch,
):
    els = [
        d._El("Post body text field", "Edit", 5, 5, False),
        d._El("Post", "Button", 9, 9, False),
    ]
    monkeypatch.setattr(d, "_window", lambda app: NS(NativeWindowHandle=1, Name="Edge"))
    monkeypatch.setattr(d, "_snapshot", lambda w, fresh=False: els)
    monkeypatch.setattr(d, "aim", lambda el: None)
    monkeypatch.setattr(d, "execute", lambda action, payload: f"did {payload['name']}")
    assert d.run("desktop_click", {"name": "Post body text field"}, "") == (
        "did Post body text field"
    )
    assert "confirm" in d.run("desktop_click", {"name": "Post"}, "")


def test_the_active_window_is_never_ultrons_own():
    import ctypes

    fg = ctypes.windll.user32.GetForegroundWindow()
    front = d._front()
    assert front and not d._ours(front) or front == fg
