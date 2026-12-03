"""L5, the improver (R10): notice a failure, reproduce it, propose a fix, and let you decide. It changes nothing on its own.

    1  notice     PC tasks that failed, that the Hub was not sure of (confidence under one half), or that you marked WRONG in TEACH,
                  grouped by app and request so one recurring problem is one line (evidence.jsonl, kept while shadow mode is on)
    2  reproduce  the screens the live agent saw on those tasks (memory_steps.jsonl, "Keep what the live agent saw") are given again,
                  in the yard, to the trained policy and to the rule of thumb: what would each press, against what the agent pressed?
                  Nothing is pressed on the PC; the screens are the recorded lists of controls.
    3  propose    ASK THE DOCTOR starts the Doctor (the support mission) with a brief: the failure, its markers, the reproduction. The
                  Doctor works in a private copy and proposes a change; you read the diff and APPLY or DISCARD it, as with any mission.
    4  score      when a proposal is applied, the same request is tried again and its result lands in this list like any other.

The improver is not a learner: it is the loop that brings failures to a person and to the Doctor with the evidence attached.
"""
from __future__ import annotations

import asyncio
import json
import re
import time

from aiohttp import web

from ..config import logger
from ..runtime import STATE

routes = web.RouteTableDef()
EVIDENCE = STATE / "data" / "yard" / "evidence.jsonl"
LABELS = STATE / "data" / "yard" / "evidence_labels.json"


def _jsonl(path) -> "list[dict]":
    try:
        return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]
    except (OSError, ValueError):
        return []


def _key(app: str, goal: str) -> str:
    words = sorted(set(re.findall(r"[a-z0-9']+", (goal or "").casefold())) - {"the", "a", "an", "my", "please", "to", "in", "on"})
    return (app or "").casefold() + "|" + " ".join(words)


def failures(limit: int = 30) -> "list[dict]":
    """Recurring problems, worst first: [{key, app, goal, count, tries, last, why, ids, wrong_by_you}]."""
    try:
        labels = json.loads(LABELS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        labels = {}
    groups: "dict[str, dict]" = {}
    tries: "dict[str, int]" = {}
    for r in _jsonl(EVIDENCE):
        k = _key(r.get("app", ""), r.get("goal", ""))
        tries[k] = tries.get(k, 0) + 1
        you = (labels.get(r.get("id")) or {}).get("grade")
        bad = (not r.get("ok")) or float(r.get("confidence") or 0) < 0.5 or you == "wrong"
        if not bad or you == "right":
            continue
        g = groups.setdefault(k, {"key": k, "app": r.get("app", ""), "goal": r.get("goal", ""), "count": 0, "last": 0, "why": {}, "ids": [], "wrong_by_you": 0, "ways": {}})
        g["count"] += 1
        g["last"] = max(g["last"], float(r.get("at") or 0))
        g["ids"].append(r.get("id"))
        g["wrong_by_you"] += you == "wrong"
        g["ways"][r.get("way", "?")] = g["ways"].get(r.get("way", "?"), 0) + 1
        for w in r.get("why") or []:
            g["why"][w] = g["why"].get(w, 0) + 1
    out = []
    for k, g in groups.items():
        g["tries"] = tries.get(k, g["count"])
        g["why"] = [w for w, _ in sorted(g["why"].items(), key=lambda kv: -kv[1])][:5]
        g["ids"] = g["ids"][-5:]
        out.append(g)
    out.sort(key=lambda g: (-g["wrong_by_you"], -g["count"], -g["last"]))
    return out[:limit]


def reproduce(key: str, limit: int = 12) -> dict:
    """The recorded screens of this problem, given to the trained policy and the rule of thumb. Pure reading; nothing is pressed."""
    from . import memory as MEM
    rows = [r for r in _jsonl(MEM.MEMORY_STEPS) if _key(r.get("app", ""), r.get("goal", "")) == key][-limit:]
    if not rows:
        return {"ok": False, "why": "No recorded screens for this request. They are kept while shadow mode and \"Keep what the live agent saw\" are on; the next try will be recorded."}
    from . import learner as L
    from . import shadow as SH
    lr = SH._learner()
    loop = asyncio.new_event_loop()
    steps = []
    try:
        for r in rows:
            o = L.parse(r.get("prompt", ""))
            names = {c["id"]: c for c in o["controls"]}

            def say(a: dict) -> str:
                c = names.get(a.get("id"))
                return f"{a.get('do')} “{c['name'][:50]}”" if c else str(a.get("do") or "?")
            rule = json.loads(loop.run_until_complete(L.greedy_policy("", r.get("prompt", ""))) or "{}")
            row = {"step": r.get("step"), "controls": len(o["controls"]), "agent": say(r.get("live") or {}), "rule": say(rule)}
            if lr is not None:
                acts, X = L.candidates(o, lr.letters)
                row["policy"] = say(acts[int(lr.actor.forward(X)[0].argmax())])
            steps.append(row)
    finally:
        loop.close()
    return {"ok": True, "steps": steps, "policy": lr is not None,
            "note": "" if lr is not None else "No trained policy yet (a yard session saves one): only the rule of thumb was asked."}


def brief(g: dict, rep: "dict | None") -> str:
    lines = [f"A PC task keeps going wrong in Agent Hub. Find the cause in the Hub's code and propose the smallest fix. Do not change anything outside the Hub's folder.",
             "", f"Request: “{g['goal']}” in {g['app']}.", f"Went wrong {g['count']} of {g['tries']} times" + (f"; you marked it wrong {g['wrong_by_you']} times." if g['wrong_by_you'] else "."),
             "How it was done: " + ", ".join(f"{k} ({v})" for k, v in g["ways"].items()) + ".",
             "Evidence markers: " + ("; ".join(g["why"]) or "none recorded") + "."]
    if rep and rep.get("ok"):
        lines += ["", "Reproduced on the recorded screens (what each would press, step by step):"]
        lines += [f"  step {s['step']}: agent {s['agent']} | rule of thumb {s['rule']}" + (f" | trained policy {s['policy']}" if s.get("policy") else "") for s in rep["steps"]]
    lines += ["", "Relevant code: hub/features/desktop_agent.py (the step loop and what it is shown), hub/features/pc_control.py (routines, replay, checks),",
              "hub/yard/evidence.py (the markers). Explain the cause first, then the change, then how to check it."]
    return "\n".join(lines)


@routes.get("/api/yard/improver")
async def api_list(request: web.Request) -> web.Response:
    return web.json_response({"failures": await asyncio.to_thread(failures)})


@routes.post("/api/yard/improver/reproduce")
async def api_reproduce(request: web.Request) -> web.Response:
    key = str((await request.json()).get("key") or "")
    try:
        return web.json_response(await asyncio.to_thread(reproduce, key))
    except ModuleNotFoundError:
        return web.json_response({"ok": False, "why": "The learning tools are needed (Settings > PC control & learning > INSTALL)."})


@routes.post("/api/yard/improver/doctor")
async def api_doctor(request: web.Request) -> web.Response:
    """Start the Doctor on one problem. It proposes a change in a private copy; you APPLY or DISCARD it on the mission page."""
    key = str((await request.json()).get("key") or "")
    g = next((x for x in await asyncio.to_thread(failures, 200) if x["key"] == key), None)
    if not g:
        raise web.HTTPNotFound(text="no such problem")
    try:
        rep = await asyncio.to_thread(reproduce, key)
    except Exception:  # noqa: BLE001
        rep = None
    from ..features import support as SUP
    try:
        m = await SUP.start(brief(g, rep), SUP.default_runtime(), None, False)
    except Exception as exc:  # noqa: BLE001 - signed out, or no engine: say so, the brief is still shown
        logger.info("improver: doctor not started: %s", exc)
        return web.json_response({"ok": False, "why": str(exc)[:300], "brief": brief(g, rep)})
    return web.json_response({"ok": True, "mission": m["id"], "brief": brief(g, rep), "at": time.time()})
