from ultron.server import self_dev


def test_protected_files_are_refused():
    for f in (
        "AGENTS.md",
        "scripts/regress.py",
        ".github/workflows/ci.yml",
        "src/ultron/server/self_dev.py",
        "uv.lock",
        "frontend/package-lock.json",
    ):
        assert self_dev.PROTECTED.match(f), f
    for f in ("src/ultron/ultron_voice.py", "tests/test_x.py", "frontend/src/App.tsx"):
        assert not self_dev.PROTECTED.match(f), f


def test_only_the_users_own_go_starts_coding(monkeypatch):
    started = []
    monkeypatch.setattr(
        self_dev.threading,
        "Thread",
        lambda **kw: type(
            "T", (), {"start": lambda self: started.append(kw["args"])}
        )(),
    )
    self_dev._job.clear()
    assert "no plan" in self_dev.go("go").lower()
    self_dev._job.update(state="awaiting_go", branch="b")
    assert "say go yourself" in self_dev.go("hmm, not sure").lower()
    assert self_dev._job["state"] == "awaiting_go" and not started
    assert "building" in self_dev.go("yes, go ahead").lower()
    assert self_dev._job["state"] == "coding" and started
    self_dev._job.clear()


def _route(text):
    from ultron.server import ultron_brain

    for pat, act in ultron_brain._INSTANT:
        if (m := pat.fullmatch(text)) and (out := act(m)) is not None:
            return out
    return None


def test_voice_phrases_reach_self_dev_and_restart():
    from ultron.server import ultron_brain

    ask = "I want this feature inside of you: tell me my battery percentage"
    assert _route(ask) == ("self_dev", {"action": "start", "request": ask})
    assert _route("add a dark mode to yourself")[1]["action"] == "start"
    assert _route("stop coding") == ("self_dev", {"action": "stop"})
    assert _route("what's the weather like") is None
    self_dev._job.clear()
    assert _route("go") is None  # no plan waiting: "go" is left to the model
    self_dev._job.update(state="awaiting_go")
    assert _route("go") == ("self_dev", {"action": "go"})
    assert _route("yes, build it") == ("self_dev", {"action": "go"})
    # answers to other questions never start coding while a plan waits
    assert _route("Yes, do it.") is None and _route("go ahead") is None
    self_dev._job.clear()
    before = ultron_brain._RESTART["at"]
    assert "Restarting" in _route("restart yourself")
    assert ultron_brain._RESTART["at"] > before


def test_test_yourself_runs_the_regression_check():
    for said in (
        "Can you run a full test suite? Regression testing upon yourself.",
        "Can you create one regression test and run it to yourself on on you?",
        "test yourself",
    ):
        assert _route(said) == ("self_dev", {"action": "test"}), said


def test_progress_is_real_and_ultron_knows_it(monkeypatch):
    from ultron.server import ultron_brain

    self_dev._job.clear()
    self_dev._test.clear()
    assert _route("what's the progress?") is None  # nothing running: not ours
    assert ultron_brain._self_awareness() == ""
    self_dev._test.update(
        state="running", at=0, done=6, failed=[], section="Sanity", total=12
    )
    monkeypatch.setattr(self_dev.time, "time", lambda: 30)
    assert "6 checks done, about 50%, now on Sanity" in self_dev.test_line()
    assert _route("what's the progress?") == ("self_dev", {"action": "status"})
    assert _route("show me the report") == ("self_dev", {"action": "report"})
    assert "about 50%" in ultron_brain._self_awareness()
    self_dev._test.update(state="failed", took=40, end=30, failed=["tsc  2 errors"])
    assert "1 of 6 checks failed: tsc" in self_dev.test_line()
    self_dev._test.clear()


def test_asking_about_tests_lists_them_and_system_check_routes():
    for said in (
        "I'd like you to run a regression test, but first I would like to know "
        "what regression test you would be running upon you.",
        "Give me a list of the regression tests you run on yourself",
    ):
        assert _route(said) == ("self_dev", {"action": "list"}), said
    for said in ("System check please", "check my PC's health", "run a system scan"):
        assert _route(said) == ("self_dev", {"action": "syscheck"}), said
    assert _route("check the system volume") is None
    assert "\\" not in self_dev.checklist()


def test_system_check_scores_and_never_reads_paths(monkeypatch):
    from ultron.server import ultron_brain

    monkeypatch.setattr(
        ultron_brain,
        "machine_stats",
        lambda sample=None: {
            "cpu": 20,
            "ram_used": 12.0,
            "ram_total": 16.0,
            "reply_ms": 900,
            "gpu": {"util": 10, "vram_used": 1.0, "vram_total": 4.0},
        },
    )
    said = self_dev.syscheck()
    assert "% healthy" in said and "\\" not in said
    names = {i["name"]: i["score"] for i in self_dev._health["items"]}
    assert names["CPU headroom"] == 80 and names["Memory free"] == 25
    assert names["Brain speed"] == 100
    self_dev._test.update(state="passed", done=20, failed=[], took=30, end=0)
    assert "\\" not in self_dev.test_line()
    self_dev._test.clear()
    self_dev._health.clear()


def test_feature_requests_for_ultron_reach_self_dev():
    for said in (
        "Ultron, can you add a restart button in the desktop app as well as "
        "browser for you?",
        "add a dark mode to the HUD",
        "change your UI so the clock is bigger",
    ):
        out = _route(said)
        assert out and out[1]["action"] == "start", said
    for said in ("open the settings app", "add milk to my shopping list"):
        out = _route(said)
        assert not out or out[0] != "self_dev", said


def test_apply_needs_a_finished_job_and_the_users_word(monkeypatch):
    calls = []
    monkeypatch.setattr(self_dev, "_git", lambda *a, **k: calls.append(a) or "")
    self_dev._job.clear()
    assert "no finished change" in self_dev.apply("apply it")
    self_dev._job.update(state="done", branch="ultron-self/x", request="r")
    assert "say apply it yourself" in self_dev.apply("sounds good")
    assert not any(c[0] == "merge" for c in calls)
    assert "Applied" in self_dev.apply("apply it")
    assert any(c[0] == "merge" for c in calls) and self_dev._job["state"] == "applied"
    assert _route("apply it") == ("self_dev", {"action": "apply"})
    self_dev._job.clear()


def test_server_drops_ultrons_own_voice_from_either_app():
    from ultron.server import assistant_tools, ultron_brain

    assistant_tools._SAID.clear()
    assistant_tools.remember_said(
        "I'm sorry, I can't add buttons or change the Ultron app or browser UI."
    )
    assert assistant_tools.is_own_echo("I can't add buttons or change the Ultron app")
    assert not assistant_tools.is_own_echo("yes add it")  # short: the user
    assert not assistant_tools.is_own_echo("open chrome and search the weather")
    assert not assistant_tools.is_own_echo(  # the user reusing its words
        "can you add buttons to the Ultron app please"
    )
    heard = [{"role": "user", "content": "can't add buttons or change the browser"}]
    assert list(ultron_brain.reply_events("echo-test", heard)) == []
    assistant_tools._SAID.clear()


def test_notes_join_the_waiting_change():
    self_dev._job.clear()
    assert "no change waiting" in self_dev.note("keep it minimal")
    self_dev._job.update(state="awaiting_go", request="add a restart button")
    self_dev.note("keep it minimal")
    assert self_dev._job["request"].endswith("Also: keep it minimal")
    out = _route(
        "Ultron, can you add a restart button in desktop app as well as browser?"
    )
    assert out and out[1]["action"] == "start"
    self_dev._job.clear()


def test_a_waiting_job_survives_a_restart(tmp_path, monkeypatch):
    monkeypatch.setattr(self_dev, "HOME", tmp_path)
    monkeypatch.setattr(self_dev, "_SAVED", tmp_path / "job.json")
    self_dev._job.clear()
    self_dev._job.update(state="awaiting_go", dir=tmp_path, branch="b", request="r")
    self_dev._save()
    self_dev._job.clear()
    self_dev._load()
    assert self_dev.waiting() and self_dev._job["dir"] == tmp_path
    self_dev._job.update(state="coding")  # a job that was mid-run is not restored
    self_dev._save()
    self_dev._job.clear()
    self_dev._load()
    assert not self_dev._job
