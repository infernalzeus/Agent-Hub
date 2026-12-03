"""Replay keeps a record (each step, its time, a picture), opens the app first when it is closed, can be stopped, and is what the routines panel shows before you approve."""
import asyncio
import os
import json

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from hub.features import pc_control as PC, run_record as RR

_REAL_FAST_OPEN = PC._fast_open                                                                          # imported before the test fence replaces it

WIN = "Apple Music"
SCREEN = [{"window": WIN, "control": "window", "name": "Apple Music", "path": "", "x": 0, "y": 0, "action": ""},
          {"window": WIN, "control": "button", "name": "Home", "path": "", "x": 10, "y": 10, "action": "click"},
          {"window": WIN, "control": "button", "name": "Play", "path": "", "x": 20, "y": 20, "action": "click"}]


def _routine(tmp_path, monkeypatch):
    monkeypatch.setattr(RR, "STATE", tmp_path)
    sig = PC.ui_signature(SCREEN, WIN)
    steps = [{"tool": "Click", "args": {"button": "left", "clicks": 1}, "target": {"name": "Home", "control": "button", "window": WIN, "path": ""}},
             {"tool": "Click", "args": {"button": "left", "clicks": 1}, "target": {"name": "Play", "control": "button", "window": WIN, "path": ""}}]
    row = PC.save_ui_routine("do:apple music:play my adhd playlist", "Apple Music: play my adhd playlist", WIN, steps, sig)
    with PC._db() as db:
        return dict(db.execute("SELECT * FROM pc_routines WHERE id=?", (row["id"],)).fetchone())


def test_a_replay_opens_the_app_first_when_it_is_closed_and_keeps_every_step(tmp_path, monkeypatch):
    routine = _routine(tmp_path, monkeypatch)
    opened = []
    state = {"open": False}

    async def snapshot(app=""):
        return [dict(e) for e in SCREEN] if state["open"] else []

    async def launch(app, request, then=""):
        opened.append(app)
        state["open"] = True
        return {"ok": True, "say": "opened"}
    calls = []

    async def call_tool(name, tool, args, timeout=90):
        calls.append((tool, args.get("loc")))
        return {"text": []}

    async def effect(window, before):
        return {"known": True, "changed": True, "why": ""}
    monkeypatch.setattr(PC, "_snapshot", snapshot)
    monkeypatch.setattr(PC, "launch_app", launch)
    monkeypatch.setattr(PC.MCP, "call_tool", call_tool)
    monkeypatch.setattr(PC, "effect_of", effect)
    _real_sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda s: _real_sleep(0))
    res = asyncio.run(PC.replay_ui_routine(routine, "test"))
    assert opened == ["Apple Music"] and res["ok"] and res["rid"] and "ms" in res
    assert calls == [("Click", [10, 10]), ("Click", [20, 20])]
    row = json.loads((tmp_path / "data" / "runs" / res["rid"] / "run.json").read_text(encoding="utf-8"))
    assert [t["do"] for t in row["trace"]] == ["open", "click", "click"] and row["kind"] == "replay" and row["routine"] == routine["id"]
    assert RR.latest_for(routine["id"])["id"] == res["rid"]                                            # what the routines panel shows


def test_an_app_that_cannot_be_opened_stops_the_replay_and_says_so(tmp_path, monkeypatch):
    routine = _routine(tmp_path, monkeypatch)

    async def snapshot(app=""):
        return []

    async def launch(app, request, then=""):
        return {"ok": False, "say": "no such app"}
    monkeypatch.setattr(PC, "_snapshot", snapshot)
    monkeypatch.setattr(PC, "launch_app", launch)
    _real_sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda s: _real_sleep(0))
    res = asyncio.run(PC.replay_ui_routine(routine, "test"))
    assert res["ok"] is False and "could not open" in res["say"]
    row = json.loads((tmp_path / "data" / "runs" / res["rid"] / "run.json").read_text(encoding="utf-8"))
    assert row["trace"][0]["do"] == "open" and row["trace"][0].get("error")


def test_stop_ends_a_replay_before_the_next_step(tmp_path, monkeypatch):
    routine = _routine(tmp_path, monkeypatch)
    calls = []

    async def snapshot(app=""):
        return [dict(e) for e in SCREEN]

    async def call_tool(name, tool, args, timeout=90):
        calls.append(tool)
        PC.stop_all()                                                                                   # the STOP button, pressed during the first step
        return {"text": []}
    monkeypatch.setattr(PC, "_snapshot", snapshot)
    monkeypatch.setattr(PC.MCP, "call_tool", call_tool)
    res = asyncio.run(PC.replay_ui_routine(routine, "test"))
    assert res["route"] == "stopped" and len(calls) == 1


def test_the_stop_and_last_run_endpoints(tmp_path, monkeypatch):
    routine = _routine(tmp_path, monkeypatch)
    rec = RR.Recorder("replay", "play", "apple music", routine=routine["id"])
    asyncio.run(rec.step("click", "Home", 800))
    rid = rec.finish(True, "Ran it.")
    app = web.Application()
    app.add_routes(PC.routes)

    async def go():
        async with TestClient(TestServer(app)) as c:
            g0 = PC.stop_gen()
            j = await (await c.post("/api/pc/stop")).json()
            assert j["ok"] and PC.stop_gen() == g0 + 1
            last = await (await c.get(f"/api/pc/routines/{routine['id']}/last-run")).json()
            assert last["run"]["id"] == rid and last["run"]["trace"][0]["control"] == "Home"
            none = await (await c.get("/api/pc/routines/nothing/last-run")).json()
            assert none["run"] is None
    asyncio.run(go())


def test_a_replay_in_shadow_mode_leaves_a_demonstration(tmp_path, monkeypatch):
    routine = _routine(tmp_path, monkeypatch)
    seen = []
    from hub.yard import shadow as SH
    monkeypatch.setattr(SH, "enabled", lambda: True)
    monkeypatch.setattr(SH, "note", lambda goal, app, prompt, act, step: seen.append((goal, act["do"], act["control"]["id"], "Home" in prompt)))
    raw = [{"control": "window", "name": "Apple Music", "window": WIN, "x": 0, "y": 0, "clickable": False},
           {"control": "button", "name": "Home", "window": WIN, "x": 10, "y": 10, "clickable": True},
           {"control": "button", "name": "Play", "window": WIN, "x": 20, "y": 20, "clickable": True}]

    async def snapshot(app=""):
        PC._LAST_RAW["nodes"] = raw
        return [dict(e) for e in SCREEN]

    async def call_tool(name, tool, args, timeout=90):
        return {"text": []}

    async def effect(window, before):
        return {"known": True, "changed": True, "why": ""}
    monkeypatch.setattr(PC, "_snapshot", snapshot)
    monkeypatch.setattr(PC.MCP, "call_tool", call_tool)
    monkeypatch.setattr(PC, "effect_of", effect)
    asyncio.run(PC.replay_ui_routine(routine, "test"))
    assert [s[1] for s in seen] == ["click", "click"] and all(s[3] for s in seen)                    # each step: the screen it saw and the control it pressed


def _launch_routine(tmp_path, monkeypatch, status="trusted"):
    monkeypatch.setattr(RR, "STATE", tmp_path)
    with PC._db() as db:
        db.execute("INSERT INTO pc_routines (id,intent,title,tool,kind,args_json,signature_json,status,successes,failures,created,updated) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                   ("l1", "open:apple music", "Open Apple Music", "App", "mcp", json.dumps({"mode": "launch", "name": "Apple Music"}), json.dumps({"kind": "start_menu_app", "name": "Apple Music"}), status, 20, 0, 1.0, 1.0))
        return dict(db.execute("SELECT * FROM pc_routines WHERE id='l1'").fetchone())


def test_replaying_a_launch_routine_opens_the_app_checks_its_window_and_keeps_the_step(tmp_path, monkeypatch):
    """The trusted routine 'Open Apple Music' answered REPLAY with 'launches go through TALK': a trusted routine that did nothing."""
    routine = _launch_routine(tmp_path, monkeypatch)
    opened, windows = [], iter([False, False, True])

    async def launch(app, request, then=""):
        opened.append(app)
        return {"ok": True, "say": "Opened Apple Music."}

    async def window_for(name):
        return next(windows)
    _real_sleep = asyncio.sleep
    monkeypatch.setattr(PC, "launch_app", launch)
    monkeypatch.setattr(PC, "_window_for", window_for)
    monkeypatch.setattr(asyncio, "sleep", lambda s: _real_sleep(0))
    res = asyncio.run(PC.run_routine("l1"))
    assert opened == ["Apple Music"] and res["ok"] and res["rid"]
    row = json.loads((tmp_path / "data" / "runs" / res["rid"] / "run.json").read_text(encoding="utf-8"))
    assert [t["do"] for t in row["trace"]] == ["open"] and row["ok"]


def test_a_launch_that_never_shows_a_window_is_a_failed_replay_not_a_silent_one(tmp_path, monkeypatch):
    routine = _launch_routine(tmp_path, monkeypatch)

    async def launch(app, request, then=""):
        return {"ok": False, "say": "Launching Apple Music was sent, but no window came up."}
    monkeypatch.setattr(PC, "launch_app", launch)
    res = asyncio.run(PC.run_routine("l1"))
    assert res["ok"] is False and "no window came up" in res["say"]
    row = json.loads((tmp_path / "data" / "runs" / res["rid"] / "run.json").read_text(encoding="utf-8"))
    assert row["ok"] is False and row["trace"][0].get("error")


def test_a_launch_replay_says_the_exact_command_and_where_the_name_came_from_and_does_not_wait_twice(tmp_path, monkeypatch):
    routine = _launch_routine(tmp_path, monkeypatch)
    checks = []

    async def launch(app, request, then=""):
        return {"ok": True, "say": "Opened Apple Music."}

    async def window_for(name):
        checks.append(name)                                                                              # launch_app has checked the window already: nothing here may repeat it
        return True
    monkeypatch.setattr(PC, "launch_app", launch)
    monkeypatch.setattr(PC, "_window_for", window_for)
    res = asyncio.run(PC.run_routine("l1"))
    assert checks == [] and res["ok"] and "Took" in res["say"]
    if os.name == "nt":
        assert 'windows.App {"mode": "launch", "name": "Apple Music"}' in res["command"]["text"] and "Start-menu entry" in res["command"]["source"]
    else:                                                                                               # a Mac says how it opens the app instead
        assert '"name": "Apple Music"' in res["command"]["text"] and "Applications" in res["command"]["text"]
    row = json.loads((tmp_path / "data" / "runs" / res["rid"] / "run.json").read_text(encoding="utf-8"))
    assert ("windows.App" if os.name == "nt" else "Apple Music") in row["trace"][0]["why"]                                                       # the viewer shows it beside the step


def test_a_stop_during_a_launch_is_recorded_as_stopped_not_as_worked(tmp_path, monkeypatch):
    """23:17 on 11 Nov: STOP was pressed during an Apple Music launch and the record said it worked."""
    routine = _launch_routine(tmp_path, monkeypatch)

    async def launch(app, request, then=""):
        PC.stop_all()
        return {"ok": True, "say": "Opened Apple Music."}
    monkeypatch.setattr(PC, "launch_app", launch)
    res = asyncio.run(PC.run_routine("l1"))
    assert res["route"] == "stopped" and res["ok"] is False and "not a result" in res["say"]
    row = json.loads((tmp_path / "data" / "runs" / res["rid"] / "run.json").read_text(encoding="utf-8"))
    assert row["ok"] is False


def test_a_launch_routine_lists_its_one_step_with_the_command_it_runs(tmp_path, monkeypatch):
    _launch_routine(tmp_path, monkeypatch)
    app = web.Application()
    app.add_routes(PC.routes)

    async def go():
        async with TestClient(TestServer(app)) as c:
            j = await (await c.get("/api/pc/routines/l1/steps")).json()
            s = j["steps"][0]
            assert len(j["steps"]) == 1 and s["target"]["name"] == "Apple Music" and s["fixed"] and (("Start-menu" in s["source"] and "windows.App" in s["command"]) if os.name == "nt" else "Applications" in s["command"])
    asyncio.run(go())


def test_a_routine_goes_on_when_the_app_shows_another_page_but_its_first_control_is_there(tmp_path, monkeypatch):
    routine = _routine(tmp_path, monkeypatch)
    other = [dict(e) for e in SCREEN] + [{"window": WIN, "control": "tab", "name": "Radio", "path": "", "x": 30, "y": 30, "action": "click"}]    # another page: one more tab than when recorded
    calls = []

    async def snapshot(app=""):
        return [dict(e) for e in other]

    async def call_tool(name, tool, args, timeout=90):
        calls.append(args.get("loc"))
        return {"text": []}

    async def effect(window, before):
        return {"known": True, "changed": True, "why": ""}
    monkeypatch.setattr(PC, "_snapshot", snapshot)
    monkeypatch.setattr(PC.MCP, "call_tool", call_tool)
    monkeypatch.setattr(PC, "effect_of", effect)
    res = asyncio.run(PC.replay_ui_routine(routine, "test"))
    assert res["ok"] and calls == [[10, 10], [20, 20]]


def test_a_routine_whose_first_control_is_missing_presses_nothing_and_names_what_it_looked_for(tmp_path, monkeypatch):
    routine = _routine(tmp_path, monkeypatch)
    calls = []

    async def snapshot(app=""):
        return [{"window": WIN, "control": "button", "name": "Sign in", "path": "", "x": 1, "y": 1, "action": "click"}]

    async def call_tool(name, tool, args, timeout=90):
        calls.append(tool)
        return {"text": []}
    monkeypatch.setattr(PC, "_snapshot", snapshot)
    monkeypatch.setattr(PC.MCP, "call_tool", call_tool)
    res = asyncio.run(PC.replay_ui_routine(routine, "test"))
    assert res["ok"] is False and "Home" in res["say"] and "did not press anything" in res["say"] and calls == []


def test_a_trusted_routine_that_fails_two_replays_in_a_row_is_no_longer_listed_as_trusted(tmp_path, monkeypatch):
    _launch_routine(tmp_path, monkeypatch)

    async def failing(rid, request="manual run"):
        return {"ok": False, "route": "routine", "say": "No window came up."}
    monkeypatch.setattr(PC, "run_routine", failing)
    app = web.Application()
    app.add_routes(PC.routes)

    async def go():
        async with TestClient(TestServer(app)) as c:
            first = await (await c.post("/api/pc/routines/l1/run?test=1")).json()
            assert not first.get("demoted")
            rows = (await (await c.get("/api/pc/routines")).json())["routines"]
            assert rows[0]["status"] == "trusted" and rows[0]["replay_failures"] == 1               # still trusted, and the list says its last replay failed
            second = await (await c.post("/api/pc/routines/l1/run?test=1")).json()
            assert second["demoted"] is True and "no longer trusted" in second["say"]
            rows = (await (await c.get("/api/pc/routines")).json())["routines"]
            assert rows[0]["status"] == "candidate"
    asyncio.run(go())


def test_a_window_is_the_apps_when_its_program_or_title_is_the_apps_name_not_when_a_title_merely_mentions_it():
    w = lambda title, exe: {"title": title, "exe": exe}
    assert PC._is_window_of(w("Apple Music", "AppleMusic.exe"), "Apple Music")
    assert PC._is_window_of(w("Untitled - Notepad", "notepad.exe"), "Notepad")
    assert PC._is_window_of(w("Document - Notepad", "x.exe"), "Notepad")
    assert not PC._is_window_of(w("notes.md - Visual Studio Code mentions notepad", "Code.exe"), "Notepad")
    assert not PC._is_window_of(w("YouTube - Apple Music review", "msedge.exe"), "Apple Music")


def test_opening_an_app_brings_an_open_window_forward_and_otherwise_starts_it_by_its_start_menu_id(monkeypatch):
    from hub.features import window_mirror as WM
    state = {"open": False, "started": [], "focused": []}
    monkeypatch.setattr(WM, "list_windows", lambda: [{"id": 7, "title": "Apple Music", "exe": "AppleMusic.exe"}] if state["open"] else [{"id": 1, "title": "Inbox", "exe": "mail.exe"}])
    monkeypatch.setattr(WM, "focus", lambda hwnd: state["focused"].append(hwnd) or True)
    monkeypatch.setattr(PC, "_start_id", lambda name: "AppleInc.AppleMusicWin_x!App")
    _real_sleep = asyncio.sleep

    def start(uri):
        state["started"].append(uri)
        state["open"] = True                                                                                 # the app's window comes up
    monkeypatch.setattr(PC.os, "startfile", start, raising=False)
    monkeypatch.setattr(asyncio, "sleep", lambda s: _real_sleep(0))
    got = asyncio.run(_REAL_FAST_OPEN("Apple Music"))
    assert state["started"] == ["shell:AppsFolder\\AppleInc.AppleMusicWin_x!App"] and got["id"] and "came up" in got["how"] and state["focused"] == [7]
    again = asyncio.run(_REAL_FAST_OPEN("Apple Music"))                                                         # already open: no second start, instant
    assert state["started"] == ["shell:AppsFolder\\AppleInc.AppleMusicWin_x!App"] and "already open" in again["how"] and again["ms"] < 1000


def test_an_app_whose_start_menu_id_is_unknown_falls_back_to_the_old_way(monkeypatch):
    from hub.features import window_mirror as WM
    monkeypatch.setattr(WM, "list_windows", lambda: [])
    monkeypatch.setattr(PC, "_start_id", lambda name: "")
    assert asyncio.run(_REAL_FAST_OPEN("Nothing Installed")) is None


def test_launch_app_uses_the_fast_way_when_it_has_one_and_says_how_it_did_it(monkeypatch):
    async def fast(name):
        return {"how": "its window was already open: brought it forward", "ms": 40, "id": ""}
    asked = []

    async def call_tool(*a, **k):
        asked.append(a)
        return {"text": []}
    monkeypatch.setattr(PC, "_fast_open", fast)
    monkeypatch.setattr(PC.MCP, "call_tool", call_tool)
    monkeypatch.setattr(PC, "_routine", lambda intent: {"id": "x", "args_json": json.dumps({"mode": "launch", "name": "Apple Music"}), "status": "candidate", "successes": 3, "tool": "App"})
    monkeypatch.setattr(PC, "_remember_launch", lambda key, ok: {"id": "x", "status": "candidate", "successes": 4})
    monkeypatch.setattr(PC, "_record_run", lambda *a, **k: None)
    got = asyncio.run(PC.launch_app("apple music", "open apple music"))
    assert got["ok"] and "already open" in got["how"] and asked == []                                          # the slow Windows tool was never asked


_REAL_BRING_FORWARD = PC._bring_forward


def _tree_text(window):
    return {"text": [f"Focused Window: {window}"]}


def test_a_read_with_nothing_from_the_app_is_retried_after_bringing_it_forward_again(monkeypatch):
    calls = {"forward": 0, "snap": 0}
    good = [{"window": "Apple Music", "control": "button", "name": "Home", "x": 1, "y": 1, "clickable": True}]

    async def forward(app):
        calls["forward"] += 1
        return {"app": app, "window": "Apple Music", "minimised": False, "foreground": True, "locked": False}

    async def call_tool(name, tool, args, timeout=90):
        if tool == "Snapshot":
            calls["snap"] += 1
        return {"text": []}
    monkeypatch.setattr(PC, "_bring_forward", forward)
    monkeypatch.setattr(PC.MCP, "call_tool", call_tool)
    monkeypatch.setattr(PC, "snapshot_text", lambda r: "")
    monkeypatch.setattr(PC, "parse_tree", lambda text: good if calls["snap"] >= 3 else [])               # the app's controls only turn up on the third read
    _real_sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda s: _real_sleep(0))
    nodes = asyncio.run(PC._raw_tree("Apple Music"))
    assert nodes == good and calls["snap"] == 3 and calls["forward"] == 3 and PC._READ_DIAG["app_nodes"] == 1


def test_a_failed_read_says_what_was_measured_not_just_that_it_was_empty(monkeypatch):
    def diag(**kw):
        PC._READ_DIAG.clear()
        PC._READ_DIAG.update({"app": "Apple Music", "window": "Apple Music", "minimised": False, "foreground": True, "locked": False, "nodes": 0, **kw})
        return PC.read_problem("Apple Music")
    assert "locked" in diag(locked=True) and "Unlock" in diag(locked=True)
    assert "cannot see an open Apple Music window" in diag(window=None)
    assert "minimised" in diag(minimised=True)
    assert "would not let me bring" in diag(foreground=False)
    assert "in front, but Windows gave back no controls" in diag()
    PC._READ_DIAG.clear()
    assert PC.read_problem("Apple Music") == ""                                                              # nothing measured, nothing claimed


def test_the_replay_names_the_measured_reason_when_it_could_read_nothing(tmp_path, monkeypatch):
    routine = _routine(tmp_path, monkeypatch)

    async def snapshot(app=""):
        PC._READ_DIAG.clear()
        PC._READ_DIAG.update({"app": "Apple Music", "window": "Apple Music", "minimised": False, "foreground": False, "locked": False, "nodes": 0})
        return []

    async def launch(app, request, then=""):
        return {"ok": True, "say": "opened"}
    _real_sleep = asyncio.sleep
    monkeypatch.setattr(PC, "_snapshot", snapshot)
    monkeypatch.setattr(PC, "launch_app", launch)
    monkeypatch.setattr(asyncio, "sleep", lambda s: _real_sleep(0))
    res = asyncio.run(PC.replay_ui_routine(routine, "test"))
    assert res["ok"] is False and "would not let me bring" in res["say"] and "did not press anything" in res["say"]


def test_attempt_again_follows_smiths_pipeline_it_opens_the_app_then_does_the_task_fresh_without_replaying_the_old_recording(tmp_path, monkeypatch):
    """11 Nov: ATTEMPT AGAIN called the desktop agent directly, so with the app closed it said it could not read the window. It now says the sentence again to the same pipeline."""
    routine = _routine(tmp_path, monkeypatch)
    seen = {}

    async def launch(app, request, then="", fresh=False):
        seen.update(app=app, request=request, then=then, fresh=fresh)
        return {"ok": True, "say": "Opened Apple Music. Done.", "how": "started it by its Start-menu id", "open_ms": 2100, "tries": [{"rid": "abc123", "model": "m"}]}
    monkeypatch.setattr(PC, "launch_app", launch)
    RR.write("abc123", "play my adhd playlist", "apple music", "m", {"ok": True, "trace": [], "steps": []}, 1000)
    app = web.Application()
    app.add_routes(PC.routes)

    async def go():
        async with TestClient(TestServer(app)) as c:
            j = await (await c.post(f"/api/pc/routines/{routine['id']}/reattempt")).json()
            assert j["ok"] and j["rid"] == "abc123" and j["sentence"] == "open Apple Music and play my adhd playlist" and "Start-menu" in j["how"]
            last = await (await c.get(f"/api/pc/routines/{routine['id']}/last-run")).json()
            assert last["run"]["opened"]["ms"] == 2100 and last["run"]["sentence"].startswith("open Apple Music")
    asyncio.run(go())
    assert seen == {"app": "Apple Music", "request": "open Apple Music and play my adhd playlist", "then": "play my adhd playlist", "fresh": True}


def test_fresh_means_the_taught_routine_is_not_replayed(monkeypatch):
    replayed = []

    async def replay(routine, request, **kw):
        replayed.append(routine["id"])
        return {"ok": False, "route": "routine", "say": "ran"}
    monkeypatch.setattr(PC, "routine_for_do", lambda app, then: {"id": "t", "tool": "ui", "status": "candidate"})
    monkeypatch.setattr(PC, "_steps", lambda rid: [{"ordinal": 0}])
    monkeypatch.setattr(PC, "replay_ui_routine", replay)
    monkeypatch.setattr(PC, "_open_ended_play", lambda then, app="": False)

    async def snap():
        return None
    monkeypatch.setattr(PC, "_snap", snap)
    ran = []

    async def agent(then, app, **kw):
        ran.append(then)
        return {"ok": True, "say": "Done.", "tries": [{"model": "m", "trace": []}]}
    from hub.features import desktop_agent as DA
    monkeypatch.setattr(DA, "run", agent)
    monkeypatch.setattr(PC, "_learn", lambda *a, **k: None)

    async def evidence(*a, **k):
        return None
    monkeypatch.setattr(PC, "_evidence", evidence)
    monkeypatch.setattr(PC, "_record_run", lambda *a, **k: None)
    asyncio.run(PC.after("apple music", "play something", "q", fresh=True))
    assert replayed == [] and ran == ["play something"]
    asyncio.run(PC.after("apple music", "play something", "q"))
    assert replayed == ["t"]
