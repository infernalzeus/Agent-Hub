"""Shadow mode: what the learned policy would have pressed, written beside what the live agent did. It only records.

The live desktop agent asks a language model what to press. After it has the answer, `note` asks the yard's trained policy the same question
about the same screen and writes both choices down. Nothing here can change an answer, slow a task by more than a millisecond or raise: a
missing policy, a missing numpy or any error means no line is written and the task goes on exactly as before.

What the lines are for: before the learned policy is allowed to decide anything on a real app, it has to show on real screens that it
would have chosen as well as the model, and where it would have chosen differently. `summary()` is what the PRACTICE page shows.
Switch off with HUB_YARD_SHADOW=0.
"""
from __future__ import annotations

import json
import os
import time

from ..config import logger
from ..runtime import STATE

DIR = STATE / "data" / "yard"
POLICY = DIR / "policy.json"
LOG = DIR / "shadow.jsonl"
MAX_BYTES = 2_000_000
SUPPORT = DIR / "support.npy"
_CACHE: dict = {"mtime": None, "learner": None, "support_mtime": None, "support": None}


def enabled() -> bool:
    if os.environ.get("HUB_YARD_SHADOW", "1") == "0":
        return False
    from . import settings as YS
    return YS.flag("shadow")


def _learner():
    try:
        mtime = POLICY.stat().st_mtime
    except OSError:
        return None
    if _CACHE["mtime"] != mtime:
        from . import learner as L                   # numpy is imported here, and only when a trained policy exists
        lr = L.Learner()
        lr.actor = L.Actor.load(json.loads(POLICY.read_text(encoding="utf-8"))["linear"])
        _CACHE.update(mtime=mtime, learner=lr)
    return _CACHE["learner"]


def _support():
    """The support check fitted on what the learner chose during its last yard session, or None before the first session that saved them."""
    try:
        mtime = SUPPORT.stat().st_mtime
    except OSError:
        return None
    if _CACHE["support_mtime"] != mtime:
        import numpy as np
        from .conservative import Support
        _CACHE.update(support_mtime=mtime, support=Support().fit(np.load(SUPPORT)))
    return _CACHE["support"]


def _rerank(acts: list, X, lr, act: dict, names: dict) -> dict:
    """SayCan, recorded only: the language model's choice re-ranked by the learner's view of what can work here, where the learner has seen
    something like this screen. The model gives one choice and how sure it is, so its usefulness score is that confidence for its choice and
    the rest shared among the others. A control the learner has not seen anything like keeps the model's score (the learner's say is ignored)."""
    import numpy as np
    from .conservative import rerank
    sup = _support()
    p = lr.actor.forward(X)[0]
    p = np.asarray(p, dtype=float).ravel()
    live_id, live_do = (act.get("control") or {}).get("id"), act.get("do")
    conf = act.get("confidence")
    conf = float(conf) if isinstance(conf, (int, float)) and 0 < float(conf) <= 1 else 0.7
    keys = [f"{a.get('do')}:{a.get('id', '')}" for a in acts]
    live_key = f"{live_do}:{live_id if live_id is not None else ''}"
    other = (1.0 - conf) / max(1, len(keys) - 1)
    model = {k: (conf if k == live_key else other) for k in keys}
    afford = {k: float(p[i]) / float(p.max() or 1.0) for i, k in enumerate(keys)}
    covered = {k: bool(sup.covered(X[i])) for i, k in enumerate(keys)} if sup is not None else {k: False for k in keys}
    pick, _scores = rerank(model, afford, covered)
    a = acts[keys.index(pick)]
    return {**_label(a, names), "changed": pick != live_key, "covered": covered.get(live_key, False), "support": sup is not None}


def _append(row: dict) -> None:
    DIR.mkdir(parents=True, exist_ok=True)
    if LOG.exists() and LOG.stat().st_size > MAX_BYTES:
        os.replace(LOG, LOG.with_suffix(".jsonl.1"))
    with LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def _memory(row: dict) -> None:
    from .memory import MEMORY_STEPS
    MEMORY_STEPS.parent.mkdir(parents=True, exist_ok=True)
    if MEMORY_STEPS.exists() and MEMORY_STEPS.stat().st_size > 4_000_000:
        os.replace(MEMORY_STEPS, MEMORY_STEPS.with_suffix(".jsonl.1"))
    with MEMORY_STEPS.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def _label(act: dict, names: dict) -> dict:
    c = names.get(act.get("id"))
    return {"do": act.get("do"), "role": c["role"], "name": c["name"][:60]} if act.get("do") in ("click", "type") and c else {"do": act.get("do")}


def note(goal: str, app: str, prompt: str, act: dict, step: int) -> None:
    """One line: the live agent's choice at this step and the one the trained policy would have made. Never raises."""
    if not enabled():
        return
    try:
        from . import knobs as K
        if K.get("memory_prompts"):                           # the live step's controls list, for a later session to learn from approved tasks (memory.live_dataset)
            _memory({"at": round(time.time(), 1), "goal": goal[:80], "app": app[:40], "step": step, "prompt": prompt[:6000],
                     "live": {"do": act.get("do"), "id": (act.get("control") or {}).get("id")}})
        lr = _learner()
        if lr is None:
            return
        from . import learner as L
        o = L.parse(prompt)
        acts, X = L.candidates(o, lr.letters)
        would = acts[int(lr.actor.forward(X)[0].argmax())]
        names = {c["id"]: c for c in o["controls"]}
        live_id = (act.get("control") or {}).get("id")
        live = {"do": act.get("do")} if live_id is None else {**_label({"do": act["do"], "id": live_id}, names)}
        agree = live.get("do") == would.get("do") and (live_id is None or live_id == would.get("id"))
        row = {"kind": "step", "at": round(time.time(), 1), "goal": goal[:80], "app": app[:40], "step": step, "live": live, "would": _label(would, names), "agree": bool(agree)}
        try:
            row["rerank"] = _rerank(acts, X, lr, act, names)
        except Exception as exc:  # noqa: BLE001
            logger.info("yard shadow: no re-rank: %s", exc)
        _append(row)
    except Exception as exc:  # noqa: BLE001 - watching must never get in the way of doing
        logger.info("yard shadow: could not note a step: %s", exc)


def note_result(goal: str, app: str, ok: bool, steps: int) -> None:
    if not enabled() or not POLICY.exists():
        return
    try:
        _append({"kind": "result", "at": round(time.time(), 1), "goal": goal[:80], "app": app[:40], "ok": bool(ok), "steps": steps})
    except Exception as exc:  # noqa: BLE001
        logger.info("yard shadow: could not note a result: %s", exc)


def summary(last: int = 12) -> dict:
    try:
        rows = [json.loads(l) for l in LOG.read_text(encoding="utf-8").splitlines() if l.strip()]
    except (OSError, ValueError):
        rows = []
    steps = [r for r in rows if r.get("kind") == "step"]
    rr = [r["rerank"] for r in steps if isinstance(r.get("rerank"), dict)]
    return {"policy": POLICY.exists(), "enabled": enabled(), "steps": len(steps), "agree": sum(1 for r in steps if r.get("agree")),
            "rerank": {"steps": len(rr), "changed": sum(1 for r in rr if r.get("changed")), "covered": sum(1 for r in rr if r.get("covered")), "support": SUPPORT.exists()},
            "tasks": sum(1 for r in rows if r.get("kind") == "result"), "tasks_ok": sum(1 for r in rows if r.get("kind") == "result" and r.get("ok")),
            "last": steps[-last:]}
