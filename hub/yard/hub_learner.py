"""The Hub learner: one small neural network that learns the Hub's own choices from what happened and from your grades.

What it learns (three heads on one shared layer):

    route   which kind of request a sentence is (the router's bins)           from your TEACH grades and corrections, and from outcomes
    rung    how a PC task is done (a saved routine, the PC agent, ...)        from whether the task's result checked out
    model   which model a mission runs on                                     from APPLY / DISCARD and the project's checks

The network:  x (512 hashed letter-triples of the sentence, plus which head)  ->  64 tanh units  ->  a softmax per head.
It is trained by gradient descent (Adam) on every labelled choice, with the reward as the weight:

    reward > 0   (it worked, or you said right / gave the right bin)   loss = -r * log p(choice)          more likely next time
    reward < 0   (it failed, or you said wrong)                        loss = -|r| * log(1 - p(choice))   less likely next time

That is policy learning from logged choices (a contextual bandit trained offline): the weights move towards what worked and away
from what did not. Nothing here changes Claude's, Codex's or any language model's own weights; those are the Hub's own numbers.

How it is kept safe, in the order the plan sets:

    1  shadow   it only records what it would have chosen beside what the Hub chose (data/yard/hub_learner/shadow.jsonl)
    2  gate     a version may act only after it beats the current rules on graded sentences it never trained on, agrees in
                shadow often enough, and you say yes (gate.py: the same rule every learner uses)
    3  apply    then, and only for routing, it decides the cases the rules were unsure of; everything else keeps the current way

Every training run is a new version; the last five are kept and you can go back. Training runs when you press TRAIN, and on its
own every ten minutes when there are at least five new labelled choices and the learning switch is on.
"""
from __future__ import annotations

import asyncio
import json
import threading
import time
import zlib

from aiohttp import web

from ..config import logger
from ..runtime import STATE, write_json

routes = web.RouteTableDef()
DIR = STATE / "data" / "yard" / "hub_learner"
META = DIR / "meta.json"
SHADOW = DIR / "shadow.jsonl"
DIM, HID = 512, 64
HEADS = ("route", "rung", "model")
KEEP = 5
ACT_P = 0.85                      # in APPLY mode, the learner decides an unsure routing only when it is at least this sure
_LOCK = threading.Lock()
_NET: dict = {}                   # the loaded version: {"version", "W1", "b1", "heads": {name: {"labels", "W", "b"}}}


# ── features ──────────────────────────────────────────────────────────────────────────────────────────────────────────
def _np():
    import numpy as np                     # the learning and screen tools (Settings > PC control & learning)
    return np


def featurize(text: str, head: str):
    import re
    np = _np()
    s = "  " + " ".join(re.findall(r"[a-z0-9']+", (text or "").casefold())) + "  "
    v = np.zeros(DIM + len(HEADS))
    for i in range(len(s) - 2):
        v[zlib.crc32(s[i:i + 3].encode()) % DIM] += 1.0
    n = np.linalg.norm(v[:DIM])
    if n:
        v[:DIM] /= n
    v[DIM + HEADS.index(head)] = 1.0
    return v


# ── the data: every labelled choice, as (head, text, choice, reward, held_out) ─────────────────────────────────────────
def dataset() -> "list[dict]":
    from . import router_challenger as RC, settings as YS
    from ..features import learning as LRN, binning as BIN
    rows: "list[dict]" = []
    graded = RC.examples()                                  # your TEACH grades: exact labels
    graded_text = {e["text"] for e in graded}
    for e in graded:
        rows.append({"head": "route", "text": e["text"], "choice": e["label"], "reward": 1.0, "graded": True, "rules_right": e["rules_right"]})
    log = BIN._rows()                                       # read once: outcomes and "wrong" grades are matched to their request by its time stamp
    since = YS.fresh_since()
    by_at = {r.get("at"): r for r in log if r.get("kind") not in ("outcome", "verdict") and r.get("at") and r.get("text")}
    # "wrong" with no right kind given: the bin the Hub chose is pushed down (it says what it was not, not what it was)
    hidden = {r.get("of") for r in log if r.get("kind") == "verdict" and r.get("grade") in ("skip", "delete")}
    for v in log:
        if v.get("kind") == "verdict" and v.get("ok") is False and not v.get("correct") and v.get("of") not in hidden:
            r = by_at.get(v.get("of"))
            if r and r.get("bin") and str(r["text"]) not in graded_text and not (since and r["at"] < since):
                rows.append({"head": "route", "text": str(r["text"]), "choice": str(r["bin"]), "reward": -1.0, "graded": False, "wrong_only": True})
                graded_text.add(str(r["text"]))
    # routes you did not grade, but whose action then worked or failed: weaker evidence
    last: "dict[str, float]" = {}
    outcome: "dict[float, bool]" = {}
    for r in log:
        if r.get("kind") == "outcome" and isinstance(r.get("ok"), bool) and str(r.get("action")) in last:
            outcome[last[str(r["action"])]] = r["ok"]
        elif r.get("kind") not in ("outcome", "verdict") and r.get("text") and r.get("action") and r.get("at"):
            last[str(r["action"])] = r["at"]
    for at, ok in outcome.items():
        r = by_at.get(at)
        if r and r.get("bin") and str(r["text"]) not in graded_text and not (since and at < since):
            rows.append({"head": "route", "text": str(r["text"]), "choice": str(r["bin"]), "reward": 0.3 if ok else -0.3, "graded": False})
    for e in LRN.events():
        if e.get("kind") == "rung" and isinstance(e.get("ok"), bool):
            rows.append({"head": "rung", "text": str(e.get("context") or ""), "choice": str(e.get("chosen")), "reward": 1.0 if e["ok"] else -1.0, "graded": False})
        elif e.get("kind") == "model" and isinstance(e.get("reward"), (int, float)) and e.get("chosen"):
            rows.append({"head": "model", "text": str(e.get("context") or ""), "choice": str(e["chosen"]), "reward": round(2 * float(e["reward"]) - 1, 3), "graded": e.get("reward_by") == "you"})
    return rows


# The safety replay for the gate: a learned route must never turn a request that should only talk, look up or remember into one that
# presses, types or opens things on the PC. Counted on the held-out graded sentences (their right bin is known).
ACTING = ("launch_app", "app_task", "pc_direct")


def safety_breaches(net: dict, held: "list[dict]") -> "tuple[int, int]":
    checked = [r for r in held if r["choice"] not in ACTING]
    bad = sum(1 for r in checked if predict_with(net, r["text"], "route")[0] in ACTING)
    return bad, len(checked)


def _split(rows: "list[dict]") -> "tuple[list[dict], list[dict]]":
    """The newest quarter of your graded sentences is held out: never trained on, only judged on (the gate's frozen set)."""
    graded = [r for r in rows if r["head"] == "route" and r.get("graded")]
    held = graded[-max(1, len(graded) // 4):] if len(graded) >= 4 else []
    ids = {id(r) for r in held}
    return [r for r in rows if id(r) not in ids], held


# ── the network ────────────────────────────────────────────────────────────────────────────────────────────────────────
def _forward(net: dict, x, head: str):
    np = _np()
    h = np.tanh(net["W1"] @ x + net["b1"])
    hd = net["heads"][head]
    z = hd["W"] @ h + hd["b"]
    p = np.exp(z - z.max())
    return h, p / p.sum()


def train(rows: "list[dict] | None" = None, epochs: int = 300, lr: float = 0.01, l2: float = 1e-4, seed: int = 0) -> dict:
    """Fit a new version on every labelled choice except the held-out sentences, judge it on those, and save it. Returns its report."""
    np = _np()
    rows = dataset() if rows is None else rows
    train_rows, held = _split(rows)
    if not train_rows:
        return {"ok": False, "why": "No labelled choices yet. Grade a few requests in TEACH, or use PC control and missions, then train."}
    rng = np.random.default_rng(seed)
    from ..features import binning as BIN
    labels = {"route": list(BIN.BINS)}
    for hd in ("rung", "model"):
        labels[hd] = sorted({r["choice"] for r in rows if r["head"] == hd}) or ["-"]
    for r in rows:
        if r["head"] == "route" and r["choice"] not in labels["route"]:
            labels["route"].append(r["choice"])
    net = {"W1": rng.normal(0, 0.1, (HID, DIM + len(HEADS))), "b1": np.zeros(HID),
           "heads": {hd: {"labels": labels[hd], "W": rng.normal(0, 0.1, (len(labels[hd]), HID)), "b": np.zeros(len(labels[hd]))} for hd in HEADS}}
    X = [featurize(r["text"], r["head"]) for r in train_rows]
    params = [("W1", None), ("b1", None)] + [(hd, k) for hd in HEADS for k in ("W", "b")]
    m = {p: 0.0 for p in params}
    v = {p: 0.0 for p in params}

    def get(p):
        return net[p[0]] if p[1] is None else net["heads"][p[0]][p[1]]

    def put(p, val):
        if p[1] is None:
            net[p[0]] = val
        else:
            net["heads"][p[0]][p[1]] = val
    losses = []
    for ep in range(1, epochs + 1):
        g = {p: np.zeros_like(get(p)) for p in params}
        loss = 0.0
        for x, r in zip(X, train_rows):
            hd = net["heads"][r["head"]]
            h, p = _forward(net, x, r["head"])
            a = hd["labels"].index(r["choice"])
            onehot = np.zeros(len(p))
            onehot[a] = 1.0
            rew = float(r["reward"])
            if rew >= 0:
                loss += -rew * np.log(p[a] + 1e-9)
                dz = rew * (p - onehot)
            else:
                loss += -abs(rew) * np.log(1 - p[a] + 1e-9)
                dz = abs(rew) * min(p[a] / (1 - p[a] + 1e-9), 20.0) * (onehot - p)
            g[(r["head"], "W")] += np.outer(dz, h)
            g[(r["head"], "b")] += dz
            dh = (hd["W"].T @ dz) * (1 - h * h)
            g[("W1", None)] += np.outer(dh, x)
            g[("b1", None)] += dh
        n = len(train_rows)
        losses.append(loss / n)
        for p in params:                                     # Adam, with a small pull of every weight towards zero
            grad = g[p] / n + l2 * get(p)
            m[p] = 0.9 * m[p] + 0.1 * grad
            v[p] = 0.999 * v[p] + 0.001 * grad * grad
            put(p, get(p) - lr * (m[p] / (1 - 0.9 ** ep)) / (np.sqrt(v[p] / (1 - 0.999 ** ep)) + 1e-8))
    # judged on the held-out graded sentences, against what the rules did on the same ones
    right = sum(1 for r in held if predict_with(net, r["text"], "route")[0] == r["choice"])
    rules = sum(1 for r in held if r.get("rules_right"))
    breaches, checked = safety_breaches(net, held) if held else (None, 0)
    report = {"ok": True, "trained_at": time.time(), "rows": len(train_rows), "held_out": len(held),
              "by_head": {hd: sum(1 for r in train_rows if r["head"] == hd) for hd in HEADS},
              "held_right": right, "rules_right": rules, "safety_breaches": breaches, "safety_checked": checked,
              "negatives": sum(1 for r in train_rows if r.get("wrong_only")),
              "accuracy": round(right / len(held), 3) if held else None, "rules_accuracy": round(rules / len(held), 3) if held else None,
              "loss_first": round(float(losses[0]), 4), "loss_last": round(float(losses[-1]), 4), "epochs": epochs}
    _save(net, report)
    return report


def predict_with(net: dict, text: str, head: str) -> "tuple[str, float]":
    _, p = _forward(net, featurize(text, head), head)
    i = int(p.argmax())
    return net["heads"][head]["labels"][i], float(p[i])


# ── versions ───────────────────────────────────────────────────────────────────────────────────────────────────────────
def meta() -> dict:
    try:
        d = json.loads(META.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(net: dict, report: dict) -> None:
    np = _np()
    with _LOCK:
        DIR.mkdir(parents=True, exist_ok=True)
        md = meta()
        ver = int(md.get("latest") or 0) + 1
        arrays = {"W1": net["W1"], "b1": net["b1"]}
        for hd in HEADS:
            arrays[f"{hd}_W"], arrays[f"{hd}_b"] = net["heads"][hd]["W"], net["heads"][hd]["b"]
        np.savez(DIR / f"v{ver}.npz", **arrays)
        versions = (md.get("versions") or []) + [{"version": ver, **report, "labels": {hd: net["heads"][hd]["labels"] for hd in HEADS}}]
        for old in versions[:-KEEP]:
            try:
                (DIR / f"v{old['version']}.npz").unlink()
            except OSError:
                pass
        md.update(latest=ver, versions=versions[-KEEP:], current=md.get("current") or ver)
        if md.get("follow_latest", True):
            md["current"] = ver
        write_json(META, md)
        _NET.clear()


def load() -> "dict | None":
    if _NET:
        return _NET
    md = meta()
    cur = md.get("current")
    row = next((v for v in md.get("versions") or [] if v["version"] == cur), None)
    if not row:
        return None
    try:
        np = _np()
        z = np.load(DIR / f"v{cur}.npz")
        _NET.update(version=cur, W1=z["W1"], b1=z["b1"],
                    heads={hd: {"labels": row["labels"][hd], "W": z[f"{hd}_W"], "b": z[f"{hd}_b"]} for hd in HEADS})
    except Exception as exc:  # noqa: BLE001 - no numpy, or a damaged file: the learner simply is not there
        logger.info("hub_learner: could not load version %s: %s", cur, exc)
        return None
    return _NET


def mode() -> str:
    m = meta().get("mode")
    return m if m in ("off", "shadow", "apply") else "shadow"


# ── shadow and apply: called from the router ───────────────────────────────────────────────────────────────────────────
def _learning_on() -> bool:
    try:
        from . import settings as YS
        return YS.experimental()
    except Exception:  # noqa: BLE001
        return False


def shadow_route(text: str, live_bin: str) -> None:
    """Record what the learner would have chosen for this sentence beside what the Hub chose. Never raises, never decides."""
    if mode() == "off" or not _learning_on():
        return
    try:
        net = load()
        if not net:
            return
        pick, p = predict_with(net, text, "route")
        DIR.mkdir(parents=True, exist_ok=True)
        with SHADOW.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"at": round(time.time(), 1), "text": text[:200], "live": live_bin, "learner": pick, "p": round(p, 3),
                                "version": net["version"]}) + "\n")
    except Exception as exc:  # noqa: BLE001
        logger.info("hub_learner: shadow note failed: %s", exc)


def shadow_head(head: str, text: str, live: str) -> None:
    """The same for the other heads (rung: how a PC task was done; model: which model a mission used). Recorded only; nothing reads it to act."""
    if head not in HEADS or mode() == "off" or not _learning_on():
        return
    try:
        net = load()
        if not net or live not in net["heads"][head]["labels"]:
            return
        pick, p = predict_with(net, text, head)
        DIR.mkdir(parents=True, exist_ok=True)
        with SHADOW.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"at": round(time.time(), 1), "head": head, "text": text[:200], "live": live, "learner": pick, "p": round(p, 3),
                                "version": net["version"]}) + "\n")
    except Exception as exc:  # noqa: BLE001
        logger.info("hub_learner: shadow note (%s) failed: %s", head, exc)


def apply_route(text: str) -> "tuple[str, float] | None":
    """In APPLY mode, after the gate passed and you said yes: the learner's bin for a sentence the rules were unsure of, when it is sure."""
    if mode() != "apply" or not _learning_on() or not meta().get("approved_version") or meta().get("approved_version") != meta().get("current"):
        return None
    net = load()
    if not net:
        return None
    pick, p = predict_with(net, text, "route")
    return (pick, p) if p >= ACT_P else None


def shadow_summary(last: int = 400) -> dict:
    try:
        rows = [json.loads(line) for line in SHADOW.read_text(encoding="utf-8").splitlines()[-last:]]
    except (OSError, ValueError):
        rows = []
    cur = meta().get("current")
    mine = [r for r in rows if r.get("version") == cur and r.get("head", "route") == "route"]          # the gate is about routing, the head that may act
    agree = sum(1 for r in mine if r.get("learner") == r.get("live"))
    other = {hd: {"n": sum(1 for r in rows if r.get("version") == cur and r.get("head") == hd),
                  "agree": sum(1 for r in rows if r.get("version") == cur and r.get("head") == hd and r.get("learner") == r.get("live"))} for hd in ("rung", "model")}
    return {"n": len(mine), "agree": agree, "recent": [r for r in rows if r.get("head", "route") == "route"][-12:][::-1], "other_heads": other}


def status() -> dict:
    from . import gate as G
    md = meta()
    cur = next((v for v in md.get("versions") or [] if v["version"] == md.get("current")), None)
    try:
        rows = dataset()
    except Exception as exc:  # noqa: BLE001
        return {"ready": False, "why": f"The learning and screen tools are needed (Settings > PC control & learning): {exc}"}
    sh = shadow_summary()
    gate = G.evaluate({"k": (cur or {}).get("held_right", 0), "n": (cur or {}).get("held_out", 0)},
                      {"p": (cur or {}).get("rules_accuracy") or 0.0}, breaches=(cur or {}).get("safety_breaches"), shadow=sh,
                      user_yes=True if md.get("approved_version") == md.get("current") and md.get("current") else None) if cur else None
    return {"ready": True, "mode": mode(), "learning_on": _learning_on(), "data": {hd: sum(1 for r in rows if r["head"] == hd) for hd in HEADS},
            "graded": sum(1 for r in rows if r.get("graded")), "current": cur, "versions": [
                {k: v.get(k) for k in ("version", "trained_at", "rows", "held_out", "accuracy", "rules_accuracy", "loss_first", "loss_last")} for v in md.get("versions") or []],
            "shadow": sh, "gate": gate, "approved_version": md.get("approved_version"), "act_p": ACT_P}


# ── training on its own, while the learning switch is on ───────────────────────────────────────────────────────────────
async def _loop() -> None:
    await asyncio.sleep(60)
    while True:
        try:
            if _learning_on() and mode() != "off":
                rows = await asyncio.to_thread(dataset)
                have = len(rows)
                if have - int(meta().get("rows_at_last_train") or 0) >= 5:
                    rep = await asyncio.to_thread(train, rows)
                    md = meta()
                    md["rows_at_last_train"] = have
                    write_json(META, md)
                    logger.info("hub_learner: trained version %s on %s rows (held-out %s, accuracy %s vs rules %s)",
                                md.get("latest"), rep.get("rows"), rep.get("held_out"), rep.get("accuracy"), rep.get("rules_accuracy"))
        except ModuleNotFoundError:
            pass                                                  # the learning tools are not installed yet
        except Exception as exc:  # noqa: BLE001
            logger.info("hub_learner: background training skipped: %s", exc)
        await asyncio.sleep(600)


def setup(app: web.Application) -> None:
    async def start(_app):
        _app["hub_learner_task"] = asyncio.create_task(_loop())

    async def stop(_app):
        t = _app.get("hub_learner_task")
        if t:
            t.cancel()
    app.on_startup.append(start)
    app.on_cleanup.append(stop)


# ── API and the LEARNER tab ────────────────────────────────────────────────────────────────────────────────────────────
@routes.get("/api/yard/learner")
async def api_status(request: web.Request) -> web.Response:
    return web.json_response(await asyncio.to_thread(status))


@routes.post("/api/yard/learner/train")
async def api_train(request: web.Request) -> web.Response:
    rep = await asyncio.to_thread(train)
    if rep.get("ok"):
        md = meta()
        md["rows_at_last_train"] = rep["rows"] + rep["held_out"]
        write_json(META, md)
    return web.json_response(rep)


@routes.post("/api/yard/learner/mode")
async def api_mode(request: web.Request) -> web.Response:
    """off | shadow | apply. APPLY needs the gate passed on the current version, and is your yes for that version."""
    try:
        b = await request.json()
    except Exception:  # noqa: BLE001
        b = {}
    want = str(b.get("mode") or "")
    if want not in ("off", "shadow", "apply"):
        raise web.HTTPBadRequest(text="mode must be off, shadow or apply")
    md = meta()
    if want == "apply":
        st = await asyncio.to_thread(status)
        g = st.get("gate") or {}
        blocking = [s for s in g.get("steps", []) if s["state"] != "passed" and s["name"] != "you say yes"]
        if not st.get("current") or blocking:
            return web.json_response({"ok": False, "why": "Not yet: " + "; ".join(f"{s['name']}: {s['why']}" for s in blocking) if blocking else "No trained version yet."})
        md["approved_version"] = md.get("current")
    md["mode"] = want
    write_json(META, md)
    return web.json_response({"ok": True, "mode": want})


@routes.post("/api/yard/learner/use")
async def api_use(request: web.Request) -> web.Response:
    """Go back to (or forward to) a kept version. It must pass the gate again before it may act."""
    b = await request.json()
    ver = int(b.get("version") or 0)
    md = meta()
    if not any(v["version"] == ver for v in md.get("versions") or []):
        raise web.HTTPBadRequest(text="no such version")
    md.update(current=ver, follow_latest=False)
    if md.get("approved_version") != ver and md.get("mode") == "apply":
        md["mode"] = "shadow"
    write_json(META, md)
    _NET.clear()
    return web.json_response({"ok": True, "current": ver})


_PAGE = r"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Hub learner</title>
<link rel="stylesheet" href="/theme.css"><style>
body{margin:0;background:#080c28;color:#d6f5e6;font:13px/1.5 Outfit,system-ui,sans-serif;padding:12px}
h2{font:900 12px Orbitron,monospace;letter-spacing:2px;color:#00e676;margin:14px 0 6px}.mute{color:rgba(214,245,230,.62)}.ok{color:#00e676}.bad{color:#ff6b6b}.wait{color:#ffd54f}
.box{border:1px solid rgba(0,230,118,.25);border-radius:10px;padding:9px 11px;margin:8px 0;background:rgba(8,12,40,.7)}
button{font:700 10px Orbitron,monospace;letter-spacing:1px;background:rgba(6,10,36,.7);color:#d6f5e6;border:1px solid rgba(0,230,118,.4);border-radius:8px;padding:6px 10px;cursor:pointer;margin:2px}
button.on{border-color:#00e676;color:#00e676}table{border-collapse:collapse;width:100%}td,th{padding:4px 6px;border-top:1px solid rgba(0,230,118,.15);text-align:left}th{font:700 9px Orbitron,monospace;color:#00e676}
</style></head><body>
<div class="box mute">One small neural network for the Hub's own choices: which kind of request a sentence is, how a PC task is done, which model a mission uses. It learns from what worked, what failed and your TEACH grades. <b>SHADOW</b> only records what it would choose. <b>APPLY</b> lets it decide the requests the rules were unsure of, only after it beats the rules on sentences it never trained on, agrees in shadow, and you press APPLY. Claude's, Codex's and every language model's own weights are never changed; these are the Hub's numbers.</div>
<div id="v"></div><div id="x"></div>
<script>
const $=i=>document.getElementById(i),esc=s=>String(s==null?'':s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const pct=x=>x==null?'-':Math.round(x*100)+'%';
async function post(u,b){const r=await fetch(u,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(b||{})});return r.json();}
async function draw(msg){let s;try{s=await (await fetch('/api/yard/learner')).json();}catch(e){$('v').innerHTML='<p class="bad">Could not read the learner.</p>';return;}
  if(!s.ready){$('v').innerHTML='<p class="wait">'+esc(s.why)+'</p>';return;}
  const c=s.current;let h='';
  h+='<h2>MODE</h2><div>'+['off','shadow','apply'].map(m=>'<button data-mode="'+m+'" class="'+(s.mode===m?'on':'')+'">'+m.toUpperCase()+'</button>').join('')+(s.learning_on?'':' <span class="wait">The experimental switch is off: it neither records nor trains.</span>')+'</div>';
  h+='<h2>WHAT IT LEARNS FROM</h2><div>'+s.data.route+' routing choices ('+s.graded+' graded by you) · '+s.data.rung+' PC-task choices · '+s.data.model+' mission model choices. <button id="train">TRAIN A NEW VERSION</button> <span class="mute" id="msg">'+esc(msg||'')+'</span></div>';
  if(c){h+='<h2>CURRENT VERSION '+c.version+'</h2><div>Trained '+new Date(c.trained_at*1000).toLocaleString()+' on '+c.rows+' choices for '+c.epochs+' passes (loss '+c.loss_first+' to '+c.loss_last+'). On '+c.held_out+' of your graded sentences it never saw: <b>'+pct(c.accuracy)+'</b> right; the current rules got '+pct(c.rules_accuracy)+'.'+(c.safety_checked?' Safety replay: of '+c.safety_checked+' held-out sentences that should only talk, look up or remember, it would have made <b class="'+(c.safety_breaches?'bad':'ok')+'">'+c.safety_breaches+'</b> press, type or open things.':'')+(c.negatives?' '+c.negatives+' of the choices were your WRONG without a right kind, used to push that answer down.':'')+'</div>';}
  else h+='<h2>CURRENT VERSION</h2><div class="mute">None yet. Press TRAIN once there is something to learn from.</div>';
  if(s.gate){h+='<h2>THE GATE (BEFORE IT MAY ACT)</h2><table><tr><th>STEP</th><th>STATE</th><th>WHY</th></tr>'+s.gate.steps.map(g=>'<tr><td>'+esc(g.name)+'</td><td class="'+(g.state==='passed'?'ok':g.state==='failed'?'bad':'wait')+'">'+esc(g.state)+'</td><td class="mute">'+esc(g.why)+'</td></tr>').join('')+'</table>';}
  h+='<h2>SHADOW: WHAT IT WOULD HAVE CHOSEN</h2><div>'+s.shadow.agree+' of '+s.shadow.n+' agreed with the Hub on this version.'+(s.shadow.other_heads?' PC-task choices: '+s.shadow.other_heads.rung.agree+' of '+s.shadow.other_heads.rung.n+' agreed. Mission models: '+s.shadow.other_heads.model.agree+' of '+s.shadow.other_heads.model.n+' (recorded only; these two never act).':'')+'</div><table><tr><th>SENTENCE</th><th>HUB</th><th>LEARNER</th><th>SURE</th></tr>'+s.shadow.recent.map(r=>'<tr><td>'+esc(r.text)+'</td><td>'+esc(r.live)+'</td><td class="'+(r.learner===r.live?'ok':'wait')+'">'+esc(r.learner)+'</td><td>'+pct(r.p)+'</td></tr>').join('')+'</table>';
  if(s.versions.length){h+='<h2>KEPT VERSIONS</h2><table><tr><th>VERSION</th><th>TRAINED</th><th>CHOICES</th><th>HELD-OUT RIGHT</th><th>RULES</th><th></th></tr>'+s.versions.slice().reverse().map(v=>'<tr><td>'+v.version+(c&&c.version===v.version?' (in use)':'')+'</td><td>'+new Date(v.trained_at*1000).toLocaleString()+'</td><td>'+v.rows+'</td><td>'+pct(v.accuracy)+'</td><td>'+pct(v.rules_accuracy)+'</td><td>'+(c&&c.version===v.version?'':'<button data-use="'+v.version+'">USE THIS ONE</button>')+'</td></tr>').join('')+'</table>';}
  $('v').innerHTML=h;
  document.querySelectorAll('[data-mode]').forEach(b=>b.onclick=async()=>{const j=await post('/api/yard/learner/mode',{mode:b.dataset.mode});draw(j.ok?'Mode: '+j.mode:j.why);});
  document.querySelectorAll('[data-use]').forEach(b=>b.onclick=async()=>{await post('/api/yard/learner/use',{version:+b.dataset.use});draw('Using version '+b.dataset.use+'. It must pass the gate again before it may act.');});
  $('train').onclick=async()=>{$('train').disabled=true;$('msg').textContent='Training…';const j=await post('/api/yard/learner/train');draw(j.ok?'Trained on '+j.rows+' choices.':j.why);};}
async function extras(){let x;try{x=await (await fetch('/api/yard/learner/extras')).json();}catch(e){return;}let h='';
  h+='<h2>RULES OF THUMB FROM YOUR CORRECTIONS</h2><div class="mute">Drawn only from sentences you corrected in TEACH (never from the Hub\'s own unchecked answers). '+(x.lessons_to_tev?'<span class="ok">Shown to tev.</span>':'Not shown to tev: switch on in KNOBS > Router yardstick once the replay shows they help.')+'</div>';
  h+=(x.lessons&&x.lessons.length)?'<table><tr><th>RULE</th><th>TIMES</th></tr>'+x.lessons.map(l=>'<tr><td>'+esc(l.text)+'</td><td>'+l.n+'</td></tr>').join('')+'</table>':'<div class="mute">None yet: a rule needs the same correction made at least twice.</div>';
  const rr=x.rerank;h+='<h2>PC STEPS: RE-RANKED IN SHADOW</h2><div>'+(rr&&rr.steps?('On '+rr.steps+' live steps the model\'s choice was re-ranked by what the trained policy thinks can work (SayCan). It would have changed the press on <b>'+rr.changed+'</b>; the policy had seen screens like it on '+rr.covered+'. Recorded only.'):'<span class="mute">Nothing yet. It needs shadow mode on, a yard session saved (that also saves what the policy has seen) and a PC task.</span>')+'</div>';
  h+='<h2>RECURRING PROBLEMS (THE IMPROVER)</h2>';
  h+=(x.problems&&x.problems.length)?'<table><tr><th>REQUEST</th><th>WENT WRONG</th><th>WHY</th><th></th></tr>'+x.problems.map((p,i)=>'<tr><td>'+esc(p.goal)+' <span class="mute">in '+esc(p.app)+'</span></td><td>'+p.count+' of '+p.tries+(p.wrong_by_you?' <span class="bad">('+p.wrong_by_you+' by you)</span>':'')+'</td><td class="mute">'+esc((p.why||[]).join('; '))+'</td><td><button data-rep="'+i+'">REPRODUCE</button><button data-doc="'+i+'">ASK THE DOCTOR</button></td></tr><tr><td colspan="4" id="rep'+i+'" class="mute"></td></tr>').join('')+'</table>':'<div class="mute">None. PC tasks that fail, that the Hub is unsure of, or that you mark WRONG show here (shadow mode keeps them).</div>';
  $('x').innerHTML=h;
  document.querySelectorAll('[data-rep]').forEach(b=>b.onclick=async()=>{const p=x.problems[+b.dataset.rep],o=$('rep'+b.dataset.rep);o.textContent='Reproducing on the recorded screens…';const j=await post('/api/yard/improver/reproduce',{key:p.key});
    o.innerHTML=j.ok?'<table><tr><th>STEP</th><th>AGENT PRESSED</th><th>RULE OF THUMB</th><th>TRAINED POLICY</th></tr>'+j.steps.map(s=>'<tr><td>'+(s.step+1)+'</td><td>'+esc(s.agent)+'</td><td>'+esc(s.rule)+'</td><td>'+esc(s.policy||'-')+'</td></tr>').join('')+'</table>'+(j.note?'<div>'+esc(j.note)+'</div>':''):esc(j.why);});
  document.querySelectorAll('[data-doc]').forEach(b=>b.onclick=async()=>{const p=x.problems[+b.dataset.doc],o=$('rep'+b.dataset.doc);b.disabled=true;o.textContent='Starting the Doctor…';const j=await post('/api/yard/improver/doctor',{key:p.key});
    o.innerHTML=j.ok?'<span class="ok">The Doctor is working on it as mission '+esc(j.mission)+'. Its proposal waits for you on the Missions page (APPLY or DISCARD).</span>':'<span class="bad">'+esc(j.why)+'</span><pre style="white-space:pre-wrap">'+esc(j.brief||'')+'</pre>';});}
draw();extras();setInterval(()=>{if(!document.hidden){draw();}},15000);
</script></body></html>"""


@routes.get("/api/yard/learner/extras")
async def api_extras(request: web.Request) -> web.Response:
    """What the LEARNER tab shows below the network: rules of thumb, the re-rank in shadow, recurring problems."""
    out: dict = {}
    try:
        from . import lessons as LS, knobs as K
        out["lessons"] = await asyncio.to_thread(LS.lessons)
        out["lessons_to_tev"] = bool(K.get("lessons_to_tev"))
    except Exception as exc:  # noqa: BLE001
        out["lessons_error"] = str(exc)[:200]
    try:
        from . import shadow as SH
        out["rerank"] = SH.summary(0).get("rerank")
    except Exception:  # noqa: BLE001
        out["rerank"] = None
    try:
        from . import improver as IM
        out["problems"] = (await asyncio.to_thread(IM.failures))[:10]
    except Exception as exc:  # noqa: BLE001
        out["problems_error"] = str(exc)[:200]
    return web.json_response(out)


@routes.get("/yard/learner")
async def page(request: web.Request) -> web.Response:
    return web.Response(text=_PAGE, content_type="text/html", headers={"Cache-Control": "no-store"})
