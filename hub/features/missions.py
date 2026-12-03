"""Missions — distributed autonomous agent runs.

A **mission** is one `opencode run` against its own git worktree on a throwaway
branch: a precise brief handed to one agent, run headless to completion, its
result reviewed as a diff and applied or discarded. An **orchestrator** mission
plans a goal into a set of sub-briefs which the hub dispatches as their own
missions (possibly other projects).

    opencode run --dir <worktree> --agent <name> [-m <model>] --format json "<brief>"

emits NDJSON events (step_start / tool_use / step_finish / text / reasoning /
error) and exits 0 (done) or 1 (any error).
"""
from __future__ import annotations

import asyncio
import json
import os
import platform
import re
import shutil
import stat
import subprocess
import sys
import time
import uuid
import weakref
from collections import deque
from dataclasses import dataclass, field, asdict
from pathlib import Path

from aiohttp import web

from .. import agent_knowledge, app_registry, config
from .. import decide as DEC
from .. import netgate as NETGATE
from ..config import logger
from ..platform_win import _assign_to_job
from ..runtime import STATE, python_for
from . import llm_keys as LLMK
from .. import runtime as RT
from . import opencode as OCM   # reuse worktree / model / merge / materialize helpers
from . import claude_runtime as CRT   # second runtime: Claude Code CLI, alongside OpenCode
from . import codex_runtime as XRT    # third runtime: Codex CLI

routes = web.RouteTableDef()

MISSIONS_DIR = OCM.WORKTREES / "_missions"
MISSION_TIMEOUT = 600          # a mission running longer than this is flagged/timed out
LOCAL_MISSION_TIMEOUT = 1200  # ollama/* runs re-read the whole prompt every step — slower, not stuck
STALL_SECS = 150               # one model call with no event for this long = stalled gateway/model: kill it, fail over
# Silence is not the only way to be stuck. A model can narrate continuously and
# still make no move; that reads as healthy to STALL_SECS and eats the whole
# mission budget. This clock only moves when the agent DOES something.
NO_PROGRESS_SECS = 300         # no tool call / step finished for this long = failing over
LOCAL_NO_PROGRESS_SECS = 600   # a local model thinks between moves; give it longer
FIRST_EVENT_SECS = 120         # a local model with no event at all this long after start is not working
LOCAL_STALL_SECS = 420         # a big local model re-reading the prompt is slow, not stuck
QUIET_DONE_SECS = 20           # idle this long after the agent's final "stop" → done
EVENT_KEEP = 300               # events held in memory per mission for the SSE tail

# an error string that means "the provider blipped", not "the code is wrong" —
# worth a retry / model fallback rather than failing the mission
_TRANSIENT_RE = re.compile(
    r"50[234]\b|overload|upstream error|idle timeout|ECONNRESET|ETIMEDOUT|"
    r"rate.?limit|too many requests|temporarily|unavailable|stream (?:ended|closed)|"
    r"free tier can only be used from within|stalled",
    re.I)


def _mark_run(jsonl: Path, agent: str, model: str | None, phase: str, runtime: str) -> None:
    """One `hub_run` line per agent invocation — lets the RUN MAP split a mission's
    jsonl into per-agent segments (the phase label was in-memory only before)."""
    try:
        with open(jsonl, "a", encoding="utf-8") as jf:
            jf.write(json.dumps({"type": "hub_run", "t": time.time(), "agent": agent,
                                 "model": model, "phase": phase, "runtime": runtime}) + "\n")
    except Exception:
        pass


def _looks_transient(text: str) -> bool:
    return bool(text and _TRANSIENT_RE.search(text))

_ACTIVE = {"running", "queued", "blocked", "proposed"}
# `stopped` is terminal like the rest: the run is over. It is kept distinct
# from `failed` because the difference between "it broke" and "you stopped
# it" is the difference between a bug report and a decision.
_TERMINAL = {"applied", "discarded", "failed", "timed_out", "stopped"}

# a mission's private working copy on disk is "<project-slug[:32]>--m<hex8>"
_MID_RE = re.compile(r"^(?P<slug>.+)--(?P<mid>m[0-9a-f]{8})$")


# ── model ─────────────────────────────────────────────────────────────────
@dataclass
class Mission:
    id: str
    project_slug: str
    project_path: str
    project_name: str
    brief: str
    agent: str
    kind: str                       # "single" | "team" | "parallel" | "orchestrator"
    status: str                     # see _ACTIVE + needs_input/plan_ready (orchestrator) + awaiting_review/applied/discarded/failed/timed_out
    runtime: str = "opencode"       # "opencode" | "claude-code" | "codex" — which agent backend runs it
    worktree: str = ""
    branch: str = ""
    base_branch: str = ""
    parent_id: str | None = None
    model: str | None = None
    model_note: str | None = None
    pid: int | None = None
    exit_code: int | None = None
    error: str = ""
    depends_on: list[str] = field(default_factory=list)
    changed_files: list[dict] = field(default_factory=list)
    # What the agent actually said. A mission that answers a question rather
    # than changing files had nowhere to put its answer, so the board showed
    # "0 changed" and nothing else - the work existed only in a file inside a
    # worktree the person never opens.
    answer: str = ""
    agents: list[str] = field(default_factory=list)   # team: ordered relay; parallel: unused
    group_id: str | None = None                       # parallel drafts share one
    session_id: str = ""                              # opencode session, for OPEN TRANSCRIPT
    verify: dict | None = None                        # hub-run checks after the agent: {ok, step, output, attempts}
    plan: list[dict] = field(default_factory=list)    # orchestrator pipeline: [{id, agent, brief, depends_on, status, summary, ...}]
    questions: list[dict] = field(default_factory=list)   # orchestrator ask-back: [{q, why, options, default}]
    answers: list[dict] = field(default_factory=list)     # your replies: [{q, a}]
    profile: str = "code"                             # work type: code | content | business | research (roster + hub gate)
    reference: bool = False                           # copy the LLM Wiki into the working copy as a reference library
    autonomy: str = "plan"                            # ask = always ask first | plan = plan, wait for RUN (default) | auto = run the plan, wait at REVIEW
    judge_extra: list = field(default_factory=list)   # answers from the local model on request (claims_supported ...)
    phase_started: float = 0.0                        # when the current agent call began — the watchdog times THIS, not the whole pipeline
    created: float = field(default_factory=time.time)
    ended: float | None = None

    def summary(self) -> dict:
        return {
            "id": self.id, "project_slug": self.project_slug, "project_name": self.project_name,
            "brief": self.brief, "agent": self.agent, "kind": self.kind, "status": self.status,
            "runtime": self.runtime,
            "parent_id": self.parent_id, "model": self.model, "model_note": self.model_note,
            "changed": len(self.changed_files), "answer": self.answer[:4000],
            "error": self.error[:200],
            "exit_code": self.exit_code, "pid": self.pid,
            "created": self.created, "ended": self.ended, "depends_on": list(self.depends_on),
            "worktree": self.worktree, "agents": list(self.agents), "group_id": self.group_id,
            "session_id": self.session_id, "verify": self.verify,
            "plan": self.plan, "questions": self.questions, "answers": self.answers,
            "profile": self.profile, "reference": self.reference, "autonomy": self.autonomy,
            "work_secs": _tm(self)[0], "models_used": _tm(self)[1],
        }


# ── store ─────────────────────────────────────────────────────────────────
class Store:
    def __init__(self) -> None:
        self.m: dict[str, Mission] = {}
        self.events: dict[str, deque] = {}          # id -> recent parsed events
        self.procs: dict[str, asyncio.subprocess.Process] = {}
        self._seen: dict[str, str] = {}             # id -> last status announced
        self.timeouts: set[str] = set()             # pipeline missions whose current step was killed by the watchdog
        self._locks: dict[str, asyncio.Lock] = {}
        # Ids the person has cleared. A mission's own task can still be winding
        # down after STOP and CLEAR - it saves once more on its way out, which put
        # the card straight back (found when a cleared "discarded" mission was on
        # the board after a restart). Nothing may write a cleared mission again.
        self._gone: set[str] = set()

    def lock(self, mid: str) -> asyncio.Lock:
        return self._locks.setdefault(mid, asyncio.Lock())

    def load(self) -> None:
        MISSIONS_DIR.mkdir(parents=True, exist_ok=True)
        # Mission records are <id>.json. The folder also holds schedules.json and
        # the decision log, so a bare *.json glob tried to build a Mission out of
        # a list and warned on every start.
        for f in MISSIONS_DIR.glob("m*.json"):
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
                m = Mission(**d)
                # a mission that was 'running' when the hub died is orphaned
                if m.status in ("running", "queued"):
                    m.status = "paused" if (m.kind == "orchestrator" and m.plan) else "failed"
                    m.error = ("the hub restarted while this ran — RESUME continues from the interrupted step"
                               if m.status == "paused" else (m.error or "hub restarted while running"))
                    for st in m.plan:
                        if st.get("status") == "running":
                            st["status"], st["note"] = "failed", "interrupted: the hub restarted"
                        elif st.get("status") == "queued":
                            st["status"] = "proposed"
                self.m[m.id] = m
            except Exception as exc:
                logger.warning("missions: could not load %s: %s", f.name, exc)

    # Statuses worth telling the rest of the Hub about, and which event each is.
    # save() runs on every streamed chunk, so an event is published only when the
    # status actually *changes* into one of these - otherwise one mission would
    # trigger an automation hundreds of times.
    _ANNOUNCE = {
        "applied": "mission.finished", "discarded": "mission.finished",
        "failed": "mission.finished", "timed_out": "mission.finished",
        "stopped": "mission.finished", "awaiting_review": "mission.finished",
        "needs_input": "mission.needs_you", "plan_ready": "mission.needs_you",
        "paused": "mission.needs_you",
    }

    def save(self, m: Mission) -> None:
        if m.id in self._gone:
            return
        try:
            (MISSIONS_DIR / f"{m.id}.json").write_text(
                json.dumps(asdict(m), indent=2), encoding="utf-8")
        except Exception as exc:
            logger.warning("missions: could not save %s: %s", m.id, exc)
        self._announce(m)

    def _announce(self, m: Mission) -> None:
        was = self._seen.get(m.id)
        if was == m.status:
            return
        self._seen[m.id] = m.status
        kind = self._ANNOUNCE.get(m.status)
        if not kind or was is None and m.status not in ("needs_input", "plan_ready"):
            # `was is None` means this process has not seen the mission before -
            # a hub restart re-reads every mission from disk, and announcing all
            # of their old statuses would fire every automation at boot.
            return
        from .. import events
        events.publish(kind, {"mission": m.id, "status": m.status, "kind": m.kind,
                              "project": m.project_slug, "project_name": m.project_name,
                              "brief": (m.brief or "")[:200]})

    def forget(self, mid: str) -> None:
        self._gone.add(mid)
        self.m.pop(mid, None)
        self.events.pop(mid, None)
        try:
            (MISSIONS_DIR / f"{mid}.json").unlink()
        except Exception:
            pass


S = Store()


# ── helpers ───────────────────────────────────────────────────────────────
def _new_id() -> str:
    return "m" + uuid.uuid4().hex[:8]


def _projects() -> list[dict]:
    from ..agent_knowledge.projects import discover_projects
    return [p for p in discover_projects() if not p.get("readonly")]


def _resolve_project(ref: str, same_path: str | None = None) -> dict | None:
    """A project reference from the NEW-MISSION form or an orchestrator plan:
    'same' | a discovery slug | a folder name | an absolute path."""
    ref = (ref or "").strip()
    if not ref or ref.lower() == "same":
        if same_path:
            p = Path(same_path)
            return {"slug": OCM.slug_for(p), "name": p.name, "path": str(p)}
        return None
    projs = _projects()
    for p in projs:                                   # exact slug
        if p["slug"] == ref:
            return p
    low = ref.lower()
    for p in projs:                                   # name / basename match
        if p["name"].lower() == low or Path(p["path"]).name.lower() == low:
            return p
    pth = Path(ref)
    if pth.is_dir():
        return {"slug": OCM.slug_for(pth), "name": pth.name, "path": str(pth)}
    return None


async def _scaffold_new_project(name: str) -> dict:
    """`project: "new:<name>"` — create a fresh git repo under
    `<your new-projects folder>/<name>` so a mission can build it from
    scratch and APPLY into a real base branch."""
    from .. import locations as _LOC
    safe = re.sub(r"[^A-Za-z0-9 ._-]", "", (name or "").strip()).strip(" .")
    if not safe:
        raise web.HTTPBadRequest(text="a project name is required")
    dest = _LOC.new_project_parent() / safe
    if dest.exists():
        raise web.HTTPBadRequest(text=f"'{safe}' already exists — pick another name")
    dest.mkdir(parents=True, exist_ok=True)
    await OCM._git(dest, "init")
    await OCM._git(dest, "-c", "user.email=hub@local", "-c", "user.name=Agent Hub",
                   "commit", "--allow-empty", "-m", f"init {safe}")
    await OCM._git(dest, "branch", "-M", "main")
    logger.info("missions: scaffolded new project %s", dest)
    return {"slug": OCM.slug_for(dest), "name": safe, "path": str(dest)}


def _recover_plan(d: Path) -> tuple[list[dict], str]:
    """A working copy with no record: rebuild its pipeline (and the ask, if it was logged) from mission.jsonl."""
    jsonl = d / ".ocdata" / "mission.jsonl"
    seen: set[str] = set()
    brief = ""
    try:
        for l in jsonl.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                e = json.loads(l)
            except Exception:
                continue
            if e.get("type") == "hub_run":
                mo = re.match(r"step (\S+) ", e.get("phase") or "")
                if mo:
                    seen.add(mo.group(1))
            elif e.get("type") == "prompt" and not brief:
                u = (e.get("user") or "")
                if "WORK TYPE:" in u or "AGENTS YOU MAY" in u or "PROJECT FILES" in u:
                    brief = u.split("\n\n---")[0].strip()[:400]
        plan = _normalise_plan(_plan_from_jsonl(jsonl), [a["name"] for a in agent_knowledge.list_agents()])
    except Exception:
        return [], ""
    for st in plan:
        st["status"] = "done" if st["id"] in seen else "proposed"
    return plan, brief


def _reconcile_orphans() -> None:
    """Surface mission working copies present on disk that `S.m` doesn't know
    about (JSON cleared, hub reinstalled, crash mid-run) so the board matches
    what the graph shows. Disk-derived rows are `status='orphaned'`; a real
    action (apply / discard) persists them."""
    root = OCM.WORKTREES
    if not root.is_dir():
        return
    # disk-derived rows track the disk exactly: if the working copy is gone, so
    # is the row (a real mission is persisted and never dropped here).
    for mid, m in list(S.m.items()):
        if m.status == "orphaned" and not Path(m.worktree or "").is_dir():
            S.m.pop(mid, None)
            S.events.pop(mid, None)
    known_wt = {m.worktree for m in S.m.values() if m.worktree}
    try:
        entries = sorted(root.iterdir())
    except Exception:
        return
    for d in entries:
        if not d.is_dir() or d.name in ("_missions", "_scratch"):
            continue
        mo = _MID_RE.match(d.name)
        if not mo:
            continue
        mid = mo.group("mid")
        if mid in S.m or str(d) in known_wt:
            continue
        origin = OCM.read_origin(d)
        try:
            base = (d / ".agent-hub-base").read_text(encoding="utf-8").strip() or "main"
        except Exception:
            base = "main"
        name = (Path(origin).name if origin else mo.group("slug").replace("-", " ")) or d.name
        plan, brief = _recover_plan(d)
        S.m[mid] = Mission(
            id=mid, project_slug=(OCM.slug_for(origin) if origin else mo.group("slug")),
            project_path=(origin or str(d)), project_name=name,
            brief=brief or "(recovered — the original brief isn't on disk)", agent="orchestrator" if plan else "?",
            kind="orchestrator" if plan else "single", status="orphaned", worktree=str(d),
            branch=f"agent/{d.name}", base_branch=base, plan=plan,
            error="Recovered from disk; its mission record was gone.")
        S.events.setdefault(mid, deque(maxlen=EVENT_KEEP))


def _parse_events_text(events: list[dict], text_max: int = 400) -> list[dict]:
    """Compact the raw NDJSON into UI rows. Handles both OpenCode's event shape
    (type: step_start/tool_use/text/reasoning/error/step_finish, a `part` dict)
    and Claude Code's stream-json shape (type: system/assistant/user/result,
    `message.content[]` blocks) — found missing entirely (claude-code missions
    showed a silently empty activity feed) while comparing the two runtimes."""
    rows = []
    for e in events:
        t = e.get("type")
        if t == "prompt":
            rows.append({"k": "prompt", "text": (e.get("user") or "")[:text_max * 6], "system": (e.get("system") or "")[:text_max * 6]})
            continue
        if t in ("step_start", "tool_use", "text", "reasoning", "error", "step_finish"):
            p = e.get("part") or {}
            if t == "step_start":
                rows.append({"k": "step", "text": (p.get("phase") or "step")})
            elif t == "tool_use":
                st = (p.get("state") or {})
                inp = st.get("input") or {}
                hint = inp.get("filePath") or inp.get("command") or inp.get("pattern") or inp.get("path") or ""
                rows.append({"k": "tool", "text": f"{p.get('tool','tool')} {str(hint)[:80]}".strip(),
                             "status": st.get("status", "")})
            elif t == "text":
                tx = (p.get("text") or "").strip()
                if tx:
                    rows.append({"k": "text", "text": tx[:text_max]})
            elif t == "reasoning":
                rows.append({"k": "reasoning", "text": "thinking…"})
            elif t == "error":
                rows.append({"k": "error", "text": json.dumps(e.get("error") or e)[:300]})
            elif t == "step_finish":
                r = p.get("reason") or ""
                if r and r != "tool-calls":
                    rows.append({"k": "step", "text": f"finished ({r})"})
            continue
        if t == "assistant":
            for c in ((e.get("message") or {}).get("content") or []):
                ct = c.get("type")
                if ct == "text":
                    tx = (c.get("text") or "").strip()
                    if tx:
                        rows.append({"k": "text", "text": tx[:text_max]})
                elif ct == "thinking":
                    rows.append({"k": "reasoning", "text": "thinking…"})
                elif ct == "tool_use":
                    inp = c.get("input") or {}
                    hint = inp.get("file_path") or inp.get("command") or inp.get("pattern") or inp.get("path") or ""
                    rows.append({"k": "tool", "text": f"{c.get('name','tool')} {str(hint)[:80]}".strip(),
                                 "status": "completed"})
        elif t == "result":
            if e.get("is_error"):
                rows.append({"k": "error", "text": (e.get("result") or json.dumps(e))[:300]})
            else:
                rows.append({"k": "step", "text":
                    f"finished ({e.get('subtype', 'done')}, {e.get('num_turns', '?')} turns)"})
        elif t == "system" and e.get("subtype") == "api_retry":
            rows.append({"k": "error", "text": f"retrying: {e.get('error', 'transient error')}"})
        elif t == "system" and e.get("subtype") == "error":
            rows.append({"k": "error", "text": e.get("error") or "error"})
        # "system/init" and "user" (tool_result feedback) are protocol noise, not
        # agent activity — deliberately not rendered.
    return rows[-EVENT_KEEP:]


def _jsonl_text(jsonl: Path) -> str:
    """All the assistant text in a mission's NDJSON — OpenCode (`part.text`) or
    Claude Code (`assistant.message.content[].text`). Claude missions' plans were
    previously never found because only the OpenCode shape was read."""
    try:
        lines = jsonl.read_text(encoding="utf-8").splitlines()
    except Exception:
        return ""
    out: list[str] = []
    for l in lines:
        l = l.strip()
        if not l:
            continue
        try:
            e = json.loads(l)
        except Exception:
            continue
        if e.get("type") == "assistant":
            out += [c.get("text") or "" for c in ((e.get("message") or {}).get("content") or [])
                    if c.get("type") == "text"]
        else:
            out.append((e.get("part") or {}).get("text", "") or "")
    return "\n".join(out)


def _run_stats(m: Mission) -> dict:
    """Per-agent segments of a mission, for the RUN MAP: who ran, on what model, for
    how long, how many steps/tools/tokens, which files it wrote, how it ended.
    Built from mission.jsonl (survives a hub restart)."""
    jsonl = Path(m.worktree) / ".ocdata" / "mission.jsonl"
    segs: list[dict] = []
    try:
        lines = jsonl.read_text(encoding="utf-8").splitlines()
    except Exception:
        return {"segments": []}
    cur = None
    last_ts = 0.0
    for l in lines:
        l = l.strip()
        if not l:
            continue
        try:
            e = json.loads(l)
        except Exception:
            continue
        t = e.get("type")
        _tv, _tt = e.get("timestamp"), e.get("t")             # numbers only: Claude's stream-json carries ISO strings here
        ts = _tv / 1000.0 if isinstance(_tv, (int, float)) and _tv else (_tt if isinstance(_tt, (int, float)) else 0)
        if ts and cur is not None and t != "hub_run":
            cur["last"] = max(cur.get("last") or 0, ts)
        if cur is not None and not cur.get("session") and t != "hub_run":
            sid = e.get("sessionID") or (e.get("part") or {}).get("sessionID")
            if isinstance(sid, str) and sid.startswith("ses_"):
                cur["session"] = sid
        if t == "hub_run":
            cur = {"agent": e.get("agent"), "model": e.get("model"), "phase": e.get("phase") or "",
                   "runtime": e.get("runtime"), "start": e.get("t"), "steps": 0, "tools": {},
                   "tok_out": 0, "prompt": 0, "files": [], "end": None, "reason": "", "cost": None,
                   "errors": 0, "session": ""}
            segs.append(cur)
            continue
        if cur is None:
            continue
        p = e.get("part") or {}
        if t == "step_finish":                                   # OpenCode
            cur["steps"] += 1
            tk = p.get("tokens") or {}
            cur["tok_out"] += int(tk.get("output") or 0)
            cur["prompt"] = int(tk.get("input") or 0) + int(((tk.get("cache") or {}).get("read")) or 0)
            cur["reason"] = p.get("reason") or cur["reason"]
        elif t == "tool_use":                                    # OpenCode
            name = p.get("tool") or "tool"
            cur["tools"][name] = cur["tools"].get(name, 0) + 1
            inp = (p.get("state") or {}).get("input") or {}
            f = inp.get("filePath") or inp.get("file_path")
            if f and name in ("write", "edit") and Path(str(f)).name not in cur["files"]:
                cur["files"].append(Path(str(f)).name)
        elif t == "assistant":                                   # Claude Code
            cur["steps"] += 1
            for c in ((e.get("message") or {}).get("content") or []):
                if c.get("type") == "tool_use":
                    name = c.get("name") or "tool"
                    cur["tools"][name] = cur["tools"].get(name, 0) + 1
                    f = (c.get("input") or {}).get("file_path")
                    if f and name in ("Write", "Edit") and Path(str(f)).name not in cur["files"]:
                        cur["files"].append(Path(str(f)).name)
        elif t == "result":                                      # Claude Code
            u = e.get("usage") or {}
            cur["tok_out"] = int(u.get("output_tokens") or cur["tok_out"])
            cur["prompt"] = int(u.get("input_tokens") or 0) + int(u.get("cache_read_input_tokens") or 0) \
                + int(u.get("cache_creation_input_tokens") or 0)
            cur["cost"] = e.get("total_cost_usd")
            cur["reason"] = "error" if e.get("is_error") else (e.get("subtype") or "success")
        elif t == "error":
            cur["errors"] += 1
            cur["reason"] = "error"
    try:
        file_end = jsonl.stat().st_mtime           # older direct calls carried no timestamps: the file's last write is when they ended
    except Exception:
        file_end = 0
    for i, sg in enumerate(segs):
        st0 = sg["start"] or 0
        if i + 1 < len(segs):
            end = sg.get("last") or segs[i + 1]["start"]
        elif m.status == "running":
            end = time.time()
        else:
            end = sg.get("last") or file_end or st0            # a finished/waiting mission never keeps counting
        sg["secs"] = round(max(0.0, (end or 0) - st0), 1)
    return {"segments": segs}


def _json_objects(text: str) -> list[dict]:
    """Every JSON object in a model reply — fenced ```json blocks first, then bare `{...}` found by brace matching.
    (Seen live: the plan-retry reply was a bare object with no fence, so a fence-only regex found nothing.)"""
    out: list[dict] = []
    for mt in re.finditer(r"```(?:json)?\s*(\{.*?\})\s*```", text or "", re.S):
        try:
            o = json.loads(mt.group(1))
            if isinstance(o, dict):
                out.append(o)
        except Exception:
            pass
    if out:
        return out
    t, i = text or "", 0
    while True:
        i = t.find("{", i)
        if i < 0:
            return out
        depth, in_str, esc = 0, False, False
        for j in range(i, len(t)):
            c = t[j]
            if in_str:
                if esc:
                    esc = False
                elif c == "\\":
                    esc = True
                elif c == '"':
                    in_str = False
            elif c == '"':
                in_str = True
            elif c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    try:
                        o = json.loads(t[i:j + 1])
                        if isinstance(o, dict):
                            out.append(o)
                    except Exception:
                        pass
                    i = j + 1
                    break
        else:
            return out


_TM: dict[str, tuple] = {}


def _tm(m: "Mission") -> tuple[float, list[str]]:
    """(seconds the agents actually worked, models used) for a mission's card — cached per jsonl version unless it is running."""
    try:
        f = Path(m.worktree) / ".ocdata" / "mission.jsonl"
        stt = f.stat()
    except Exception:
        return 0.0, ([m.model] if m.model else [])
    key = (stt.st_mtime, stt.st_size)
    hit = _TM.get(m.id)
    if hit and hit[0] == key and m.status != "running":
        return hit[1]
    try:
        segs = _run_stats(m)["segments"]
    except Exception:
        segs = []
    models: list[str] = []
    for sg in segs:
        mo = sg.get("model")
        if mo and mo not in models:
            models.append(mo)
    res = (round(sum(sg.get("secs") or 0 for sg in segs), 1), models or ([m.model] if m.model else []))
    _TM[m.id] = (key, res)
    return res


def _plan_from_jsonl(jsonl: Path) -> list[dict]:
    """The orchestrator's {"missions":[...]} plan out of its text output."""
    for obj in _json_objects(_jsonl_text(jsonl)):
        if isinstance(obj.get("missions"), list):
            return obj["missions"]
    return []


def _questions_from_jsonl(jsonl: Path) -> list[dict]:
    """The orchestrator's ask-back: a fenced ```json {"questions":[...]} block."""
    for obj in _json_objects(_jsonl_text(jsonl)):
        qs = obj.get("questions")
        if not isinstance(qs, list):
            continue
        out = []
        for q in qs[:3]:
            if not isinstance(q, dict) or not str(q.get("q") or "").strip():
                continue
            opts = [str(o).strip() for o in (q.get("options") or []) if str(o).strip()][:4]
            out.append({"q": str(q["q"]).strip()[:200], "why": str(q.get("why") or "").strip()[:200],
                        "options": opts, "default": str(q.get("default") or (opts[0] if opts else "")).strip()})
        if out:
            return out
    return []


def _allowed_agents(m: "Mission") -> list[str]:
    """Agents a plan may use: the ticked list, else the work-type roster."""
    pool = [x for x in (m.agents or agent_knowledge.profiles().get(m.profile, {}).get("roster") or []) if x != "orchestrator"]
    return pool or ["coder"]


def _normalise_plan(specs: list, allowed: list[str] | None = None) -> list[dict]:
    """Orchestrator JSON -> pipeline steps (≤6, known agents, valid deps). An unknown agent falls back to
    the first allowed agent that is not a read-only reviewer."""
    allowed = allowed or ["coder", "reviewer", "researcher", "tester", "doc-writer"]
    fallback = next((x for x in allowed if x not in agent_knowledge.READONLY_AGENTS), allowed[0])
    steps: list[dict] = []
    for i, sp in enumerate(specs[:6]):
        if not isinstance(sp, dict) or not str(sp.get("brief") or "").strip():
            continue
        sid = re.sub(r"[^A-Za-z0-9_-]", "", str(sp.get("id") or f"s{i + 1}")) or f"s{i + 1}"
        if any(x["id"] == sid for x in steps):
            sid = f"{sid}-{i + 1}"
        ag = str(sp.get("agent") or fallback).strip()
        st = {"id": sid, "agent": ag if ag in allowed else fallback,
              "brief": str(sp["brief"]).strip(), "depends_on": [str(d) for d in (sp.get("depends_on") or [])],
              "status": "proposed", "summary": "", "started": None, "ended": None}
        if str(sp.get("model") or "").strip():
            st["model"] = str(sp["model"]).strip()[:80]
        steps.append(st)
    ids = {x["id"] for x in steps}
    for st in steps:
        st["depends_on"] = [d for d in st["depends_on"] if d in ids and d != st["id"]]
    return steps


def _topo(steps: list[dict]) -> list[dict]:
    """Dependency order, stable by plan order; a cycle just falls back to plan order."""
    order: list[dict] = []
    left = list(steps)
    ids = {x["id"] for x in steps}
    while left:
        placed = {y["id"] for y in order}
        nxt = next((x for x in left if all(d in placed or d not in ids for d in x["depends_on"])), left[0])
        order.append(nxt)
        left.remove(nxt)
    return order


def _segment_text(jsonl: Path, tail: int = 500) -> str:
    """Assistant text produced since the last hub_run marker — i.e. the current step's own words."""
    try:
        lines = jsonl.read_text(encoding="utf-8").splitlines()
    except Exception:
        return ""
    out: list[str] = []
    for l in lines:
        try:
            e = json.loads(l)
        except Exception:
            continue
        if e.get("type") == "hub_run":
            out = []
        elif e.get("type") == "assistant":
            out += [c.get("text") or "" for c in ((e.get("message") or {}).get("content") or []) if c.get("type") == "text"]
        else:
            t = (e.get("part") or {}).get("text", "")
            if t:
                out.append(t)
    return "\n".join(out).strip()[-tail:]


# ── which engine runs a mission ────────────────────────────────────────────
# The agent structure (roster, Viktor's plan, the private copy, checks, review, APPLY) is the same for every engine; each
# engine is only an adapter: opencode.py, claude_runtime.py, codex_runtime.py. Each has its own models (OpenCode: its
# providers, this computer's Ollama models and the free cloud ones; Claude Code and Codex: the ones your sign-in has).
RUNTIMES = ("opencode", "claude-code", "codex")
RUNTIME_ORDER = ("opencode", "claude-code", "codex")     # used when none is chosen, or the chosen one is not installed
_RUNTIME_NAME = {"opencode": "OpenCode", "claude-code": "Claude Code", "codex": "Codex"}


def runtime_installed(rt: str) -> bool:
    if rt == "opencode":
        return Path(OCM.OPENCODE_EXE).is_file()
    from .. import cli_tools as _CT
    return bool(_CT.find({"claude-code": "claude", "codex": "codex"}.get(rt, "")))


def pick_runtime(runtime: "str | None", model: "str | None") -> "tuple[str, str | None]":
    """The engine a mission runs on: the one asked for when it is installed, else the first installed one. A model id
    belongs to one engine, so it is dropped when the engine changes. Raises with what to install when none is here."""
    want = runtime if runtime in RUNTIMES else None
    if want and runtime_installed(want):
        return want, model
    for rt in RUNTIME_ORDER:
        if runtime_installed(rt):
            if want:
                logger.info("missions: %s is not installed - this mission runs on %s", _RUNTIME_NAME[want], _RUNTIME_NAME[rt])
            return rt, None
    raise RuntimeError("Missions need one agent engine, and none is installed: OpenCode, Claude Code or Codex. "
                       "Settings > Models & agents installs OpenCode and shows how to add the others.")


def runtime_choices() -> "list[dict]":
    """For the mission form: each engine, whether it is here, and its models. OpenCode's list is the existing one."""
    return [
        {"id": "opencode", "name": "OpenCode", "installed": runtime_installed("opencode"), "models": None,
         "note": "Your OpenCode providers, this computer's Ollama models and the free cloud models."},
        {"id": "claude-code", "name": "Claude Code", "installed": runtime_installed("claude-code"),
         "models": [{"id": "", "name": "Claude Code's default"}, {"id": "opus", "name": "Opus"},
                    {"id": "sonnet", "name": "Sonnet"}, {"id": "haiku", "name": "Haiku"}],
         "note": "Runs on your Claude sign-in. Same agents, same private copy, same review and APPLY."},
        {"id": "codex", "name": "Codex", "installed": runtime_installed("codex"),
         "models": [{"id": "", "name": "Codex's default (your Codex settings)"}],
         "note": "Runs on your Codex sign-in. Same agents, same private copy, same review and APPLY. Type a model id to pin one."},
    ]


@routes.get("/api/missions/runtimes")
async def api_runtimes(request: web.Request) -> web.Response:
    return web.json_response({"runtimes": runtime_choices(), "default": next((r["id"] for r in runtime_choices() if r["installed"]), None)})


# ── dispatch / run ────────────────────────────────────────────────────────
async def dispatch(project: dict, brief: str, agent: str, kind: str,
                   model: str | None = None, parent_id: str | None = None,
                   depends_on: list[str] | None = None,
                   agents: list[str] | None = None,
                   group_id: str | None = None,
                   runtime: str = "opencode", profile: str = "code",
                   reference: bool = False, autonomy: str = "plan") -> Mission:
    runtime, model = pick_runtime(runtime, model)          # whatever is installed, when the asked-for one is not
    mid = _new_id()
    src = Path(project["path"])
    if not src.is_dir():
        raise FileNotFoundError(f"project folder gone: {src}")
    mslug = f"{project['slug'][:32]}--{mid}"
    wt = await OCM._ensure_worktree(src, mslug)      # own private copy + branch agent/<mslug>

    m = Mission(id=mid, project_slug=project["slug"], project_path=str(src),
                project_name=project["name"], brief=brief, agent=agent, kind=kind,
                status="blocked" if depends_on else "running",
                runtime=runtime if runtime in RUNTIMES else "opencode",
                worktree=str(wt["worktree"]), branch=wt["branch"], base_branch=wt["base"],
                parent_id=parent_id, model=model, depends_on=list(depends_on or []),
                agents=list(agents or []), group_id=group_id,
                profile=profile if profile in agent_knowledge.profiles() else "code", reference=bool(reference),
                autonomy=autonomy if autonomy in ("ask", "plan", "auto") else "plan")
    S.m[mid] = m
    S.events[mid] = deque(maxlen=EVENT_KEEP)
    S.save(m)
    if m.status == "running":
        asyncio.create_task(_run_team(m) if kind == "team" else _run(m))
    return m


# ── auto-ingest: git URL → a hub-fronted app ──────────────────────────────
_INGEST_SCHEMA = '''{
  "id": "<kebab-case>", "name": "<Display Name>", "emoji": "<one emoji>",
  "cmd": ["$PYTHON", "app.py"], "port": 8110, "serve": "direct",
  "health_path": "/", "idle_minutes": 20,
  "install": ["$PYTHON", "-m", "pip", "install", "-r", "requirements.txt"],
  "env": {"HOST": "0.0.0.0", "PORT": "8110"}
}'''


async def _clone_for_ingest(url: str, slug: str, branch: str | None) -> dict:
    OCM.WORKTREES.mkdir(parents=True, exist_ok=True)
    wt = OCM.WORKTREES / slug
    if wt.exists():
        shutil.rmtree(wt, ignore_errors=True)
    args = ["clone", "--depth", "1"]
    if branch:
        args += ["--branch", branch]
    args += [url, str(wt)]
    rc, out = await OCM._git(OCM.WORKTREES, *args, timeout=240)
    if rc != 0 or not (wt / ".git").exists():
        raise RuntimeError(f"git clone failed: {(out or '')[-300:]}")
    _, b = await OCM._git(wt, "rev-parse", "--abbrev-ref", "HEAD")
    base = (b or "main").strip() or "main"
    wbranch = f"agent/{slug}"
    await OCM._git(wt, "checkout", "-b", wbranch)
    return {"worktree": wt, "branch": wbranch, "base": base}


# Folders that are never the answer and would crowd out the ones that are.
_LISTING_SKIP = {".git", ".ocdata", ".opencode", "node_modules", "__pycache__",
                 ".venv", "venv", "dist", "build", ".next", ".pytest_cache", ".idea",
                 # The hub's own scaffolding, and the files this very mission is
                 # meant to produce. Listing app-hub.json as one of "the app's
                 # files" invites the agent to conclude the job is already done.
                 "AGENTS.md", "opencode.json", "app-hub.json", "HUB_INGEST.md"}


def _folder_listing(folder: Path, limit: int = 60) -> str:
    """The folder as a tree the agent can read without calling a tool.

    Two levels: enough to show `web/app.py` or `src/index.js`, not so much that a
    big repo buries the entrypoint.
    """
    try:
        if not folder.is_dir():
            return ""
    except OSError:
        return ""
    lines: list[str] = []
    try:
        for child in sorted(folder.iterdir(), key=lambda p: (p.is_dir(), p.name.lower())):
            if len(lines) >= limit:
                lines.append("  ... (more)")
                break
            if child.name in _LISTING_SKIP or child.name.startswith("."):
                continue
            if child.is_dir():
                lines.append(f"  {child.name}/")
                try:
                    for sub_child in sorted(child.iterdir())[:8]:
                        if sub_child.name in _LISTING_SKIP or sub_child.name.startswith("."):
                            continue
                        lines.append(f"    {child.name}/{sub_child.name}"
                                     + ("/" if sub_child.is_dir() else ""))
                except OSError:
                    pass
            else:
                lines.append(f"  {child.name}")
    except OSError:
        return ""
    return "\n".join(lines)


def _shape_hint(folder: Path) -> str:
    """What the hub's own detector makes of it \u2014 stated, not guessed at."""
    try:
        from . import ingest_recipes as IR
        sig = IR.signature(folder)
    except Exception:
        return ""
    if sig.get("kind") in (None, "", "unknown"):
        return ""
    bits = [f'It looks like a **{sig["kind"]}** project']
    if sig.get("markers"):
        bits.append("(found " + ", ".join(f"`{m}`" for m in sig["markers"][:4]) + ")")
    if sig.get("entry"):
        bits.append(f'with `{sig["entry"]}` as the likely entrypoint')
    return " ".join(bits) + ". Confirm that by reading the files before you rely on it."


def _ingest_brief(url: str, id_hint: str, name: str | None, emoji: str | None,
                  is_local: bool = False, folder: Path | None = None) -> str:
    hint = []
    if name:
        hint.append(f'Use the name "{name}".')
    else:
        hint.append(f'Suggested id: "{id_hint}".')
    if emoji:
        hint.append(f'Use the emoji "{emoji}".')
    listing = _folder_listing(folder) if folder else ""
    shape = _shape_hint(folder) if folder else ""
    # Measured: without this, one run in three answered "no project files exist"
    # without ever listing the directory. The files are not in doubt, so they are
    # stated rather than left for the agent to discover.
    facts = ""
    if listing:
        facts = ("THE FOLDER CONTAINS (read any of these you need):\n" + listing + "\n\n"
                 + (shape + "\n\n" if shape else "")
                 + "These files exist. If you think the folder is empty, you are reading the "
                   "wrong path \u2014 re-read the one above rather than answering BLOCKED.\n\n")
    return (
        (f"This folder is an app already installed on this PC ({url}). Do NOT change it, "
         "do NOT install anything, and do NOT move it. Work out how to START it.\n\n"
         if is_local else f"This folder is a fresh clone of {url}. Onboard it as a hub app.\n\n")
        + facts
        + "Work out: framework · the one-shot install command · the argv command to "
        "run its web server (`$PYTHON` token for Python) · the PORT it listens on "
        "(if configurable, pick a free port in 8110-8199 and pin it) · a health "
        "path that returns 200. Make it bind 0.0.0.0 (via env/args) so the hub can "
        "reach it over the tailnet.\n\n"
        "Do NOT start its web server to verify — a compile/import check plus "
        "reading the entrypoint is enough (a running server blocks forever).\n\n"
        f"The command must run on THIS operating system ({platform.system()}). A Procfile "
        "is written for the deployment target, not for here: gunicorn and uwsgi are "
        "Unix-only and will not import on Windows. Prefer a platform-specific file the "
        "repo already ships (Procfile.windows, run.bat, a manage.py runserver task), "
        "otherwise the framework's own server — and say in HUB_INGEST.md which you chose "
        "and why.\n\n"
        "Write `app-hub.json` at the repo root (schema below; `serve` is always "
        '"direct") and `HUB_INGEST.md` (what it is, how it runs, the port, anything '
        "unusual — a DB, an API key, a build step). " + " ".join(hint) + "\n\n"
        f"SCHEMA:\n{_INGEST_SCHEMA}\n\n"
        "End `DONE:` with a one-line manifest summary, or `BLOCKED:` with exactly "
        "what's missing."
    )


async def dispatch_ingest(url: str, name: str | None = None, emoji: str | None = None,
                          branch: str | None = None) -> Mission:
    url = (url or "").strip()
    local = None
    if not re.match(r"^(https?://|git@)", url):
        # A path, not a URL: the app is already here. This is the common case —
        # wiring in something you built, not fetching something you have not.
        candidate = Path(url).expanduser()
        if not candidate.is_dir():
            raise ValueError("give an http(s):// or git@ URL, or a folder on this PC")
        local = candidate.resolve()
    if local is None:
        await NETGATE.acheck_url(url)          # a git address that points at this PC or its network is refused; clone it yourself and give the folder
    mid = _new_id()
    raw = (name or url.rstrip("/").split("/")[-1]).replace(".git", "")
    id_hint = re.sub(r"[^a-z0-9]+", "-", raw.lower()).strip("-") or "app"
    # A shape we have started before needs no model at all. This is the whole
    # point of a recipe: the second Django app costs seconds, not minutes.
    if local is not None:
        from . import ingest_recipes as IR
        sig = IR.signature(local)
        known = IR.find(sig)
        if known:
            taken = {int(a.get("port") or 0) for a in config.APPS.values()}
            man = IR.manifest_from(known, local, id_hint, name or id_hint, taken)
            if man:
                logger.info("ingest: recipe %s matched %s — no model call", known["id"], local)
                return await _register_from_recipe(m_id=mid, folder=local, manifest=man,
                                                   recipe_id=known["id"], emoji=emoji)
            logger.info("ingest: recipe matched but no free port; falling back to the agent")

    slug = f"ingest-{id_hint[:24]}--{mid}"
    if local is not None:
        # Examined in place. Nothing is copied, nothing is branched: the agent is
        # working out how to START this app, not changing it.
        wt = {"worktree": local, "branch": "", "base": ""}
    else:
        wt = await _clone_for_ingest(url, slug, (branch or "").strip() or None)
    m = Mission(id=mid, project_slug=id_hint, project_path=str(local) if local else url,
                project_name=(name or id_hint).strip() or id_hint,
                brief=_ingest_brief(url, id_hint, name, emoji, is_local=local is not None,
                                    folder=Path(local) if local else None),
                agent="scout", kind="ingest-app", status="running",
                worktree=str(wt["worktree"]), branch=wt["branch"], base_branch=wt["base"])
    S.m[mid] = m
    S.events[mid] = deque(maxlen=EVENT_KEEP)
    S.save(m)
    asyncio.create_task(_run(m))
    return m


async def _register_from_recipe(*, m_id: str, folder: Path, manifest: dict,
                                recipe_id: str, emoji: str | None) -> "Mission":
    """Wire the app in immediately, and leave a record that says how.

    Still a Mission, so it appears on the board and can be archived like anything
    else — but it arrives already applied, because nothing was guessed: the
    command came from a recipe that has worked twice on this shape.
    """
    from . import ingest_recipes as IR
    manifest = {**manifest, "emoji": emoji or manifest.get("emoji") or "\U0001F4E6"}
    entry = {
        "id": manifest["id"], "name": manifest["name"], "emoji": manifest["emoji"],
        "cwd": str(folder), "cmd": [str(a) for a in manifest["cmd"]],
        "port": int(manifest["port"]), "serve": manifest.get("serve") or "proxy",
        "base_path": f"/app/{manifest['id']}", "health_path": manifest.get("health_path") or "/",
        "idle_minutes": int(manifest.get("idle_minutes") or 20),
        "install": manifest.get("install"), "env": manifest.get("env") or {},
        "builtin": False, "source": str(folder), "hidden": False,
    }
    app_registry.add(entry)
    config.reload_apps()
    from ..supervisor import rebuild_app_procs   # local, as the agent path does
    rebuild_app_procs()
    IR.remember(IR.signature(folder), manifest, success=True)

    m = Mission(id=m_id, project_slug=manifest["id"], project_path=str(folder),
                project_name=manifest["name"],
                brief=f"Wired in {folder} using the learned recipe for this kind of app. "
                      f"No model was called.",
                agent="scout", kind="ingest-app", status="applied",
                worktree=str(folder), branch="", base_branch="")
    m.ended = time.time()
    S.m[m_id] = m
    S.events[m_id] = deque(maxlen=EVENT_KEEP)
    S.save(m)
    return m


# Install commands that need a lockfile, and what to fall back to without one.
# The agent is told this too, but a prompt is advice: an install command that
# cannot run registers the app and then fails the first time it is opened, which
# is a worse failure than refusing to register it at all.
_LOCKED_INSTALLS = {
    ("npm", "ci"): ("package-lock.json", ["npm", "install"]),
    ("pnpm", "install", "--frozen-lockfile"): ("pnpm-lock.yaml", ["pnpm", "install"]),
    ("yarn", "--frozen-lockfile"): ("yarn.lock", ["yarn"]),
    ("yarn", "install", "--frozen-lockfile"): ("yarn.lock", ["yarn", "install"]),
}


def _repair_manifest(path: Path, folder: Path) -> str:
    """Fix what we can prove is wrong, in the file itself. Returns a note, or ''."""
    try:
        man = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    note = _fix_lockfile_install(man, folder)
    if note:
        try:
            path.write_text(json.dumps(man, indent=2) + "\n", encoding="utf-8")
        except OSError:
            return ""
    return note


def _fix_lockfile_install(man: dict, folder: Path) -> str:
    """Swap a lockfile-only install for one that works here. Returns a note, or ''."""
    cmd = tuple(str(a) for a in (man.get("install") or []))
    rule = _LOCKED_INSTALLS.get(cmd)
    if not rule:
        return ""
    lockfile, fallback = rule
    if (folder / lockfile).is_file():
        return ""
    man["install"] = fallback
    return (f"install changed from `{' '.join(cmd)}` to `{' '.join(fallback)}`: "
            f"there is no {lockfile} in this project, so the original would have failed")


async def _apply_ingest(m: Mission) -> dict:
    """WIRE IN: read the agent's app-hub.json, copy the clone into
    hub/ingested_apps/<id>/, run its install once, register it."""
    wt = Path(m.worktree)
    mf = wt / "app-hub.json"
    if not mf.is_file():
        return {"ok": False, "reason": "the agent didn't write app-hub.json — open the transcript"}
    try:
        man = json.loads(mf.read_text(encoding="utf-8"))
    except Exception as exc:
        return {"ok": False, "reason": f"app-hub.json isn't valid JSON: {exc}"}
    aid = re.sub(r"[^a-z0-9-]+", "-", str(man.get("id") or m.project_slug).lower()).strip("-") or "app"
    if not man.get("cmd") or not man.get("port"):
        return {"ok": False, "reason": "the manifest is missing `cmd` or `port`"}
    if aid in config.APPS:
        return {"ok": False, "reason": f"an app '{aid}' is already wired in — remove it first"}

    # An app that was already on this PC stays where it is. Copying it into the
    # hub would fork it: you would edit one copy and run the other.
    in_place = not str(m.worktree).startswith(str(OCM.WORKTREES))
    if in_place:
        dest = Path(m.worktree)
    else:
        dest = app_registry.INGESTED / aid
        if dest.exists():
            shutil.rmtree(dest, ignore_errors=True)
        dest.parent.mkdir(parents=True, exist_ok=True)
    ignore = shutil.ignore_patterns(
        ".git", ".ocdata", ".opencode", "AGENTS.md", "opencode.json", "app-hub.json",
        "HUB_INGEST.md", ".agent-hub-base", ".agent-hub-origin",
        ".agent-hub-ready-to-push", "__pycache__", "*.pyc")
    if not in_place:
        await asyncio.get_running_loop().run_in_executor(
            None, lambda: shutil.copytree(wt, dest, ignore=ignore))

    entry = {
        "id": aid, "name": man.get("name") or m.project_name or aid,
        "emoji": man.get("emoji") or "\U0001F4E6",
        # Movie Clipper's shape: an absolute path to where the app really lives.
        "cwd": str(dest) if in_place else f"$HUB/ingested_apps/{aid}",
        "cmd": [str(a) for a in man["cmd"]], "port": int(man["port"]),
        "serve": man.get("serve") or "direct",
        "base_path": man.get("base_path") or f"/app/{aid}",
        "health_path": man.get("health_path") or "/",
        "idle_minutes": int(man.get("idle_minutes") or 20),
        "install": [str(a) for a in man["install"]] if man.get("install") else None,
        "env": {str(k): str(v) for k, v in (man.get("env") or {}).items()},
        "builtin": False, "source": m.project_path, "hidden": False,
    }
    if entry["install"]:
        icmd = [str(python_for("apps")) if a == "$PYTHON" else a for a in entry["install"]]
        # `npm` is `npm.CMD` on Windows and CreateProcess will not find it.
        icmd = RT.resolve_argv0(icmd)
        try:
            p = await asyncio.create_subprocess_exec(
                *icmd, cwd=str(dest), stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE)
            _, err = await asyncio.wait_for(p.communicate(), timeout=900)
            if p.returncode != 0:
                if not in_place:                      # never delete the user's own folder
                    shutil.rmtree(dest, ignore_errors=True)
                return {"ok": False, "reason": "install failed:\n"
                        + (err or b"").decode("utf-8", "replace")[-600:]}
            (dest / ".hub-installed").write_text("ok", encoding="utf-8")
        except Exception as exc:
            if not in_place:
                shutil.rmtree(dest, ignore_errors=True)
            return {"ok": False, "reason": f"install error: {exc}"}

    # What you APPLIED is, by definition, what worked on this shape. Keep it, so
    # the next app of the same shape costs no model call at all.
    try:
        from . import ingest_recipes as IR
        IR.remember(IR.signature(Path(m.worktree)), {**man, "id": aid}, success=True)
    except Exception as exc:                   # learning is a bonus, never a blocker
        logger.warning("ingest: could not save a recipe: %s", exc)

    app_registry.add(entry)
    config.reload_apps()
    try:
        from ..supervisor import rebuild_app_procs
        rebuild_app_procs()
    except Exception as exc:
        logger.warning("ingest %s: rebuild_app_procs failed: %s", m.id, exc)
    m.status = "applied"
    S.save(m)
    return {"ok": True, "app_id": aid, "serve": entry["serve"],
            "note": f"'{entry['name']}' wired in — open the hub menu and START it"}


def _attach_reference(wt: Path) -> None:
    """Copy the LLM Wiki (minus raw/) into `.hub-ref/wiki/` — a read-only-by-convention reference library
    the agents can cite. Excluded from the diff like other hub scaffolding. Idempotent."""
    dest = wt / ".hub-ref" / "wiki"
    if (dest / "index.md").is_file():
        return
    src = agent_knowledge.WIKI_ROOT
    if not src.is_dir():
        return
    shutil.copytree(src, dest, dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("raw", "*.canvas", ".obsidian", "*.png", "*.jpg", "*.webp"))


async def _prepare(m: Mission, wt: Path, data_dir: Path) -> None:
    """Persona files + autonomous opencode.json + AGENTS.md + resolved model,
    written once into the mission's private copy."""
    data_dir.mkdir(parents=True, exist_ok=True)
    if m.reference:
        try:
            await asyncio.get_running_loop().run_in_executor(None, _attach_reference, wt)
        except Exception as exc:
            logger.warning("missions %s: reference library not attached: %s", m.id, exc)
    roster = agent_knowledge.default_team().get("roster") or []
    names = list(dict.fromkeys(roster + list(agent_knowledge.UTILITY_AGENTS)))
    if m.runtime == "codex":
        return   # Codex has no agent files: the persona goes at the top of each brief (codex_runtime.brief_with_persona)
    if m.runtime == "claude-code":
        try:
            CRT.materialize_agents(wt, names, agent_knowledge._load_persona)
        except Exception as exc:
            logger.warning("missions %s: claude persona materialize failed: %s", m.id, exc)
        return   # opencode.json / AGENTS.md / model-resolve below are OpenCode-specific
    try:
        skill_allow = [k["name"] for k in agent_knowledge.relevant_skills(m.project_name, wt)]
    except Exception:
        skill_allow = []
    try:
        adir = wt / ".opencode" / "agent"
        adir.mkdir(parents=True, exist_ok=True)
        for nm in names:
            txt = agent_knowledge.render_agent_file(
                nm, subdir=f"agents/{nm}", roster=roster,
                base_branch=m.base_branch, slug=m.branch, mission=True, headless=True,
                skill_allow=skill_allow)
            if txt:
                (adir / f"{nm}.md").write_text(txt, encoding="utf-8")
    except Exception as exc:
        logger.warning("missions %s: persona materialize failed: %s", m.id, exc)

    try:
        base_cfg = json.loads(Path(OCM.OPENCODE_CONFIG).read_text(encoding="utf-8"))
    except Exception:
        base_cfg = {}
    try:
        cfg = agent_knowledge.apply_session_config(base_cfg, m.branch, wt)
    except Exception:
        cfg = base_cfg
    cfg["tools"] = {**(cfg.get("tools") or {}), "todowrite": False, "todoread": False}   # bookkeeping calls cost 10-50 s each
    cfg["permission"] = {"edit": "allow", "bash": "allow", "webfetch": "allow",
                         "skill": {"*": "deny", **{n: "allow" for n in skill_allow}}}
    want_model = m.model or agent_knowledge.model_chain(None, cfg.get("model"), brief=getattr(m, "brief", None))[0]      # measurements decide, not a constant
    try:
        known = await asyncio.get_running_loop().run_in_executor(None, OCM._known_models)
        got, note = OCM._resolve_model(want_model, known) if want_model else (want_model, None)
        if got and got != want_model:
            m.model_note = note
        m.model = got or want_model
        if m.model:
            cfg["model"] = m.model
    except Exception:
        m.model = want_model
    try:
        (wt / "opencode.json").write_text(json.dumps(cfg, indent=2), encoding="utf-8")
        (wt / "AGENTS.md").write_text(
            agent_knowledge.render_agents_md(m.branch, wt, mission=True), encoding="utf-8")
    except Exception:
        pass


def _path_with_python(env: dict) -> None:
    """Put the Hub's own Python (and its Scripts folder) on an agent's PATH, so `pytest` and `python` resolve in the
    agent's shell. They did not on 1 Nov: a mission wrote a correct test and then reported "pytest: command not found"."""
    here = os.path.dirname(sys.executable)
    extra = [d for d in (here, os.path.join(here, "Scripts")) if os.path.isdir(d)]
    cur = env.get("PATH") or env.get("Path") or ""
    have = {os.path.normcase(x) for x in cur.split(os.pathsep) if x}
    add = [d for d in extra if os.path.normcase(d) not in have]
    if add:
        env["PATH"] = os.pathsep.join(add + ([cur] if cur else []))


# OpenCode writes one JSON object per line, and a single tool result (a grep over a repository, a file read) can be several
# hundred KB. asyncio's default 64 KiB line limit made the reader raise "chunk is longer than limit", the loop quietly ended,
# nobody drained the pipe any more, and the agent hung on a full pipe until the stall timer killed it (the doctor, 2 Nov).
_PIPE_LIMIT = 32 * 1024 * 1024


async def _lines(stream):
    """Lines of a subprocess pipe; a line beyond even the big limit is skipped instead of ending the stream."""
    while True:
        try:
            raw = await stream.readline()
        except ValueError:
            logger.warning("missions: skipped an over-long line from the agent")
            continue
        if not raw:
            return
        yield raw



async def _stream_one(m: Mission, wt: Path, data_dir: Path, agent: str, brief: str,
                      *, phase: str = "") -> tuple[int, bool]:
    """One `opencode run` for `agent` in `wt`; stream its NDJSON into the mission;
    return (exit_code, saw_final_stop). Appends to mission.jsonl / mission.log."""
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["XDG_DATA_HOME"] = str(data_dir)
    env["OPENCODE_CONFIG"] = str(wt / "opencode.json")
    # So an agent can use the Hub it is running inside, instead of rebuilding
    # things the Hub already does. The token is scoped to the automatable
    # endpoints only - it cannot reach the power menu or the provider keys - and
    # the `agent-hub-api` skill, generated from the live routes, explains it.
    try:
        from . import capabilities as _C
        from ..config import HOST as _H, PORT as _P
        env["AGENTHUB_URL"] = f"http://{_H or '127.0.0.1'}:{_P}"
        env["AGENTHUB_TOKEN"] = _C._token()
    except Exception as exc:                      # a mission must still run without it
        logger.warning("missions: no hub token for this run: %s", exc)
    LLMK.inject(env)
    _path_with_python(env)

    cmd = [OCM.OPENCODE_EXE, "run", "--dir", str(wt), "--agent", agent, "--format", "json"]
    if m.model:
        cmd += ["-m", m.model]
    cmd.append(brief)
    logger.info("missions %s: %s%s  (%s)", m.id, agent,
                f" [{phase}]" if phase else "", brief[:70])
    jsonl = data_dir / "mission.jsonl"
    errlog = data_dir / "mission.log"
    _mark_run(jsonl, agent, m.model, phase, "opencode")
    _log_prompt(jsonl, f"(persona '{agent}' + project AGENTS.md, applied by OpenCode)", brief)
    try:
        errf = open(errlog, "a", encoding="utf-8")
    except Exception:
        errf = asyncio.subprocess.DEVNULL
    # stdin is closed on purpose: `opencode run` waits on an inherited stdin that never ends, and sits silent right
    # after "init" (30 Oct: hung with an inherited pipe, finished 3 of 3 with stdin closed).
    proc = await asyncio.create_subprocess_exec(
        *cmd, cwd=str(wt), env=env, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=errf, limit=_PIPE_LIMIT)
    _assign_to_job(proc.pid)
    m.pid = proc.pid
    S.procs[m.id] = proc

    # "last" = any output at all. "moved" = the agent actually did something.
    st = {"last": time.monotonic(), "moved": time.monotonic(), "stop": False, "got": False}

    mdl = m.model or ""
    local = mdl.startswith("ollama/")
    stall = LOCAL_STALL_SECS if local else STALL_SECS
    no_progress = LOCAL_NO_PROGRESS_SECS if local else NO_PROGRESS_SECS

    async def _quiet_killer() -> None:
        while proc.returncode is None:
            await asyncio.sleep(8)
            # A local model that has not produced a single event in FIRST_EVENT_SECS is not "re-reading a big prompt":
            # a working one answered its first step in seconds (30 Oct), and the one that never did cost 420 s.
            limit = FIRST_EVENT_SECS if (local and not st["got"]) else stall
            if not st["stop"] and time.monotonic() - st["last"] > limit:
                m.error = f"stalled: no response for {limit}s from {mdl} — failing over to the next model"
                S.events[m.id].append({"type": "error", "error": m.error})
                logger.warning("missions %s: %s", m.id, m.error)
                try:
                    proc.kill()
                except Exception:
                    pass
                return
            if not st["stop"] and time.monotonic() - st["moved"] > no_progress:
                waited = int(time.monotonic() - st["moved"])
                m.error = (f"stalled: {mdl} kept talking but did nothing for {waited}s "
                           f"— failing over to the next model")
                S.events[m.id].append({"type": "error", "error": m.error})
                logger.warning("missions %s: %s", m.id, m.error)
                try:
                    proc.kill()
                except Exception:
                    pass
                return
            if st["stop"] and time.monotonic() - st["last"] > QUIET_DONE_SECS:
                logger.info("missions %s: idle after stop — finishing", m.id)
                try:
                    proc.kill()
                except Exception:
                    pass
                return

    killer = asyncio.create_task(_quiet_killer())
    if phase:
        S.events[m.id].append({"type": "step_start", "part": {"phase": phase}})
    try:
        with open(jsonl, "a", encoding="utf-8") as jf:
            async for raw in _lines(proc.stdout):
                line = raw.decode("utf-8", "replace")
                jf.write(line)
                jf.flush()
                st["last"] = time.monotonic()
                st["got"] = True
                s = line.strip()
                if not s:
                    continue
                try:
                    ev = json.loads(s)
                except Exception:
                    continue
                S.events[m.id].append(ev)
                if not m.session_id:
                    p = ev.get("part") or {}
                    info = ev.get("info") or {}
                    sid = (ev.get("sessionID") or p.get("sessionID") or p.get("sessionId")
                           or info.get("sessionID") or info.get("id")
                           or (ev.get("properties") or {}).get("sessionID"))
                    if isinstance(sid, str) and sid:
                        m.session_id = sid
                if ev.get("type") == "error":
                    m.error = json.dumps(ev.get("error") or ev)[:400]
                    if "or newer is required" in m.error:
                        m.error = ("OpenCode is too old for the free tier (provider returned 426). Update it: "
                                   "setup banner -> Update OpenCode, or `npm install opencode-ai@latest` in the "
                                   "OpenCode folder. Raw: " + m.error[:200])
                # A move is a tool call or a finished step. Text and step_start are
                # the model thinking aloud, which is exactly what the old clock
                # mistook for health.
                if ev.get("type") in ("tool_use", "step_finish"):
                    st["moved"] = time.monotonic()
                if ev.get("type") == "step_finish" and (ev.get("part") or {}).get("reason") == "stop":
                    st["stop"] = True
    except Exception as exc:
        logger.info("missions %s: stream ended: %s", m.id, exc)

    rc = await proc.wait()
    killer.cancel()
    S.procs.pop(m.id, None)
    return rc, st["stop"]


async def _stream_one_claude(m: Mission, wt: Path, data_dir: Path, agent: str, brief: str,
                             *, phase: str = "") -> tuple[int, bool]:
    """The claude-code counterpart to `_stream_one` — same signature, same
    return contract, same S.events/mission.jsonl sink, so _finalize/diff/apply/
    discard/the SSE tail need no changes at all. See claude_runtime.py."""
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"

    model = m.model if m.model and "/" not in m.model else None   # skip opencode-shaped ids
    cmd = CRT.build_cmd(agent=agent, model=model)
    logger.info("missions %s: claude %s%s  (%s)", m.id, agent,
                f" [{phase}]" if phase else "", brief[:70])
    jsonl = data_dir / "mission.jsonl"
    errlog = data_dir / "mission.log"
    _mark_run(jsonl, agent, model or "claude default", phase, "claude-code")
    try:
        errf = open(errlog, "a", encoding="utf-8")
    except Exception:
        errf = asyncio.subprocess.DEVNULL
    proc = await asyncio.create_subprocess_exec(
        *cmd, cwd=str(wt), env=env, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=errf, limit=_PIPE_LIMIT)
    _assign_to_job(proc.pid)
    m.pid = proc.pid
    S.procs[m.id] = proc
    try:                                           # the brief goes in on stdin (see claude_runtime.build_cmd), then stdin closes
        proc.stdin.write(brief.encode("utf-8"))
        await proc.stdin.drain()
        proc.stdin.close()
    except (BrokenPipeError, ConnectionResetError, OSError):
        pass

    stop = False
    if phase:
        S.events[m.id].append({"type": "step_start", "part": {"phase": phase}})
    try:
        with open(jsonl, "a", encoding="utf-8") as jf:
            async for raw in _lines(proc.stdout):
                line = raw.decode("utf-8", "replace")
                jf.write(line)
                jf.flush()
                s = line.strip()
                if not s:
                    continue
                try:
                    ev = json.loads(s)
                except Exception:
                    continue
                S.events[m.id].append(ev)
                if not m.session_id:
                    sid = CRT.extract_session_id(ev)
                    if sid:
                        m.session_id = sid
                err = CRT.error_text(ev)
                if err:
                    m.error = err
                if CRT.is_stop_event(ev):
                    stop = True
    except Exception as exc:
        logger.info("missions %s: claude stream ended: %s", m.id, exc)

    rc = await proc.wait()
    S.procs.pop(m.id, None)
    return rc, stop


async def _stream_one_codex(m: Mission, wt: Path, data_dir: Path, agent: str, brief: str,
                            *, phase: str = "") -> tuple[int, bool]:
    """The Codex counterpart to `_stream_one_claude`: same return contract and the same event sink. Codex's own events are
    translated to the OpenCode shape the feed reads (codex_runtime.translate); the untouched ones go to codex.jsonl."""
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    model = m.model if m.model and "/" not in m.model else None   # skip opencode-shaped ids
    cmd = XRT.build_cmd(model=model)
    logger.info("missions %s: codex %s%s  (%s)", m.id, agent, f" [{phase}]" if phase else "", brief[:70])
    jsonl = data_dir / "mission.jsonl"
    raw_log = data_dir / "codex.jsonl"
    errlog = data_dir / "mission.log"
    _mark_run(jsonl, agent, model or "codex default", phase, "codex")
    try:
        errf = open(errlog, "a", encoding="utf-8")
    except Exception:
        errf = asyncio.subprocess.DEVNULL
    proc = await asyncio.create_subprocess_exec(
        *cmd, cwd=str(wt), env=env, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=errf, limit=_PIPE_LIMIT,
        creationflags=0x08000000 if os.name == "nt" else 0)
    _assign_to_job(proc.pid)
    m.pid = proc.pid
    S.procs[m.id] = proc
    try:
        proc.stdin.write(XRT.brief_with_persona(agent, brief, agent_knowledge._load_persona).encode("utf-8"))
        await proc.stdin.drain()
        proc.stdin.close()
    except (BrokenPipeError, ConnectionResetError, OSError):
        pass
    stop = False
    if phase:
        S.events[m.id].append({"type": "step_start", "part": {"phase": phase}})
    try:
        with open(jsonl, "a", encoding="utf-8") as jf, open(raw_log, "a", encoding="utf-8") as rf:
            async for raw in _lines(proc.stdout):
                line = raw.decode("utf-8", "replace")
                rf.write(line)
                rf.flush()
                try:
                    ev = json.loads(line.strip())
                except Exception:
                    continue
                if not isinstance(ev, dict):
                    continue
                for out in XRT.translate(ev):
                    jf.write(json.dumps(out) + "\n")
                    S.events[m.id].append(out)
                jf.flush()
                if not m.session_id:
                    sid = XRT.extract_session_id(ev)
                    if sid:
                        m.session_id = sid
                err = XRT.error_text(ev)
                if err:
                    m.error = err
                if XRT.is_stop_event(ev):
                    stop = True
    except Exception as exc:
        logger.info("missions %s: codex stream ended: %s", m.id, exc)
    rc = await proc.wait()
    S.procs.pop(m.id, None)
    return rc, stop


async def _stream_resilient_claude(m: Mission, wt: Path, data_dir: Path, agent: str, brief: str,
                                   *, phase: str = "") -> tuple[int, bool]:
    """`-p` mode is documented to exit on its own (unlike `opencode run`), and
    the Claude API doesn't have OpenCode Zen's free-tier flakiness — so this
    only retries the SAME call on a transient network blip, no cross-provider
    model-chain walk (that chain is OpenCode-model-shaped and meaningless
    here; the CLI's own --fallback-model would be the equivalent, not yet wired)."""
    rc, stop = 1, False
    for attempt in range(3):
        m.error = ""
        one = _stream_one_codex if m.runtime == "codex" else _stream_one_claude
        rc, stop = await one(m, wt, data_dir, agent, brief, phase=phase)
        if rc == 0 or stop:
            return rc, stop
        if not _looks_transient(m.error):
            return rc, stop
        if attempt < 2:
            wait = 3 * (attempt + 1) ** 2
            S.events[m.id].append({"type": "error", "error":
                f"{_RUNTIME_NAME.get(m.runtime, m.runtime)}: transient error — retrying in {wait}s ({attempt + 1}/2)"})
            await asyncio.sleep(wait)
    return rc, stop


# -- local model health ---------------------------------------------------------------------------------------------
# Measured 30 Oct on the RX 7700 XT: qwen3.6 crashes the model server on load, and gemma4:e4b-32k answers a request
# that carries tool definitions with nothing. A mission found that out by waiting 420 s per model, then walked on to
# a hosted one. So a local model is tried with one tiny tool-carrying request first (seconds), and a model that
# failed is remembered for a while and skipped. "Stay local" stops the chain from ever leaving the machine.
HEALTH_FILE = STATE / "model_health.json"
HEALTH_TTL = 6 * 3600
PREFLIGHT_SECS = 45
_PROBE_TOOL = [{"type": "function", "function": {"name": "write", "description": "Write a file",
                "parameters": {"type": "object", "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
                               "required": ["path", "content"]}}}]


def _is_local(model: str) -> bool:
    return (model or "").startswith("ollama/")


def _health() -> dict:
    try:
        return json.loads(HEALTH_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def model_bad(model: str) -> str:
    """Why this local model is being skipped, or "" if it is not."""
    row = _health().get(model)
    if row and time.time() - row.get("at", 0) < HEALTH_TTL:
        return str(row.get("why") or "failed a recent check")
    return ""


def mark_model(model: str, why: str = "") -> None:
    rows = _health()
    if why:
        rows[model] = {"why": why[:200], "at": time.time()}
    else:
        rows.pop(model, None)
    try:
        HEALTH_FILE.write_text(json.dumps(rows, indent=1), encoding="utf-8")
    except OSError:
        pass


def stay_local() -> bool:
    """The policy: missions never leave this machine's own models. Off unless the person switches it on."""
    try:
        return bool(json.loads((STATE / "mission_policy.json").read_text(encoding="utf-8")).get("stay_local"))
    except (OSError, ValueError):
        return False


@routes.get("/api/missions/policy")
async def api_policy(request: web.Request) -> web.Response:
    """Mission policy: stay_local (never leave this machine's own models) and the local models currently being skipped."""
    bad = {m: r for m, r in _health().items() if time.time() - r.get("at", 0) < HEALTH_TTL}
    return web.json_response({"stay_local": stay_local(), "skipped_models": bad})


@routes.post("/api/missions/policy")
async def api_policy_set(request: web.Request) -> web.Response:
    """{stay_local: bool, retry_model?: "ollama/..."} - retry_model clears that model's skip mark."""
    try:
        b = await request.json()
    except Exception:  # noqa: BLE001
        b = {}
    if "stay_local" in b:
        (STATE / "mission_policy.json").write_text(json.dumps({"stay_local": bool(b["stay_local"])}), encoding="utf-8")
    if b.get("retry_model"):
        mark_model(str(b["retry_model"]), "")
    return await api_policy(request)


async def preflight_local(model: str) -> str:
    """"" when the local model answers a tiny tool-carrying request within seconds, else what went wrong.

    A "soft:" answer means it ran but said nothing this time. gemma4:e4b-32k did that in one probe and then did
    real agent work by hand a minute later (30 Oct), so an empty answer is a warning, never a reason to skip.
    Crashes, refusals and silence are skipped.
    """
    name = model.split("/", 1)[1]
    body = {"model": name, "stream": False, "max_tokens": 120,
            "messages": [{"role": "user", "content": "Create hello.txt containing the word hi. Use the write tool."}],
            "tools": _PROBE_TOOL}
    body["max_tokens"] = 400

    async def go():
        import aiohttp
        async with aiohttp.ClientSession() as s:
            async with s.post("http://127.0.0.1:11434/v1/chat/completions", json=body) as r:
                text = await r.text()
                if r.status >= 400:
                    return f"the model server refused or crashed (HTTP {r.status}): {text[:120]}"
                try:
                    msg = json.loads(text)["choices"][0]["message"]
                except (ValueError, KeyError, IndexError):
                    return "the model gave an unreadable answer"
                if not msg.get("tool_calls") and not (msg.get("content") or "").strip():
                    return "soft: the model answered a tool request with nothing"
                return ""
    try:
        if not await _ensure_ollama():
            return "Ollama is not running and could not be started"
        return await asyncio.wait_for(go(), PREFLIGHT_SECS)
    except asyncio.TimeoutError:
        return f"the model did not answer a tiny request within {PREFLIGHT_SECS} s"
    except Exception as exc:  # noqa: BLE001
        return f"could not check the model: {str(exc)[:100]}"


async def _stream_resilient(m: Mission, wt: Path, data_dir: Path, agent: str, brief: str,
                            *, phase: str = "") -> tuple[int, bool]:
    """`_stream_one` wrapped in retry + model fallback. On a transient provider
    error (502 / overloaded / idle-timeout) it retries the same model twice with
    backoff, then walks the model chain. A real (code) failure returns straight
    away — no point retrying that."""
    m.phase_started = time.time()
    if m.runtime in ("claude-code", "codex"):                   # one adapter each; the same retry rules
        return await _stream_resilient_claude(m, wt, data_dir, agent, brief, phase=phase)
    try:
        ws_model = json.loads(Path(OCM.OPENCODE_CONFIG).read_text(encoding="utf-8")).get("model")
    except Exception:
        ws_model = None
    chain = agent_knowledge.model_chain(m.model or None, ws_model, brief=getattr(m, "brief", None))
    if stay_local():
        chain = [x for x in chain if _is_local(x)]
        if not chain:
            m.error = "stay-local is on and no local model is in this mission's list"
            S.events[m.id].append({"type": "error", "error": m.error})
            return 1, False
    rc, stop = 1, False
    tried = 0
    for ci, model in enumerate(chain):
        if _is_local(model):
            why = model_bad(model)
            if not why:
                why = await preflight_local(model)
                if why.startswith("soft:"):
                    S.events[m.id].append({"type": "error", "error": f"warning, {model}: {why[5:].strip()}; trying it anyway"})
                    why = ""
                elif why:
                    mark_model(model, why)
            if why:
                S.events[m.id].append({"type": "error", "error": f"skipping {model}: {why}"})
                logger.warning("missions %s: skipping %s: %s", m.id, model, why)
                m.error = f"skipped {model}: {why}"
                continue
        tried += 1
        m.model = model
        if ci > 0:
            S.events[m.id].append({"type": "error",
                                   "error": f"→ falling back to {model}"})
            m.model_note = f"fell back to {model} after a provider error"
        for attempt in range(3):
            m.error = ""
            rc, stop = await _stream_one(m, wt, data_dir, agent, brief, phase=phase)
            if rc == 0 or stop:
                return rc, stop
            if m.id in S.timeouts:
                return rc, stop                       # the watchdog killed this step — don't retry another 30 min
            if (m.error or "").startswith("stalled"):
                if _is_local(model) and f"no response for {FIRST_EVENT_SECS}s" in m.error and attempt < 1:
                    # Silent from the very first step - seen in 2 of 5 runs of the same model that otherwise worked
                    # (30 Oct), cause not found. One more go costs two minutes; moving on loses a working model.
                    S.events[m.id].append({"type": "error", "error": f"{model}: no first answer, trying it once more"})
                    continue
                if _is_local(model) and f"no response for {FIRST_EVENT_SECS}s" not in m.error:
                    mark_model(model, m.error)
                break                                 # this model stopped answering — next model, don't re-wait on it
            tail = ""
            try:
                tail = (data_dir / "mission.log").read_text(encoding="utf-8")[-800:]
            except Exception:
                pass
            if not _looks_transient(f"{m.error} {tail}"):
                return rc, stop                       # genuine failure — stop here
            if attempt < 2:
                wait = 3 * (attempt + 1) ** 2         # 3s, 12s
                S.events[m.id].append({"type": "error", "error":
                    f"{model}: transient error — retrying in {wait}s ({attempt + 1}/2)"})
                await asyncio.sleep(wait)
    return rc, stop


async def _repo_map(wt: Path, limit: int = 60) -> str:
    """The project's file list, handed to the agent up front. Free/local models
    burned whole missions `glob`/`ls`/`find`-ing for a file that wasn't there —
    an explicit list (or an explicit "empty project") ends that search."""
    rc, out = await OCM._git(wt, "ls-files")
    files = [f.strip().strip('"') for f in (out or "").splitlines()
             if rc == 0 and f.strip() and not OCM.ak_status._is_scaffolding(f.strip().strip('"'))]
    if not files:
        return "PROJECT FILES: (none — this project is empty; nothing exists yet.)"
    shown = files[:limit]
    more = f"\n… and {len(files) - limit} more" if len(files) > limit else ""
    return "PROJECT FILES (everything that exists):\n" + "\n".join(shown) + more


async def _with_repo_map(wt: Path, brief: str) -> str:
    return (f"{brief}\n\n---\n{await _repo_map(wt)}\n"
            "If a file the task refers to is NOT listed above it does not exist: create it "
            "if the task is to build it, otherwise end with `BLOCKED: <file> does not exist`. "
            "Do not search outside this folder.")


def _run_checks_sync(wt: Path, changed: list[dict]) -> dict | None:
    """Deterministic checks the HUB runs after an agent finishes (so reliability
    doesn't depend on a weak model remembering to test): byte-compile every changed
    .py, then run the project's tests if it has any. None = nothing to check."""
    py = [c["path"] for c in changed if str(c.get("path", "")).endswith(".py") and c.get("status") != "D"]
    if not py:
        return None
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"

    def _run(args: list[str], timeout: int) -> tuple[int, str]:
        try:
            r = subprocess.run(args, cwd=str(wt), env=env, capture_output=True, text=True, timeout=timeout)
            return r.returncode, ((r.stdout or "") + (r.stderr or "")).strip()
        except subprocess.TimeoutExpired as exc:
            part = ""
            for chunk in (exc.stdout, exc.stderr):
                if chunk:
                    part += chunk.decode("utf-8", "replace") if isinstance(chunk, bytes) else chunk
            return 1, (f"timed out after {timeout}s — the code or a test hangs (infinite loop / waits for input).\n"
                       + part.strip()[-900:])
        except Exception as exc:
            return 1, str(exc)

    rc, out = _run([str(python_for("apps")), "-m", "py_compile", *py], 30)
    if rc != 0:
        return {"ok": False, "step": "compile", "output": out[-1500:]}
    has_tests = any(p.name.startswith("test_") or p.name.endswith("_test.py")
                    for p in wt.rglob("*.py") if ".ocdata" not in p.parts and ".git" not in p.parts)
    if not has_tests:
        return {"ok": True, "step": "compile", "output": f"{len(py)} file(s) compile"}
    pyt = [str(python_for("apps")), "-m", "pytest", "-q", "--no-header", "-p", "no:cacheprovider", "-rf", "--maxfail=15",
           "-o", "faulthandler_timeout=12"]                  # a hang dumps its stack after 12s so the fixer sees WHERE
    rc, out = _run(pyt, 45)
    if rc == 5:                                   # pytest: no tests collected
        return {"ok": True, "step": "compile", "output": "compiles; no runnable tests found"}
    if rc != 0:
        # A project that was already red must not send the agent after tests it did not break: only tests that pass on the
        # code as it was before this change, and fail now, count (the Hub's own release tests fail on this PC, and the
        # doctor spent two fix rounds, eight minutes, chasing them).
        failed = set(re.findall(r"^FAILED (\S+)", out, re.M))
        if failed:
            before = _failing_before_the_change(wt, sorted(failed), pyt[:3])
            if before is not None and not (failed - before):
                return {"ok": True, "step": "tests", "output": f"{len(failed)} test(s) were already failing before this change "
                        f"(not caused by it): " + ", ".join(sorted(failed))[:600]}
    return {"ok": rc == 0, "step": "tests", "output": out[-1500:]}


def _failing_before_the_change(wt: Path, ids: list[str], py: list[str]) -> "set[str] | None":
    """Of these test ids, which also fail on the committed code (HEAD) of this worktree? None = could not tell."""
    import tarfile
    import tempfile
    tmp = Path(tempfile.mkdtemp(prefix="hub-base-"))
    try:
        tar = tmp / "base.tar"
        r = subprocess.run(["git", "-C", str(wt), "archive", "--format=tar", "-o", str(tar), "HEAD"], capture_output=True, timeout=60)
        if r.returncode != 0:
            return None
        src = tmp / "src"
        src.mkdir()
        with tarfile.open(tar) as tf:
            tf.extractall(src, **({"filter": "data"} if hasattr(tarfile, "data_filter") else {}))
        env = os.environ.copy()
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        r = subprocess.run([*py, "-q", "--no-header", "-p", "no:cacheprovider", "-rf", *ids], cwd=str(src), env=env,
                           capture_output=True, text=True, timeout=60)
        return set(re.findall(r"^FAILED (\S+)", (r.stdout or "") + (r.stderr or ""), re.M))
    except Exception:  # noqa: BLE001
        return None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


_PLACEHOLDER_RE = re.compile(
    r"lorem ipsum|\[(?:your|company|brand|insert|name|tbd|todo|placeholder)[^\]\n]{0,40}\]|\{\{[^}\n]+\}\}|\bTODO\b|\bTBD\b|\bXXX\b", re.I)
_CHATTER_RE = re.compile(r"^\s*(sure|certainly|of course|absolutely|okay|here(?:'s| is| are))\b[,! ]", re.I)
_CHANNELS = [(re.compile(r"\b(?:x|twitter|tweet)\b", re.I), 280, "X/Twitter"),
             (re.compile(r"linkedin", re.I), 3000, "LinkedIn"),
             (re.compile(r"instagram|\big\b", re.I), 2200, "Instagram")]
_DOC_EXT = {".md", ".txt", ".html", ".svg"}


def _brand_avoid(wt: Path) -> list[str]:
    """Phrases under an 'Avoid' heading in the project's brand.md."""
    try:
        lines = (wt / "brand.md").read_text(encoding="utf-8").splitlines()
    except Exception:
        return []
    out, on = [], False
    for l in lines:
        if l.lstrip().startswith("#"):
            on = "avoid" in l.lower()
        elif on and l.strip().startswith(("-", "*")):
            ph = l.strip().lstrip("-* ").strip().strip("\"'`").lower()
            if ph:
                out.append(ph)
    return out


def _run_docs_checks_sync(wt: Path, changed: list[dict]) -> dict | None:
    """Deterministic checks for non-code deliverables (the pytest of content work): empty files,
    placeholders, leftover assistant chatter, channel length limits, the brand 'Avoid' list, and
    designs that were never rendered to PNG. None when nothing reviewable changed."""
    files = [f["path"] for f in changed if Path(f["path"]).suffix.lower() in _DOC_EXT
             and not f["path"].replace("\\", "/").startswith("shared/") and f["path"] != "brand.md"]
    if not files:
        return None
    avoid = _brand_avoid(wt)
    issues: list[str] = []
    for rel in files:
        fp = wt / rel
        try:
            txt = fp.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        if len(txt.strip()) < 20:
            issues.append(f"{rel}: empty or near-empty")
            continue
        if fp.suffix.lower() == ".html" and "design" in Path(rel).parts and not fp.with_suffix(".png").is_file():
            issues.append(f"{rel}: designed but never rendered — run the render tool to produce {fp.with_suffix('.png').name}")
        first = next((l for l in txt.splitlines() if l.strip()), "")
        if _CHATTER_RE.match(first):
            issues.append(f"{rel}: starts with assistant chatter ({first[:40]!r})")
        for mt in list(_PLACEHOLDER_RE.finditer(txt))[:3]:
            issues.append(f"{rel}: placeholder text {mt.group(0)[:30]!r}")
        low = txt.lower()
        for ph in avoid:
            if ph in low:
                issues.append(f"{rel}: uses brand-avoid phrase {ph!r}")
        if fp.suffix.lower() == ".md":
            for sec in re.split(r"(?m)^(?=## )", txt):
                head = sec.splitlines()[0] if sec.strip() else ""
                if not head.startswith("## "):
                    continue
                body = "\n".join(l for l in sec.splitlines()[1:] if not re.match(r"\s*(CTA|chars?|characters?|count)\b", l, re.I)).strip()
                for rx, lim, nm in _CHANNELS:
                    if rx.search(head) and len(body) > lim:
                        issues.append(f"{rel}: '{head[3:50]}' is {len(body)} chars — {nm} limit is {lim}")
                        break
    if not issues:
        return {"ok": True, "step": "content", "output": f"{len(files)} file(s) checked: no placeholders, limits ok"}
    return {"ok": False, "step": "content", "output": "\n".join(issues[:14])}


async def _check_and_fix(m: Mission, wt: Path, data_dir: Path, *, tries: int = 2,
                         fix_agent: str | None = None) -> None:
    """Run the hub's checks; on failure feed the output back to a coder agent and
    re-check (max `tries` fix rounds). Result lands in `m.verify` and the feed."""
    if m.kind == "orchestrator" and not m.plan:
        return
    loop = asyncio.get_running_loop()
    attempts = 0
    res = None
    for round_ in range(tries + 1):
        try:
            changed = await OCM.ak_status.worktree_changed_files(wt)
        except Exception:
            changed = []
        gate = agent_knowledge.profiles().get(m.profile, {}).get("gate", "code")
        res = await loop.run_in_executor(None, (_run_docs_checks_sync if gate == "content" else _run_checks_sync), wt, changed)
        if res is None:
            m.verify = None
            return
        S.events[m.id].append({"type": "step_start", "part": {"phase": f"hub check: {res['step']} "
                               f"{'ok' if res['ok'] else 'FAILED'}"}})
        if res["ok"] or round_ == tries:
            break
        attempts += 1
        fixer = fix_agent or (m.agent if m.agent in ("coder", "tester") else "coder")
        fix_brief = (f"{m.brief}\n\n---\nAUTOMATED CHECK FAILED ({res['step']}). The hub ran the project's "
                     f"checks after your work:\n{res['output']}\n\nFix the problem in the EXISTING files "
                     f"(do not start over), then end with DONE:.")
        S.events[m.id].append({"type": "error", "error": f"hub check failed ({res['step']}) — asking "
                               f"{fixer} to fix it ({attempts}/{tries})"})
        m.error = ""
        await _call_step(m, {"id": "fix", "agent": fixer}, wt, data_dir, data_dir / "mission.jsonl", fix_brief,
                         f"fix {attempts}/{tries} · {fixer}")
    m.verify = {**(res or {}), "attempts": attempts + int((m.verify or {}).get("attempts") or 0)}   # cumulative across gate runs
    try:                                    # the project's own tests are the judge: this is what lets a poor local record change the next choice
        from ..agent_knowledge import model_stats as _MS
        secs, used = _tm(m)
        from .. import agent_knowledge as _AK
        _MS.record(used, bool((res or {}).get("ok")), secs, len(m.brief), m.id, sampling=_AK.sampling_of(m.agent or "coder"))
    except Exception:
        pass
    S.save(m)


def _decision_log() -> Path:
    return MISSIONS_DIR / "decisions.jsonl"


def _shadow(m: Mission) -> None:
    """Record what the deterministic judge says about a finished mission, so its agreement with the user's later choice can be measured."""
    try:
        verdict = next((x.get("verdict") for x in reversed(m.plan or []) if x.get("verdict")), None)
        state = {"verify": m.verify, "changed": len(m.changed_files or []), "verdict": verdict, "brief": (m.brief or "")[:400]}
        DEC.record(_decision_log(), m.id, "finish", DEC._decide_rules(state, DEC.REVIEW_QUESTIONS))
    except Exception:
        pass


# Files an agent is told to leave an answer in, most explicit first.
_ANSWER_FILES = ("ANSWER.md", "answer.md", "ANSWER.txt", "answer.txt", "FINDINGS.md")
# The researcher agent is told to write `shared/RESEARCH-<topic>.md`. That was not
# in the list above, so its answer was never found and the board fell back to the
# tail of the transcript, which is usually just "DONE: <path>".
_ANSWER_GLOBS = ("shared/RESEARCH-*.md", "shared/ANSWER*.md")


def _mission_answer(wt: Path, data_dir: Path) -> str:
    """The mission's answer in words: a written answer file, else what it said.

    Looked for in that order because a file is deliberate - the agent chose to
    write it - while the transcript tail is a best effort at the same thing.
    """
    for name in _ANSWER_FILES:
        try:
            f = wt / name
            if f.is_file():
                text = f.read_text(encoding="utf-8", errors="replace").strip()
                if text:
                    return text[:8000]
        except OSError:
            continue
    for pattern in _ANSWER_GLOBS:
        try:
            newest = sorted(wt.glob(pattern), key=lambda f: f.stat().st_mtime, reverse=True)
            if newest:
                text = newest[0].read_text(encoding="utf-8", errors="replace").strip()
                if text:
                    return text[:8000]
        except OSError:
            continue
    try:
        jsonl = next(iter(sorted(data_dir.rglob("*.jsonl"))), None)
    except Exception:
        jsonl = None
    return _segment_text(jsonl)[:8000] if jsonl else ""


def _answers_note(m: Mission) -> str:
    """The answers already given, appended to a brief.

    Without this a single agent that asked a question was re-run with the same
    brief and no sight of the reply, so it could only ask again.
    """
    if not m.answers:
        return ""
    lines = chr(10).join(f"- {a.get('q', '')} -> {a.get('a', '')}" for a in m.answers if a.get("a"))
    if not lines:
        return ""
    return (chr(10) * 2 + "---" + chr(10)
            + "ANSWERED ALREADY (do not ask these again):" + chr(10) + lines)


async def _finalize(m: Mission, wt: Path, data_dir: Path, rc: int, stop: bool) -> None:
    async with S.lock(m.id):
        m.exit_code = rc
        m.ended = time.time()
        try:
            m.changed_files = await OCM.ak_status.worktree_changed_files(wt)
        except Exception:
            pass
        if not m.answer:
            try:
                m.answer = _mission_answer(wt, data_dir)
            except Exception as exc:
                logger.info("missions %s: could not read an answer: %s", m.id, exc)
        try:                                       # R8c + R8d: score the result without any grading and update the tally for the agent's role (shadow unless you chose apply)
            from ..yard import presets as _PRE
            _PRE.note_mission(m)
        except Exception:  # noqa: BLE001
            pass
        # `_questions_from_jsonl` was only ever consulted for the orchestrator, so
        # a single agent that asked something had its question silently dropped
        # and the mission went to review as though it had decided for itself.
        if m.status == "running" and m.kind != "orchestrator" and not m.answers:
            try:
                asked = _questions_from_jsonl(next(iter(sorted(data_dir.rglob("*.jsonl"))), Path()))
            except Exception:
                asked = []
            if asked and not m.changed_files:
                m.questions, m.status, m.ended = asked, "needs_input", None
                S.save(m)
                return
            if asked:
                # It asked AND produced work: the work is reviewable, but the
                # question must not vanish just because something came out.
                m.questions = asked
        if m.status == "running":
            if rc == 0 or stop:
                m.status = "awaiting_review"
            elif m.changed_files:
                # it produced work and THEN errored (doom-loop guard, denied tool, ...) — that
                # work is reviewable; "failed" would hide APPLY.
                m.status = "awaiting_review"
                m.model_note = m.model_note or "ended with an error after producing changes — review the diff before APPLY"
            else:
                m.status = "failed"
                if not m.error:
                    try:
                        m.error = (data_dir / "mission.log").read_text(encoding="utf-8")[-400:]
                    except Exception:
                        m.error = f"exit {rc}"
        # An ingest's whole deliverable is app-hub.json. Without it there is
        # nothing to review and APPLY can only refuse, so calling it "awaiting
        # review" sends the user to an empty screen to find that out. Seen for
        # real: a model answered BLOCKED on its first tool call, never listing
        # the folder, and the mission still looked finished.
        if m.kind == "ingest-app" and m.status == "awaiting_review"                 and not (wt / "app-hub.json").is_file():
            m.status = "failed"
            m.error = m.error or _last_words(data_dir) or                 "the agent finished without writing app-hub.json, so there is nothing to wire in"
        elif m.kind == "ingest-app" and m.status == "awaiting_review":
            # Correct the manifest now, not at APPLY: what you read on the review
            # screen has to be what actually runs.
            note = _repair_manifest(wt / "app-hub.json", Path(m.project_path))
            if note:
                m.model_note = ((m.model_note + " · ") if m.model_note else "") + note
                logger.info("missions %s: %s", m.id, note)
        if m.status == "awaiting_review":
            _shadow(m)
        S.save(m)


def _last_words(data_dir: Path) -> str:
    """The agent's final message, for an error the user can actually act on."""
    try:
        lines = (data_dir / "mission.jsonl").read_text(encoding="utf-8").splitlines()
    except OSError:
        return ""
    for line in reversed(lines):
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if d.get("type") == "text":
            text = ((d.get("part") or {}).get("text") or "").strip()
            if text:
                return text[:400]
    return ""


_IDLE_NUDGE = (
    "\n\n---\nYou ended your turn WITHOUT changing any files. Do not describe or plan the work — do it "
    "now: call the write/edit tool to create or modify the files the task requires, run a quick check if "
    "you can, then end with DONE:. If it truly cannot be done, end with BLOCKED: and the reason.")


async def _ensure_progress(m: Mission, wt: Path, data_dir: Path, agent: str,
                           rc: int, stop: bool, tries: int = 2, *, brief: str | None = None,
                           active: bool = False) -> tuple[int, bool]:
    """Free/small models sometimes 'finish' after announcing a plan and never touch a file
    (seen live: nemotron-lightning stopped after 50 output tokens). If the agent ended
    cleanly with zero changes and did not say BLOCKED, nudge it to actually do the work."""
    if (m.kind == "orchestrator" and not active) or not (rc == 0 or stop):
        return rc, stop
    jsonl = data_dir / "mission.jsonl"
    for i in range(tries):
        try:
            changed = await OCM.ak_status.worktree_changed_files(wt)
        except Exception:
            changed = []
        if changed or re.search(r"\bBLOCKED\s*:", _jsonl_text(jsonl)[-2500:]):
            break
        S.events[m.id].append({"type": "error", "error": f"{agent} ended without changing any files — "
                               f"nudging it to do the work ({i + 1}/{tries})"})
        rc, stop = await _stream_resilient(m, wt, data_dir, agent,
                                           await _with_repo_map(wt, (brief or m.brief) + _IDLE_NUDGE),
                                           phase=f"nudge {i + 1}/{tries} · {agent}")
        if not (rc == 0 or stop):
            break
    return rc, stop


_PLAN_NUDGE = (
    "\n\n---\nYour previous reply contained NO plan block. You are the orchestrator: you have NO write "
    "access outside shared/ (by design) and must not write or draft the implementation yourself. Reply "
    "now with ONLY one fenced ```json block of exactly this form — 2 to 6 self-contained sub-briefs, each "
    "`agent` one of the agent names listed in your request:\n"
    '```json\n{"missions":[{"id":"m1","agent":"coder","project":"same","brief":"...","depends_on":[]},'
    '{"id":"m2","agent":"tester","project":"same","brief":"...","depends_on":["m1"]}]}\n```\nNo other text.')


async def _run(m: Mission) -> None:
    """Run a mission; whatever goes wrong, it ends up `failed` with the reason, never `running` forever.
    (An opencode that could not be started raised out of a background task nobody awaits, and the mission, and the doctor
    block that follows it, said "working" indefinitely.)"""
    try:
        await _run_inner(m)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.exception("missions %s: run crashed", m.id)
        S.procs.pop(m.id, None)
        m.status, m.error = "failed", f"could not run: {type(exc).__name__}: {exc}"[:400]
        try:
            S.events[m.id].append({"type": "error", "error": m.error})
            S.save(m)
        except Exception:  # noqa: BLE001
            logger.exception("missions %s: could not record the failure", m.id)


async def _run_inner(m: Mission) -> None:
    async with S.lock(m.id):
        if m.status not in ("running", "queued"):
            return
        m.status = "running"
        wt = Path(m.worktree)
        data_dir = wt / ".ocdata"
        await _prepare(m, wt, data_dir)
        S.save(m)

    # The default model in the hub is reached THROUGH Ollama (this PC's own
    # model), so a mission launched on a cold Ollama died with an opaque
    # "Cannot connect to API" thrown from inside OpenCode. The direct-call path
    # has started it on demand for a while; this path never did.
    if not str(m.model or "").startswith(("opencode/", "anthropic/", "openai/")):
        if not await _ensure_ollama():
            logger.warning("mission %s: Ollama did not come up; the run may not reach its model", m.id)

    jsonl = data_dir / "mission.jsonl"
    if m.kind == "orchestrator":
        await _run_orchestrator(m, wt, data_dir, jsonl)
        return
    rc, stop = await _stream_resilient(m, wt, data_dir, m.agent, await _with_repo_map(wt, m.brief))
    rc, stop = await _ensure_progress(m, wt, data_dir, m.agent, rc, stop)
    if rc == 0 or stop:
        await _check_and_fix(m, wt, data_dir)
    await _finalize(m, wt, data_dir, rc, stop)


_REF_NOTE = ("REFERENCE LIBRARY: the LLM Wiki is copied at `.hub-ref/wiki/` (start with `index.md`; cite pages as "
             "[[name]]). Read it only if the task needs background.")


def _orch_brief(m: Mission) -> str:
    out = m.brief
    if m.answers:
        lines = "\n".join(f"- {a.get('q', '')}  →  {a.get('a', '')}" for a in m.answers)
        out += (f"\n\n---\nYOUR CLARIFYING QUESTIONS WERE ANSWERED BY THE USER:\n{lines}\n"
                "Do NOT ask further questions. Write the plan now.")
    if m.autonomy == "ask" and not m.answers:
        out += ("\n\n---\nAUTONOMY: ASK FIRST. The user wants to be asked before you plan: reply with 1-3 short clarifying "
                "questions (2-4 options each and a default). Do not write the plan yet.")
    prof = agent_knowledge.profiles().get(m.profile, {})
    out += (f"\n\n---\nWORK TYPE: {prof.get('label', m.profile)}. AGENTS YOU MAY PUT IN THE PLAN "
            f"(use these exact names):\n{agent_menu_for(m)}")
    if m.reference:
        out += "\n" + _REF_NOTE
    return out


def agent_menu_for(m: "Mission") -> str:
    return agent_knowledge.agent_menu(_allowed_agents(m))


DIRECT_PLANNER = True          # the orchestrator is ONE model call (no tool loop); tests switch this off
PLANNER_SYSTEM = """You are the ORCHESTRATOR of a team of AI agents. You do not do the work and you have no tools: you read the
request and reply with ONE JSON object and nothing else.

Case A — the request is too vague to plan well (e.g. "build a calculator": CLI, web or desktop? which operations?), and the user has
not answered yet: {"questions":[{"q":"Which interface?","why":"decides which files exist","options":["CLI","Web page","Desktop GUI"],"default":"CLI"}]}
  Max 3 questions, 2-4 short options each, a recommended `default`. Never ask when the request is clear or answers were already given.

Case B — otherwise, the plan: {"missions":[{"id":"m1","agent":"<exact name from the list>","project":"same","brief":"...","depends_on":[]},
  {"id":"m2","agent":"...","project":"same","brief":"...","depends_on":[]},
  {"id":"m3","agent":"<a reviewer>","project":"same","brief":"...","depends_on":["m1","m2"]}]}
  (m1 and m2 run in parallel; m3 reviews both.)
  - 2 to 6 steps in ONE shared working folder. Steps with the same `depends_on` run IN PARALLEL as one batch, and everything a batch
    produced is handed to the next stage together. USE THAT: independent work is a batch — e.g. the code and its tests written from the
    same spec, several documents, copy + visuals, research + outline — and a reviewer comes last, depending on ALL of them.
    Only chain steps (`depends_on`) when one truly needs the other's output. Parallel steps must not write the same file, and each
    of their briefs must state the exact file names / function names / interface they share.
  - Each brief is self-contained: the exact files to create/change, the constraints from the request, and what "done" looks like.
  - Pick the agent whose description fits the sub-task. End non-trivial work with a reviewing agent (reviewer / editor /
    compliance-reviewer). The hub runs compile/tests/content checks itself before the reviewer — never plan a "run the tests" step.
  - `project` is always "same".
Output only the JSON object."""


# Where the Ollama desktop app lives on this OS (Windows: per-user install; macOS: the app bundle).
_OLLAMA_APP = (Path("/Applications/Ollama.app") if sys.platform == "darwin"
               else Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Ollama" / "ollama app.exe")
_ollama_starting: asyncio.Lock | None = None
# Set only when *this hub* launched Ollama. The idle-stop below will only ever
# stop an Ollama that this process started: one you opened yourself is yours.
_ollama_hub_started: "float | None" = None
_ollama_last_use: float = 0.0
OLLAMA_IDLE_MIN = float(os.environ.get("HUB_OLLAMA_IDLE_MIN", "10"))   # 0 turns it off


def touch_ollama() -> None:
    """Note that something just used the local model."""
    global _ollama_last_use
    _ollama_last_use = time.time()


def ollama_idle_stop_due(now: "float | None" = None) -> bool:
    """Whether the Ollama this hub started has been unused long enough to stop.

    Not while any mission is running or queued, because every default model the
    hub uses goes through Ollama. Not at all for one the hub did not start.
    """
    if OLLAMA_IDLE_MIN <= 0 or _ollama_hub_started is None:
        return False
    now = now or time.time()
    if any(m.status in ("running", "queued", "blocked") for m in S.m.values()):
        return False
    last = max(_ollama_hub_started, _ollama_last_use,
               max((m.ended or 0 for m in S.m.values()), default=0))
    return (now - last) >= OLLAMA_IDLE_MIN * 60


async def stop_ollama_if_idle() -> bool:
    """Stop the hub-started Ollama if it has gone unused. Returns whether it did."""
    global _ollama_hub_started
    if not ollama_idle_stop_due():
        return False
    try:
        if os.name == "nt":
            for image in ("ollama app.exe", "ollama.exe"):
                subprocess.run(["taskkill", "/IM", image, "/F"], capture_output=True, timeout=15)
        else:
            subprocess.run(["pkill", "-x", "ollama"], capture_output=True, timeout=15)
    except Exception as exc:
        logger.info("missions: could not stop the idle Ollama: %s", exc)
        return False
    logger.info("missions: stopped the Ollama this hub started (idle %.0f min)", OLLAMA_IDLE_MIN)
    _ollama_hub_started = None
    return True


async def _ensure_ollama(wait: float = 30.0) -> bool:
    """Start the Ollama desktop app if nothing answers on :11434, and wait for it. The default model in the hub goes
    through Ollama, so a fresh boot with Ollama not yet running must not just fail."""
    import aiohttp
    global _ollama_starting
    if _ollama_starting is None:
        _ollama_starting = asyncio.Lock()

    async def up() -> bool:
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=2)) as sess:
                async with sess.get("http://127.0.0.1:11434/api/version") as r:
                    return r.status == 200
        except Exception:
            return False

    async with _ollama_starting:
        if await up():
            return True
        if not _OLLAMA_APP.exists():                                   # a file on Windows, an .app folder on macOS
            return False
        try:
            if sys.platform == "darwin":
                subprocess.Popen(["open", "-a", str(_OLLAMA_APP)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            else:
                subprocess.Popen([str(_OLLAMA_APP)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 creationflags=0x00000008 | 0x00000200)      # DETACHED_PROCESS | NEW_PROCESS_GROUP
            logger.info("missions: Ollama was not running — started it")
            global _ollama_hub_started
            _ollama_hub_started = time.time()
        except Exception as exc:
            logger.warning("missions: could not start Ollama: %s", exc)
            return False
        t0 = time.time()
        while time.time() - t0 < wait:
            await asyncio.sleep(1)
            if await up():
                return True
        return False


async def _direct_chat(model: str, system: str, user: str, *, temperature: float = 0.3,
                       timeout: float = 120.0, num_ctx: int = 32768, options: "dict | None" = None) -> str:
    """One chat completion straight from Ollama (a model on this PC), versus minutes through
    an agent tool-loop. Raises on any failure so the caller can fail over."""
    import aiohttp
    name = model.split("/", 1)[1]
    body = {"model": name, "stream": False, "think": False, "options": {"temperature": temperature, "num_ctx": num_ctx, **(options or {})},      # the agent's saved settings (top k, min p, penalties, output size, stop) ride along
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
    for attempt in (0, 1):
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as sess:
                async with sess.post("http://127.0.0.1:11434/api/chat", json=body) as r:
                    if r.status == 400 and "think" in body and "think" in (await r.text()).lower():
                        body.pop("think", None)           # a model that does not know the option
                        continue
                    if r.status != 200:
                        raise RuntimeError(f"ollama {r.status}: {(await r.text())[:160]}")
                    d = await r.json()
            break
        except aiohttp.ClientConnectorError:
            if attempt or not await _ensure_ollama():      # Ollama isn't running (fresh boot): start it once, then retry
                raise
    txt = ((d.get("message") or {}).get("content") or "").strip()
    if not txt:
        raise RuntimeError("empty reply")
    return txt


def _log_prompt(jsonl: Path, system: str, user: str) -> None:
    """The INPUT of an agent call, next to its output — a transcript you can review has to show what the agent was asked."""
    try:
        with open(jsonl, "a", encoding="utf-8") as jf:
            jf.write(json.dumps({"type": "prompt", "timestamp": int(time.time() * 1000),
                                 "system": (system or "")[:20000], "user": (user or "")[:60000]}) + "\n")
    except Exception:
        pass


def _log_direct(m: Mission, jsonl: Path, agent: str, phase: str, model: str, text: str,
                system: str = "", user: str = "") -> None:
    """Record a direct call exactly like an agent run, so transcripts / plan parsing / run map treat it uniformly."""
    _mark_run(jsonl, agent, model, phase, "direct")
    _log_prompt(jsonl, system, user)
    ev = {"type": "text", "timestamp": int(time.time() * 1000), "part": {"text": text}}
    try:
        with open(jsonl, "a", encoding="utf-8") as jf:
            jf.write(json.dumps(ev) + "\n")
    except Exception:
        pass
    S.events[m.id].append({"type": "step_start", "part": {"phase": f"{phase} · {model}"}})
    S.events[m.id].append(ev)


async def _orch_call(m: Mission, wt: Path, data_dir: Path, jsonl: Path, prompt: str, phase: str) -> tuple[int, bool]:
    """One orchestrator turn. Direct chat first (Ollama models in the failover chain, each with its own time limit);
    if none works, or the mission is pinned to a non-Ollama model, the old agent-loop path."""
    if DIRECT_PLANNER:
        chain = agent_knowledge.model_chain(m.model or None, None)
        if chain and chain[0].startswith("ollama/"):
            repo = await _repo_map(wt)
            user = f"{prompt}\n\n---\n{repo}"
            m.phase_started = time.time()
            for mdl in [x for x in chain if x.startswith("ollama/")]:
                try:
                    t0 = time.time()
                    text = await _direct_chat(mdl, PLANNER_SYSTEM, user, timeout=300)
                    _log_direct(m, jsonl, "orchestrator", phase, mdl, text, PLANNER_SYSTEM, user)
                    if mdl != m.model:
                        m.model_note = f"orchestrator ran on {mdl}" if m.model else m.model_note
                    S.events[m.id].append({"type": "text", "part": {"text": f"(planner answered in {time.time() - t0:.0f}s on {mdl})"}})
                    return 0, True
                except Exception as exc:
                    S.events[m.id].append({"type": "error", "error": f"planner on {mdl} failed ({str(exc)[:120]}) — next model"})
    return await _stream_resilient(m, wt, data_dir, m.agent, await _with_repo_map(wt, prompt), phase=phase)


async def _run_orchestrator(m: Mission, wt: Path, data_dir: Path, jsonl: Path) -> None:
    """Orchestrator turn: it either asks the user (-> needs_input) or plans (-> plan_ready).
    Nothing runs until the user presses DISPATCH; the plan then executes as ONE pipeline."""
    brief = _orch_brief(m)
    rc, stop = await _orch_call(m, wt, data_dir, jsonl, brief, "plan · orchestrator")
    if rc == 0 or stop:
        if not m.answers and not _plan_from_jsonl(jsonl):
            qs = _questions_from_jsonl(jsonl)
            if qs:
                m.questions, m.status, m.ended = qs, "needs_input", None
                S.save(m)
                return
        if not _plan_from_jsonl(jsonl):
            S.events[m.id].append({"type": "error", "error": "no plan block found — asking the orchestrator "
                                   "once more for ONLY the JSON plan"})
            rc, stop = await _orch_call(m, wt, data_dir, jsonl, brief + _PLAN_NUDGE, "plan retry · orchestrator")
        steps = _normalise_plan(_plan_from_jsonl(jsonl), _allowed_agents(m))
        if steps and (rc == 0 or stop):
            m.plan, m.status, m.ended, m.error = steps, "plan_ready", None, ""
            S.save(m)
            if m.autonomy == "auto":
                asyncio.create_task(run_plan(m.id))
            return
        m.error = m.error or "the orchestrator produced no usable plan"
        rc = rc or 1
    async with S.lock(m.id):
        if m.status == "running":
            m.status, m.ended = "failed", time.time()
            m.error = m.error or f"exit {rc}"
        S.save(m)


def _step_brief(m: Mission, st: dict, notes: list[str]) -> str:
    plan = " → ".join(f"{x['id']}:{x['agent']}" for x in m.plan)
    prev = "\n".join(notes) or "(none — you are the first step)"
    ref = ("\n" + _REF_NOTE + "\n") if m.reference else ""
    return (f"ORIGINAL REQUEST (for context): {m.brief}\n{ref}\nPLAN: {plan}\n"
            f"You are step {st['id']} ({st['agent']}). Work in THIS folder — earlier steps' files are already here; "
            f"build on them, do not redo them.\n\nYOUR TASK:\n{st['brief']}\n\nEARLIER STEPS' RESULTS:\n{prev}")


_NO_NUDGE = tuple(agent_knowledge.READONLY_AGENTS) + ("researcher",)
MAX_REVIEW_ROUNDS = 1


def _verdict(text: str) -> str | None:
    """`VERDICT: ship|changes-needed|blocked` from a reviewer's words (last one wins)."""
    hits = re.findall(r"VERDICT:\s*(ship|changes-needed|blocked)", text or "", re.I)
    if hits:
        return hits[-1].lower()
    if re.search(r"changes[- ]needed|request(?:ed)? changes", text or "", re.I):
        return "changes-needed"
    return None


DIRECT_STEPS = True            # writing roles produce their files in ONE model call (no tool loop); tests switch this off
# lenient: `<<<FILE path>>>` (asked for) or `<<<path>>>` (seen from gemma); the closing `<<<END>>>` is optional
# (a block also ends at the next block or at the DONE line)
_FILE_RE = re.compile(r"<<<(?!END>>>)(?:FILE\s+)?([^<>\n]{2,160}?)\s*>>>\r?\n(.*?)(?:\r?\n<<<END>>>|(?=\r?\n<<<[^<>\n]{2,160}>>>)|\r?\n\s*DONE:|\Z)", re.S)
_DENY_PATHS = (".git", ".ocdata", ".opencode", ".claude", ".hub-ref", "opencode.json", "AGENTS.md")
DIRECT_WRITER_RULES = """

---
HOW YOU DELIVER (you have no tools, and you do not need any): reply with the finished files and nothing else. For EVERY file:
<<<FILE relative/path/name.ext>>>
...the complete file content...
<<<END>>>
After the last file add ONE line: DONE: <what you produced>. No commentary, no code fences around the file blocks, no placeholders.
Ignore any instruction above about running commands, tests or checks: you cannot, and the hub compiles the code and runs the tests for you
right after your reply, then sends you the failure output if there is one.
Read-only roles (reviewers / editors) instead reply with their findings as plain text ending in `VERDICT: ship`, `VERDICT: changes-needed`
or `VERDICT: blocked`, then `DONE:`."""


def _is_direct(agent: str) -> bool:
    fm = (agent_knowledge._load_persona(agent) or {}).get("frontmatter", {})
    return str(fm.get("direct", "")).lower() == "true"


def _context_files(wt: Path, budget: int = 24000) -> str:
    """Text of the files earlier steps (and the project) left in the working copy — what a tool-using agent would `read`."""
    out, used = [], 0
    for f in sorted(wt.rglob("*")):
        rel = f.relative_to(wt).as_posix()
        if not f.is_file() or rel.startswith(_DENY_PATHS) or "/." in "/" + rel or f.suffix.lower() not in (
                ".md", ".txt", ".py", ".html", ".css", ".js", ".json", ".csv", ".svg", ".yml", ".yaml", ".toml"):
            continue
        try:
            txt = f.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        if used + len(txt) > budget:
            txt = txt[:max(0, budget - used)] + "\n… (truncated)"
        if txt.strip():
            out.append(f"===== {rel} =====\n{txt}")
            used += len(txt)
        if used >= budget:
            break
    return "\n\n".join(out)


def _wiki_context(wt: Path, brief: str, pages: int = 4, per_page: int = 5000) -> str:
    """Cheap retrieval over the copied LLM Wiki: its index + the few pages whose file names best match the request's words."""
    root = wt / ".hub-ref" / "wiki"
    if not (root / "index.md").is_file():
        return ""
    words = {w for w in re.findall(r"[a-z0-9]{4,}", brief.lower())} - {"about", "write", "using", "cite", "pages", "wiki", "used", "what", "five", "bullets"}
    scored = []
    for sub in ("entities", "concepts", "sources", "analyses"):
        for f in (root / sub).glob("*.md") if (root / sub).is_dir() else []:
            stem_words = set(re.findall(r"[a-z0-9]{4,}", f.stem.lower()))
            sc = len(words & stem_words) * 3 + sum(1 for w in words if w in f.stem.lower())
            if sc:
                scored.append((sc, f))
    scored.sort(key=lambda x: -x[0])
    out = ["===== wiki index.md =====\n" + (root / "index.md").read_text(encoding="utf-8", errors="replace")[:6000]]
    for _, f in scored[:pages]:
        out.append(f"===== wiki page [[{f.stem}]] =====\n" + f.read_text(encoding="utf-8", errors="replace")[:per_page])
    return "\n\n".join(out)


def _small_project(wt: Path) -> bool:
    """Direct (one-call) code writing only when the whole project fits in a prompt: <= 40 text files and <= 100 KB."""
    n = size = 0
    for f in wt.rglob("*"):
        rel = f.relative_to(wt).as_posix()
        if not f.is_file() or rel.startswith(_DENY_PATHS) or "/." in "/" + rel or "node_modules" in rel or "__pycache__" in rel:
            continue
        n += 1
        try:
            size += f.stat().st_size
        except Exception:
            pass
        if n > 40 or size > 100_000:
            return False
    return True


_PATH_IN_BRIEF = re.compile(r"`([\w./\\-]+\.(?:md|txt|py|html|css|js|json|csv|svg|yml|yaml))`")


def _infer_target(wt: Path, brief: str, agent: str, step_id: str) -> str:
    """Where to file a reply that IS the deliverable (no file blocks): the first NEW file the task names, else a default."""
    task = brief.split("YOUR TASK:")[-1].split("EARLIER STEPS")[0]
    for mt in _PATH_IN_BRIEF.finditer(task):
        rel = mt.group(1).replace("\\", "/").lstrip("/")
        if "<" not in rel and not (wt / rel).exists() and not rel.startswith(_DENY_PATHS):
            return rel
    return f"deliverables/{agent}-{step_id}.md"


def _write_files(wt: Path, text: str) -> list[str]:
    wrote = []
    for mt in _FILE_RE.finditer(text or ""):
        rel = mt.group(1).strip().strip("`\"'").replace("\\", "/").lstrip("/")
        if not rel or ".." in rel.split("/") or rel.startswith(_DENY_PATHS) or ":" in rel.split("/")[0]:
            continue
        dest = wt / rel
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(mt.group(2)[:200000], encoding="utf-8")
            wrote.append(rel)
        except Exception:
            continue
        if len(wrote) >= 14:
            break
    return wrote


def _render_designs(wt: Path, new: list[str]) -> list[str]:
    """The hub renders each new HTML design to a PNG itself (headless Edge) — the designer never runs a command."""
    made = []
    for rel in new:
        if not rel.lower().endswith(".html") or "design" not in Path(rel).parts:
            continue
        src = wt / rel
        try:
            head = src.read_text(encoding="utf-8", errors="replace")[:400]
        except Exception:
            continue
        mt = re.search(r"size:\s*(\d{3,4})\s*x\s*(\d{3,4})", head)
        w, h = (mt.group(1), mt.group(2)) if mt else ("1080", "1080")
        try:
            r = subprocess.run([str(python_for("apps")), str(agent_knowledge.RENDER_TOOL), str(src), str(src.with_suffix(".png")), w, h],
                               capture_output=True, text=True, timeout=60)
            if r.returncode == 0:
                made.append(src.with_suffix(".png").relative_to(wt).as_posix())
        except Exception:
            pass
    return made


def _step_model(st: dict, base: str | None) -> tuple[str | None, str]:
    """(model, why) for one plan step: the step's own pin (or the ★ suggestion) > the agent's saved SETTINGS model > the mission's model.
    The hub decides this itself — OpenCode is always handed the result with -m, so it can never silently prefer something else."""
    if st.get("model"):
        return st["model"], st.get("model_src") or "pinned"
    try:
        ov = (agent_knowledge.load_overrides().get(st.get("agent") or "") or {}).get("model")
    except Exception:
        ov = None
    if ov:
        return ov, "agent setting"
    return base, "mission"


# Independent steps are DECIDED together (the DAG), but the model CALLS are metered per kind of model: one local model on one GPU
# answers one call at a time; cloud models take a few at once. Resource management, not plan logic.
MODEL_SLOTS = {"local": 1, "cloud": 3, "zen": 2}
_SLOTS: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()      # event loop -> {kind: Semaphore}


def _slot_kind(model: str | None) -> str:
    mo = model or ""
    if mo.startswith("ollama/"):
        return "local"
    return "zen" if mo.startswith("opencode/") else "cloud"


def _slot(model: str | None) -> "tuple[asyncio.Semaphore, str]":
    kind = _slot_kind(model)
    per_loop = _SLOTS.setdefault(asyncio.get_running_loop(), {})
    if kind not in per_loop:
        per_loop[kind] = asyncio.Semaphore(MODEL_SLOTS[kind])
    return per_loop[kind], kind


async def _direct_step(m: Mission, st: dict, wt: Path, jsonl: Path, brief: str, phase: str | None = None) -> tuple[bool, str] | None:
    """One writing step as ONE model call. Returns (ok, summary), or None when no model in the chain could do it
    (the caller then falls back to the agent loop)."""
    persona = (agent_knowledge._load_persona(st["agent"]) or {}).get("body", "")
    system = persona.replace("{RENDER_TOOL}", "the hub") + DIRECT_WRITER_RULES
    ctx = await asyncio.get_running_loop().run_in_executor(None, _context_files, wt)
    if m.reference:
        wc = await asyncio.get_running_loop().run_in_executor(None, _wiki_context, wt, brief)
        if wc:
            ctx = (ctx + "\n\n" if ctx else "") + "REFERENCE LIBRARY (LLM Wiki excerpts — cite pages as [[page-name]]):\n" + wc
    user = (f"{brief}\n\n---\nFILES ALREADY IN THE WORKING FOLDER:\n{ctx or '(none)'}\n\n---\n"
            + ("REMINDER: reply as review text ending in `VERDICT: ship|changes-needed|blocked`, then `DONE:`."
               if st["agent"] in agent_knowledge.READONLY_AGENTS else
               "REMINDER: your whole reply is file blocks — `<<<FILE relative/path.ext>>>` newline, the full file, newline "
               "`<<<END>>>` — then one `DONE:` line. Nothing else."))
    eff, _src = _step_model(st, m.model)
    chain = [x for x in agent_knowledge.model_chain(eff or None, None) if x.startswith("ollama/")]
    readonly = st["agent"] in agent_knowledge.READONLY_AGENTS
    for mdl in chain:
        try:
            sem, kind = _slot(mdl)
            if sem.locked():
                S.events[m.id].append({"type": "text", "part": {"text": f"({st['agent']} is queued — {MODEL_SLOTS[kind]} {kind}-model call(s) at a time)"}})
            async with sem:
                t0 = time.time()
                text = await _direct_chat(mdl, system, user, temperature=float(
                    (agent_knowledge.effective_settings(st["agent"]).get("temperature") or {}).get("value") or 0.4),
                    timeout=420, options=agent_knowledge.direct_options(st["agent"]))
        except Exception as exc:
            S.events[m.id].append({"type": "error", "error": f"{st['agent']} on {mdl} failed ({str(exc)[:110]}) — next model"})
            continue
        _log_direct(m, jsonl, st["agent"], phase or f"step {st['id']} · {st['agent']}", mdl, text, system, user)
        wrote = [] if readonly else _write_files(wt, text)
        if not readonly and not wrote:
            body = re.sub(r"(?im)^\s*DONE:.*$", "", text).strip()
            if len(body) >= 20:
                # the model wrote the deliverable but skipped the file format — the hub files it (better than a retry)
                target = _infer_target(wt, brief, st["agent"], st["id"])
                try:
                    (wt / target).parent.mkdir(parents=True, exist_ok=True)
                    (wt / target).write_text(body, encoding="utf-8")
                    wrote = [target]
                    S.events[m.id].append({"type": "text", "part": {"text": f"(no file blocks in the reply — the hub saved it as {target})"}})
                except Exception:
                    wrote = []
            if not wrote:
                S.events[m.id].append({"type": "error", "error": f"{st['agent']} replied with nothing usable — trying the next model"})
                continue
        made = await asyncio.get_running_loop().run_in_executor(None, _render_designs, wt, wrote) if wrote else []
        done = re.findall(r"DONE:\s*(.+)", text)
        summary = (done[-1].strip() if done else "") + (f"\nFiles: {', '.join(wrote + made)}" if wrote else "") \
            + (f"\n{text.strip()[-600:]}" if readonly else "")
        S.events[m.id].append({"type": "text", "part": {"text": f"({st['agent']} answered in {time.time() - t0:.0f}s on {mdl}; "
                                                        f"wrote {len(wrote)} file(s){', rendered ' + str(len(made)) + ' PNG' if made else ''})"}})
        st["eff_model"] = mdl
        if mdl != eff:
            m.model_note = f"{st['agent']} ran on {mdl}"
        return True, summary.strip()
    return None


async def _direct_ok(m: Mission, agent: str, wt: Path) -> bool:
    """Can this agent's step be ONE direct model call (no tool loop)? Writing/reviewing roles yes; coder/tester only while the
    whole project fits in a prompt; analyst/researcher when a wiki reference is attached."""
    if not DIRECT_STEPS or m.runtime != "opencode":       # Claude Code / Codex chosen: every step runs on that engine
        return False
    if not (_is_direct(agent) or (m.reference and agent in ("analyst", "researcher"))):
        return False
    if agent in ("coder", "tester"):
        return await asyncio.get_running_loop().run_in_executor(None, _small_project, wt)
    return True


async def _call_step(m: Mission, st: dict, wt: Path, data_dir: Path, jsonl: Path, brief: str, phase: str) -> tuple[int, bool, str | None]:
    """Run one agent call for a plan step: ONE direct model call for writing/reviewing roles, the agent loop for the rest."""
    if await _direct_ok(m, st["agent"], wt):
        m.phase_started = time.time()
        d = await _direct_step(m, st, wt, jsonl, brief, phase)
        if d is not None:
            return 0, True, d[1]
    rc, stop = await _stream_resilient(m, wt, data_dir, st["agent"], await _with_repo_map(wt, brief), phase=phase)
    return rc, stop, None


async def _run_pipeline(m: Mission) -> None:
    """Execute the orchestrator's plan as a DAG in ONE shared working copy. Steps whose dependencies are done are READY; ready
    writing steps that are one-call direct steps run TOGETHER as a parallel batch (e.g. coder + tester + doc-writer from the same
    spec), their summaries are handed to the next stage. Steps that need the agent tool loop run one at a time. Before the first
    reviewing step the hub runs its checks (+ fix loop). A reviewer that says `changes-needed` sends its feedback back to the
    last writer ONCE (then checks + re-review). Finished steps (a resumed run) are skipped."""
    wt = Path(m.worktree)
    data_dir = wt / ".ocdata"
    jsonl = data_dir / "mission.jsonl"
    base_model = m.model
    notes: list[str] = []
    writers: list[dict] = []
    ids = {x["id"] for x in m.plan}
    ro_agents = agent_knowledge.READONLY_AGENTS
    state = {"gate": False, "rounds": 0, "rc": 0, "stop": False, "bad": False}

    for st in _topo(m.plan):                                   # resumed run: keep finished work, hand its summary on
        if st.get("status") == "done":
            if st["agent"] in ro_agents:
                state["gate"] = True
            else:
                writers.append(st)
            if st.get("summary"):
                notes.append(f"- {st['id']} ({st['agent']}): {st['summary'][-350:]}")

    async def run_writer(st: dict, parallel: bool) -> bool:
        st["status"], st["started"] = "running", time.time()
        st["eff_model"], st["eff_src"] = _step_model(st, base_model)
        if not parallel:
            m.agent = st["agent"]
            m.model = st["eff_model"] or base_model
        S.save(m)
        brief = _step_brief(m, st, notes)
        rc, stop, dsum = await _call_step(m, st, wt, data_dir, jsonl, brief, f"step {st['id']} · {st['agent']}")
        if m.status != "running":                              # paused / aborted while this call was in flight
            st["status"], st["note"], st["ended"] = "failed", "stopped by you — RESUME re-runs this step", time.time()
            S.save(m)
            return False
        if dsum is None and st["agent"] not in _NO_NUDGE:
            rc, stop = await _ensure_progress(m, wt, data_dir, st["agent"], rc, stop, brief=brief, active=True)
        st["ended"] = time.time()
        st["summary"] = dsum if dsum is not None else _segment_text(jsonl)
        ok = rc == 0 or stop
        if m.id in S.timeouts:
            S.timeouts.discard(m.id)
            try:
                wrote = await OCM.ak_status.worktree_changed_files(wt)
            except Exception:
                wrote = []
            if not ok and wrote:
                ok, rc = True, 0                               # slow gateway, not a failure: it had already written files
                st["note"] = "hit the per-step time limit after writing files — continued"
                m.model_note = "a step hit the time limit after producing changes — review it"
            else:
                st["note"] = "hit the per-step time limit"
        st["status"] = "done" if ok else "failed"
        state["rc"], state["stop"] = rc, stop
        S.save(m)
        return ok

    async def run_reviewer(st: dict) -> bool:
        if not state["gate"]:
            state["gate"] = True
            await _check_and_fix(m, wt, data_dir, fix_agent=(writers[-1]["agent"] if writers else None))
            if m.verify:
                notes.append(f"HUB CHECKS ({m.verify.get('step')}): {'passed' if m.verify.get('ok') else 'FAILED'}"
                             f"{' after ' + str(m.verify['attempts']) + ' fix round(s)' if m.verify.get('attempts') else ''}")
        if not await run_writer(st, False):
            return False
        if st["summary"]:
            notes.append(f"- {st['id']} ({st['agent']}): {st['summary'][-350:]}")
        st["verdict"] = _verdict(_segment_text(jsonl, 1800))
        if st["verdict"] == "changes-needed" and state["rounds"] < MAX_REVIEW_ROUNDS and writers:
            state["rounds"] += 1
            target = writers[-1]
            feedback = _segment_text(jsonl, 1800)
            S.events[m.id].append({"type": "error", "error": f"{st['agent']} asked for changes — sending them back to "
                                   f"{target['agent']} ({state['rounds']}/{MAX_REVIEW_ROUNDS})"})
            fix_brief = (_step_brief(m, target, notes) + f"\n\n---\nREVIEW FEEDBACK from {st['agent']} — address every "
                         f"point in the EXISTING files (do not start over), then end with DONE:\n{feedback}")
            m.agent, m.model = target["agent"], _step_model(target, base_model)[0] or base_model
            rc, stop, _ = await _call_step(m, target, wt, data_dir, jsonl, fix_brief, f"revise after review · {target['agent']}")
            state["rc"], state["stop"] = rc, stop
            if not (rc == 0 or stop):
                return False
            await _check_and_fix(m, wt, data_dir, fix_agent=target["agent"])
            m.agent, m.model = st["agent"], _step_model(st, base_model)[0] or base_model
            rc, stop, _ = await _call_step(
                m, st, wt, data_dir, jsonl,
                _step_brief(m, st, notes) + "\n\nThe author has revised the work after your feedback. Re-check it and give a final VERDICT.",
                f"re-review · {st['agent']}")
            state["rc"], state["stop"] = rc, stop
            st["summary"] = _segment_text(jsonl)
            st["verdict"] = _verdict(_segment_text(jsonl, 1800))
            st["rounds"] = state["rounds"]
            S.save(m)
            if not (rc == 0 or stop):
                return False
        return True

    while m.status == "running":
        done_ids = {x["id"] for x in m.plan if x.get("status") == "done"}
        remaining = [x for x in m.plan if x.get("status") != "done"]
        if not remaining:
            break
        ready = [x for x in _topo(remaining) if all(d in done_ids or d not in ids for d in (x.get("depends_on") or []))] or [remaining[0]]
        writers_ready = [x for x in ready if x["agent"] not in ro_agents]
        if writers_ready:
            batch = writers_ready
            parallel = len(batch) > 1
            if parallel:
                for x in batch:
                    if not await _direct_ok(m, x["agent"], wt):
                        parallel = False
                        break
            if not parallel:
                batch = batch[:1]
            results = await asyncio.gather(*[run_writer(x, parallel) for x in batch], return_exceptions=True)
            good = True
            for x, r in zip(batch, results):                    # hand results on in plan order
                if isinstance(r, BaseException) or r is not True:
                    good = False
                    if isinstance(r, BaseException):
                        x["status"], x["note"] = "failed", f"internal error: {str(r)[:120]}"
                    continue
                writers.append(x)
                if x["summary"]:
                    notes.append(f"- {x['id']} ({x['agent']}): {x['summary'][-350:]}")
            S.save(m)
            if not good:
                state["bad"] = True
                break
        else:
            if not await run_reviewer(ready[0]):
                state["bad"] = True
                break
    m.model = base_model or m.model
    rc, stop = state["rc"], state["stop"]
    if state["bad"] and (rc == 0 or stop):
        rc, stop = 1, False                                    # a step failed even though the last call returned cleanly
    if not state["bad"] and not state["gate"] and m.status == "running":
        await _check_and_fix(m, wt, data_dir, fix_agent=(writers[-1]["agent"] if writers else None))
    if m.status == "running":
        await _finalize(m, wt, data_dir, rc, stop)


async def answer(mid: str, answers: list[dict]) -> Mission:
    m = S.m.get(mid)
    if not m or m.status != "needs_input":
        raise web.HTTPBadRequest(text="this mission is not waiting for answers")
    clean = [{"q": str(a.get("q") or "")[:200], "a": str(a.get("a") or "").strip()[:500]} for a in answers]
    m.answers = [a for a in clean if a["a"]] or [{"q": q["q"], "a": q.get("default", "")} for q in m.questions]
    m.status, m.error = "running", ""
    S.save(m)
    asyncio.create_task(_run(m))
    return m


def _suggested_models() -> dict[str, str]:
    """agent -> recommended model id (model_recommendations.json), only those this machine can run."""
    try:
        recs = json.loads((Path(agent_knowledge.__file__).parent / "model_recommendations.json")
                          .read_text(encoding="utf-8")).get("roles", {})
    except Exception:
        return {}
    try:
        have = {x["id"] for x in OCM._known_models()}
    except Exception:
        have = set()
    return {a: r["pick"] for a, r in recs.items() if r.get("pick") and (not have or r["pick"] in have)}


async def resume(mid: str, from_step: str | None = None) -> Mission:
    """Continue a paused/failed/finished pipeline: finished steps are kept (their files stay in the working copy),
    the rest re-run. `from_step` re-runs that step and everything after it."""
    m = S.m.get(mid)
    if not m or m.kind != "orchestrator" or not m.plan or m.status not in ("paused", "failed", "timed_out", "stopped", "awaiting_review"):
        raise web.HTTPBadRequest(text="nothing to resume here")
    order = _topo(m.plan)
    if from_step:
        ids = [x["id"] for x in order]
        if from_step not in ids:
            raise web.HTTPBadRequest(text="unknown step")
        redo = order[ids.index(from_step):]
    else:
        redo = [x for x in order if x.get("status") != "done"]
    if not redo:
        raise web.HTTPBadRequest(text="every step is already done")
    for st in redo:
        st.update(status="queued", summary="", started=None, ended=None)
        for k in ("verdict", "rounds", "note"):
            st.pop(k, None)
    m.status, m.error, m.ended, m.verify = "running", "", None, None
    S.save(m)
    asyncio.create_task(_run_pipeline(m))
    return m


async def run_plan(mid: str, use_suggested: bool = False) -> Mission:
    m = S.m.get(mid)
    if not m or m.status != "plan_ready" or not m.plan:
        raise web.HTTPBadRequest(text="no plan is waiting for DISPATCH")
    sug = _suggested_models() if use_suggested else {}
    m.status, m.ended, m.error = "running", None, ""
    for st in m.plan:
        st["status"] = "queued"
        if sug and not st.get("model") and sug.get(st["agent"]):
            st["model"], st["model_src"] = sug[st["agent"]], "suggested"
    S.save(m)
    asyncio.create_task(_run_pipeline(m))
    return m


async def _run_team(m: Mission) -> None:
    """A relay: each agent in m.agents runs in turn in the SAME private copy,
    building on the previous one's work. One combined diff to review."""
    async with S.lock(m.id):
        if m.status not in ("running", "queued"):
            return
        m.status = "running"
        wt = Path(m.worktree)
        data_dir = wt / ".ocdata"
        await _prepare(m, wt, data_dir)
        S.save(m)

    team = m.agents or [m.agent]
    rc, stop = 0, False
    for i, ag in enumerate(team):
        m.agent = ag                      # surface the current phase on the board
        S.save(m)
        if i == 0:
            phase_brief = m.brief + _answers_note(m)
        else:
            phase_brief = (
                f"{m.brief}\n\n---\nYou are step {i + 1} of {len(team)} in a relay "
                f"({' -> '.join(team)}). Earlier steps already worked in this folder — "
                f"continue from its CURRENT state in your role as {ag} (review, fix, "
                f"extend, document, or test). Do not start over.")
        rc, stop = await _stream_resilient(m, wt, data_dir, ag, await _with_repo_map(wt, phase_brief),
                                           phase=f"{i + 1}/{len(team)} · {ag}")
        if rc != 0 and not stop:
            break

    if rc == 0 or stop:
        await _check_and_fix(m, wt, data_dir)
    await _finalize(m, wt, data_dir, rc, stop)


async def _release_blocked() -> None:
    """A child whose deps have all reached awaiting_review/applied starts running."""
    done_states = {"awaiting_review", "applied"}
    for m in list(S.m.values()):
        if m.status != "blocked":
            continue
        deps = []
        for d in m.depends_on:
            # d is "<parentid>:<planlocalid>" — map to a sibling mission
            _, _, plid = d.partition(":")
            sib = next((x for x in S.m.values()
                        if x.parent_id == m.parent_id and x.__dict__.get("_plan_id") == plid), None)
            deps.append(sib.status in done_states if sib else False)
        if deps and all(deps):
            m.status = "running"
            S.save(m)
            asyncio.create_task(_run(m))


# ── actions ───────────────────────────────────────────────────────────────
async def abort(mid: str) -> None:
    m = S.m.get(mid)
    if not m:
        raise web.HTTPNotFound(text="no such mission")
    p = S.procs.get(mid)
    if p and p.returncode is None:
        try:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)],
                           capture_output=True, timeout=6)
        except Exception:
            pass
    if m.status in ("running", "queued", "blocked"):
        if m.kind == "orchestrator" and m.plan:
            m.status, m.error = "paused", "paused by you — RESUME continues from the interrupted step"
        else:
            m.status, m.error = "stopped", "stopped by you"
        m.ended = time.time()
        try:
            m.changed_files = await OCM.ak_status.worktree_changed_files(Path(m.worktree))
        except Exception:
            pass
        S.save(m)


async def apply(mid: str) -> dict:
    m = S.m.get(mid)
    if not m:
        raise web.HTTPNotFound(text="no such mission")
    if m.kind == "ingest-app":
        return await _apply_ingest(m)
    wt = Path(m.worktree)
    await OCM._git(wt, "add", "-A", "--", *OCM._SCAFFOLD_EXCLUDE)
    await OCM._git(wt, "-c", "user.email=hub@local", "-c", "user.name=Agent Hub",
                   "commit", "-m", f"mission {m.id}: {m.brief[:60]}", "--allow-empty")
    src = Path(m.project_path)
    if not (src / ".git").exists():
        return {"ok": False, "reason": "project is not a git repo",
                "run_this": f'(copy files from {wt} by hand)'}
    res = await OCM.merge_branch(src, m.branch, m.base_branch)
    if res.get("ok"):
        m.status = "applied"
        DEC.record_outcome(_decision_log(), m.id, "applied")
        _learn_verdict(m, True)
        S.save(m)
    return res


def _learn_verdict(m: "Mission", ok: bool) -> None:
    """The person's APPLY or DISCARD is an exact label for two choices that nothing recorded before (recording only; nothing learns from it yet):
    which agent the plan gave each step to (`persona`), and whether a Doctor fix was wanted (`fix`)."""
    try:
        from . import learning as LRN
        if str(m.brief or "").startswith("You are the doctor for Agent Hub"):
            LRN.note("fix", "doctor", f"{getattr(m, 'runtime', '') or 'opencode'}:{getattr(m, 'model', '') or 'default'}", ["applied", "discarded"],
                     ok=ok, by="owner", mission=m.id)
        pool = _allowed_agents(m)
        for st in (m.plan or []):
            if st.get("agent"):
                LRN.note("persona", getattr(m, "profile", "") or "code", st["agent"], pool, ok=ok, by="orchestrator", mission=m.id)
    except Exception as exc:  # noqa: BLE001 - recording must never break applying
        logger.info("missions: could not record the verdict for learning: %s", exc)


def _force_remove(path: Path) -> bool:
    """Delete a working copy for real, and say whether it is gone.

    Git writes its object files read-only, and on Windows a read-only file
    cannot be deleted until that attribute is cleared - one OpenCode snapshot
    directory here held 592 of them. `rmtree(ignore_errors=True)` swallowed
    every one of those failures, so `discard` reported a working copy removed
    while the whole of it was still on disk, and the hub then re-discovered it
    as an orphan. The board could not be cleared however many times you tried,
    because nothing was actually being deleted and nothing said so.
    """
    def onexc(func, target, exc):
        try:
            os.chmod(target, stat.S_IWRITE)
            func(target)
        except Exception:
            pass

    for _ in range(3):
        if not path.exists():
            return True
        try:
            shutil.rmtree(path, onexc=onexc)
        except TypeError:                       # Python < 3.12 spells it onerror
            shutil.rmtree(path, onerror=lambda f, t, e: onexc(f, t, e[1]))
        except Exception as exc:
            logger.info("missions: removing %s raised %s", path, exc)
    return not path.exists()


# Mission states where the person has already made their call. Clearing a card
# from the board afterwards is housekeeping, not a second decision.
_DECIDED = ("applied", "discarded", "archived")


async def discard(mid: str, record: bool = True) -> None:
    m = S.m.get(mid)
    if not m:
        raise web.HTTPNotFound(text="no such mission")
    await abort(mid)
    src = Path(m.project_path)
    wt = Path(m.worktree)
    if (src / ".git").exists():
        await OCM._git(src, "worktree", "remove", "--force", str(wt))
        await OCM._git(src, "worktree", "prune")
    gone = await asyncio.get_running_loop().run_in_executor(None, _force_remove, wt)
    if not gone:
        # Say so rather than marking it discarded: a mission whose working copy
        # is still there is not discarded, and claiming otherwise is what let
        # the board refill itself.
        # The mission keeps whatever status it had: it is not discarded, and
        # inventing a new status here would only put a chip on the board that
        # nothing knows how to render.
        logger.warning("missions %s: working copy %s could not be removed", m.id, wt)
        raise web.HTTPConflict(text=f"The working copy at {wt} could not be deleted, so this is "
                                    f"not discarded. Close anything using it and try again.")
    decided = m.status in _DECIDED
    m.status = "discarded"
    # Only a real DISCARD is an outcome. `forget` calls this to remove the working
    # copy, and used to write "discarded" for work the person had APPLIED - so
    # tidying the board turned every ship into a discard in the one log used to
    # measure whether the independent check agrees with the person.
    if record and not decided:
        DEC.record_outcome(_decision_log(), m.id, "discarded")
        _learn_verdict(m, False)
    m.ended = m.ended or time.time()
    S.save(m)


async def forget(mid: str) -> None:
    """Drop a finished mission's row (and any leftover working copy) from the
    board. Refuses while the mission is still active."""
    m = S.m.get(mid)
    if not m:
        raise web.HTTPNotFound(text="no such mission")
    if m.status in _ACTIVE:
        raise web.HTTPBadRequest(text="mission is still active — abort it first")
    try:
        await discard(mid, record=False)          # aborts (no-op), removes the working copy
    except Exception as exc:
        logger.info("missions %s: forget cleanup blip: %s", mid, exc)
    S.forget(mid)


async def retry(mid: str, model: str | None = None) -> Mission:
    m = S.m.get(mid)
    if not m:
        raise web.HTTPNotFound(text="no such mission")
    proj = {"slug": m.project_slug, "name": m.project_name, "path": m.project_path}
    kind = "single" if m.kind == "parallel" else m.kind
    return await dispatch(proj, m.brief, m.agent, kind, model=model or m.model,
                          parent_id=m.parent_id, agents=m.agents, group_id=m.group_id,
                          runtime=m.runtime, profile=m.profile, reference=m.reference)


async def continue_(mid: str, msg: str) -> None:
    m = S.m.get(mid)
    if not m:
        raise web.HTTPNotFound(text="no such mission")
    wt = Path(m.worktree)
    if m.runtime in ("claude-code", "codex"):
        # A conversation with the same agent in the same private copy: its earlier changes are still there; it is told what it was
        # asked, what it said last, and what the owner says now. Works the same on Claude Code and Codex (no resume flag needed).
        data_dir = wt / ".ocdata"
        last = _segment_text(data_dir / "mission.jsonl", tail=3000)
        brief = (f"You are continuing earlier work in this same working copy; your changes so far are still in it (see `git diff`).\n\n"
                 f"WHAT YOU WERE ASKED FIRST:\n{m.brief[:6000]}\n\nWHAT YOU SAID AT THE END LAST TIME:\n{last or '(nothing)'}\n\n"
                 f"THE OWNER NOW SAYS:\n{msg}")
        m.status, m.ended, m.error = "running", None, ""
        S.save(m)

        async def _again() -> None:
            rc, stop = 1, False
            try:
                rc, stop = await _stream_resilient(m, wt, data_dir, m.agent, brief, phase="follow-up")
            except Exception as exc:  # noqa: BLE001
                m.error = str(exc)[:300]
            m.exit_code = rc
            m.ended = time.time()
            m.changed_files = await OCM.ak_status.worktree_changed_files(wt)
            m.status = "awaiting_review" if (rc == 0 or stop) and not m.error else "failed"
            S.save(m)
        asyncio.create_task(_again())
        return
    env = os.environ.copy()
    env["XDG_DATA_HOME"] = str(wt / ".ocdata")
    env["OPENCODE_CONFIG"] = str(wt / "opencode.json")
    LLMK.inject(env)
    _path_with_python(env)
    cmd = [OCM.OPENCODE_EXE, "run", "--dir", str(wt), "--continue", "--format", "json", msg]
    m.status = "running"
    m.ended = None
    S.save(m)
    proc = await asyncio.create_subprocess_exec(
        *cmd, cwd=str(wt), env=env, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL, limit=_PIPE_LIMIT)
    _assign_to_job(proc.pid)
    S.procs[m.id] = proc
    m.pid = proc.pid

    async def _pump() -> None:
        jsonl = wt / ".ocdata" / "mission.jsonl"
        try:
            with open(jsonl, "a", encoding="utf-8") as jf:
                async for raw in _lines(proc.stdout):
                    line = raw.decode("utf-8", "replace")
                    jf.write(line); jf.flush()
                    try:
                        ev = json.loads(line.strip())
                        S.events[m.id].append(ev)
                    except Exception:
                        pass
        except Exception:
            pass
        rc = await proc.wait()
        S.procs.pop(m.id, None)
        m.exit_code = rc
        m.ended = time.time()
        m.changed_files = await OCM.ak_status.worktree_changed_files(wt)
        m.status = "awaiting_review" if rc == 0 else "failed"
        S.save(m)

    asyncio.create_task(_pump())


async def transcript(mid: str, host: str, session_id: str | None = None) -> dict:
    """Spin the real OpenCode serve on this mission's private copy and open it
    **on the mission's own conversation** — not the SPA's blank 'Build anything'
    screen. The serve shares `XDG_DATA_HOME=<wt>/.ocdata` with the run, so the
    session is in that DB."""
    m = S.m.get(mid)
    if not m:
        raise web.HTTPNotFound(text="no such mission")
    rt = await OCM.OC.open_worktree(m.branch.split("/", 1)[-1], "interactive")
    ui = await rt.ui_dir()
    h = (host or "127.0.0.1").split(":")[0]
    base = f"http://{h}:{rt.port}/{ui}"
    sid = session_id or m.session_id
    if not sid:                                   # capture never landed — ask the serve
        try:
            _, sessions = await rt._api("GET", "session", timeout=10)
            if isinstance(sessions, list) and sessions:
                sessions.sort(
                    key=lambda s: (s.get("time") or {}).get("created")
                    or s.get("created") or 0, reverse=True)
                sid = sessions[0].get("id")
        except Exception:
            pass
    return {"root_url": f"{base}/session/{sid}" if sid else base,
            "open_url": rt.open_url(host)}


async def open_folder(mid: str) -> dict:
    """Open the mission's private working copy in the OS file browser."""
    m = S.m.get(mid)
    if not m:
        raise web.HTTPNotFound(text="no such mission")
    p = Path(m.worktree)
    if not p.is_dir():
        raise web.HTTPBadRequest(text="the working copy is gone (discarded?)")
    try:
        os.startfile(str(p))                      # Windows Explorer
    except Exception as exc:
        raise web.HTTPBadRequest(text=f"could not open folder: {exc}")
    return {"ok": True, "path": str(p)}


# ── watchdog ──────────────────────────────────────────────────────────────
def _kill_proc(mid: str) -> None:
    p = S.procs.get(mid)
    if p and p.returncode is None:
        try:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True, timeout=6)
        except Exception:
            pass


async def _watchdog() -> None:
    while True:
        try:
            await asyncio.sleep(30)
            await _release_blocked()
            now = time.time()
            for m in list(S.m.values()):
                limit = LOCAL_MISSION_TIMEOUT if (m.model or "").startswith("ollama/") else MISSION_TIMEOUT
                clock = m.phase_started or m.created          # per agent call: a 5-step pipeline may legitimately take hours
                if m.status == "running" and m.kind == "orchestrator" and m.plan and now - clock > limit:
                    logger.warning("missions %s: step timed out (> %ds) — killing it, pipeline continues", m.id, limit)
                    S.timeouts.add(m.id)
                    _kill_proc(m.id)
                    m.phase_started = now
                    continue
                if m.status == "running" and now - clock > limit:
                    logger.warning("missions %s: timed out (> %ds)", m.id, limit)
                    await abort(m.id)
                    try:
                        m.changed_files = await OCM.ak_status.worktree_changed_files(Path(m.worktree))
                    except Exception:
                        pass
                    m.error = f"timed out after {limit}s"
                    if m.changed_files:
                        # slow gateway, not a failure: it had already written files (seen live —
                        # a free model spent its last 10 minutes re-testing finished work)
                        m.status = "awaiting_review"
                        m.model_note = "hit the time limit after producing changes — review the diff before APPLY"
                    else:
                        m.status = "timed_out"
                    S.save(m)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.info("missions watchdog blip: %s", exc)


# ── routes ────────────────────────────────────────────────────────────────
async def _body(request: web.Request) -> dict:
    try:
        return await request.json()
    except Exception:
        return {}


@routes.get("/api/projects")
async def api_projects(request: web.Request) -> web.Response:
    return web.json_response({"projects": _projects()})


# ── agents management (project-less) ──────────────────────────────────────
@routes.get("/api/agents")
async def api_agents(request: web.Request) -> web.Response:
    personas = []
    for a in agent_knowledge.list_agents():
        p = agent_knowledge._load_persona(a["name"]) or {}
        personas.append({**a, "utility": a["name"] in agent_knowledge.UTILITY_AGENTS, "frontmatter": p.get("frontmatter", {}),
                         "body": p.get("body", ""),
                         "settings": agent_knowledge.effective_settings(a["name"])})
    models = await asyncio.get_running_loop().run_in_executor(None, OCM._known_models)
    try:
        ws_default = json.loads(Path(OCM.OPENCODE_CONFIG).read_text(encoding="utf-8")).get("model")
    except Exception:
        ws_default = None
    models = [{**m, "workspace_default": m.get("id") == ws_default} for m in models]
    return web.json_response({"personas": personas, "models": models,
                              "team": agent_knowledge.default_team(),
                              "workspace_model": ws_default})


@routes.get("/api/profiles")
async def api_profiles(request: web.Request) -> web.Response:
    return web.json_response({"profiles": agent_knowledge.profiles(),
                              "wiki": agent_knowledge.WIKI_ROOT.is_dir()})


def _judge_state(m: Mission) -> dict:
    verdict = next((x.get("verdict") for x in reversed(m.plan or []) if x.get("verdict")), None)
    return {"verify": m.verify, "changed": len(m.changed_files or []), "verdict": verdict, "brief": (m.brief or "")[:400]}


def _judge_view(m: Mission) -> dict:
    res = DEC._decide_rules(_judge_state(m), DEC.REVIEW_QUESTIONS)
    for x in m.judge_extra or []:
        res = [x if r["id"] == x["id"] else r for r in res]
    return {"results": res, "route": DEC.route([r for r in res if r["answer"] is not None]),
            "pending": [r["id"] for r in res if r["answer"] is None],
            "questions": {q["id"]: q["text"] for q in DEC.REVIEW_QUESTIONS}}


def _judge_output(m: Mission, limit: int = 12000) -> dict:
    out, used = {}, 0
    wt = Path(m.worktree)
    for f in (m.changed_files or []):
        path = f.get("path", "")
        if used >= limit or path.startswith("shared/") or Path(path).suffix.lower() in (".png", ".jpg", ".jpeg", ".gif", ".pyc"):
            continue
        try:
            t = (wt / path).read_text(encoding="utf-8", errors="replace")[: limit - used]
        except Exception:
            continue
        out[path] = t
        used += len(t)
    return out


@routes.post("/api/missions/{id}/judge")
async def api_judge(request: web.Request) -> web.Response:
    """Ask the LOCAL model the one question the rules cannot answer: is every claim in the output supported by the brief?
    Only when the user presses the button (one model call); the answer and its probability are kept on the mission and logged."""
    m = S.m.get(request.match_info["id"])
    if not m:
        raise web.HTTPNotFound(text="no such mission")
    chain = [x for x in agent_knowledge.model_chain(m.model or None, None) if x.startswith("ollama/")]
    if not chain:
        raise web.HTTPBadRequest(text="no Ollama model available for the check")
    state = {"brief": m.brief, "answers": m.answers, "output": _judge_output(m)}
    if not state["output"]:
        raise web.HTTPBadRequest(text="this mission has no text files to check yet")
    await _ensure_ollama()
    q = [x for x in DEC.REVIEW_QUESTIONS if x["id"] == "claims_supported"]
    res = await DEC.decide(state, q, backend="local", model=chain[0])
    r = res[0]
    r["model"] = chain[0]
    m.judge_extra = [x for x in (m.judge_extra or []) if x["id"] != r["id"]] + [r]
    DEC.record(_decision_log(), m.id, "local-check", res)
    S.save(m)
    return web.json_response(_judge_view(m))


@routes.get("/api/decisions")
async def api_decisions(request: web.Request) -> web.Response:
    """Shadow-mode calibration: how often the judge's verdict matched the user's APPLY / DISCARD."""
    return web.json_response({"agreement": DEC.agreement(_decision_log()), "log": str(_decision_log())})


@routes.get("/api/model-recommendations")
async def api_model_recs(request: web.Request) -> web.Response:
    """Per-role recommended models (hypotheses until the benchmark has measured them)."""
    try:
        d = json.loads((Path(agent_knowledge.__file__).parent / "model_recommendations.json")
                       .read_text(encoding="utf-8"))
    except Exception:
        d = {"roles": {}, "measured": {}}
    return web.json_response(d)


@routes.post("/api/agents/draft")
async def api_agent_draft(request: web.Request) -> web.Response:
    """Run `neo` one-shot to draft a persona .md from a description."""
    b = await _body(request)
    desc = (b.get("description") or "").strip()
    base = (b.get("base") or "").strip()
    if not desc:
        raise web.HTTPBadRequest(text="description required")
    ask = (f"Revise this existing agent per the request, keeping its overall shape "
           f"and frontmatter keys.\n\nREQUEST: {desc}\n\nCURRENT FILE:\n{base}"
           if base else f"I want an agent that: {desc}")
    # Smith answers in ONE model call (was an agent loop that took minutes); it is told the roster + work types so a new
    # agent does not duplicate an existing one and lands in the right work type.
    smith = (agent_knowledge._load_persona("neo") or {}).get("body", "")
    if smith:
        names = [a["name"] for a in agent_knowledge.list_agents() if a["name"] not in agent_knowledge.UTILITY_AGENTS]
        ctx = ("\n\n---\nEXISTING AGENTS (do not duplicate one):\n" + agent_knowledge.agent_menu(names)
               + "\n\nWORK TYPES: " + "; ".join(f"{k} = {v.get('label')}" for k, v in agent_knowledge.profiles().items())
               + "\n\nSKILL NAMES you may reference in `skills`: "
               + ", ".join(sk["name"] for sk in agent_knowledge.list_skills())[:900])
        text = ""
        for mdl in [x for x in agent_knowledge.model_chain(None, None) if x.startswith("ollama/")]:
            try:
                text = await _direct_chat(mdl, smith, ask + ctx, temperature=0.5, timeout=400)
                break
            except Exception as exc:
                logger.info("neo direct draft on %s failed: %s", mdl, exc)
        if text:
            mm = re.search(r"```(?:markdown)?\s*(---[\s\S]*?)```", text)
            md = mm.group(1).strip() if mm else (text.strip() if text.strip().startswith("---") else "")
            return web.json_response({"markdown": md, "raw": text[-2000:] if not md else ""})
    wt = OCM.SCRATCH_DIR
    wt.mkdir(parents=True, exist_ok=True)
    if not (wt / ".git").exists():
        await OCM._git(wt, "init")
        await OCM._git(wt, "-c", "user.email=hub@local", "-c", "user.name=Agent Hub",
                       "commit", "--allow-empty", "-m", "scratch")
    OCM.materialize_agents(wt, base_branch="base", slug="scratch", headless=True)
    env = os.environ.copy()
    env["XDG_DATA_HOME"] = str(wt / ".ocdata")
    env["OPENCODE_CONFIG"] = str(OCM.OPENCODE_CONFIG)
    LLMK.inject(env)
    _path_with_python(env)
    proc = await asyncio.create_subprocess_exec(
        OCM.OPENCODE_EXE, "run", "--dir", str(wt), "--agent", "neo",
        "--format", "json", ask,
        cwd=str(wt), env=env, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    _assign_to_job(proc.pid)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=180)
    except asyncio.TimeoutError:
        proc.kill()
        raise web.HTTPGatewayTimeout(text="neo timed out")
    text = "\n".join(
        (json.loads(l).get("part") or {}).get("text", "")
        for l in out.decode("utf-8", "replace").splitlines() if l.strip())
    mm = re.search(r"```(?:markdown)?\s*(---[\s\S]*?)```", text)
    md = mm.group(1).strip() if mm else ""
    return web.json_response({"markdown": md, "raw": text[-2000:] if not md else ""})


async def ask_scratch(agent: str, brief: str, timeout: float = 120.0) -> str:
    """Run one agent in the project-less scratch workspace and return what it said.

    The answer rung of the router. A question is not an ask about a project: it
    should not create a worktree on one, wait for review, or leave anything to
    APPLY. Same mechanism as the neo draft above, which already runs a
    single agent here; this just returns the text instead of parsing a skill.
    """
    # Every default model goes through Ollama, so an agent started with it down
    # does not fail fast: it retries for over a minute and then reports nothing.
    # That is exactly what the first live run of this did. Missions guard against
    # it; the answer rung had skipped the guard.
    from . import chat_engine as CE
    eng = await CE.answer_engine()          # the person's choice, else whatever is installed here (raises with what to install)
    if eng in CE.CLI:
        return await CE.ask_as(eng, agent, brief, timeout)
    if eng == "ollama":                     # no OpenCode: the local model answers on its own
        if not await _ensure_ollama():
            raise RuntimeError("the local model is not running and could not be started")
        touch_ollama()
        return await CE.ask_local(agent, brief, timeout)
    if CE.needs_ollama():                   # only when the answer's model actually goes through Ollama
        if not await _ensure_ollama():
            raise RuntimeError("the local model is not running and could not be started")
        touch_ollama()
    pinned = CE.scratch_model()
    wt = OCM.SCRATCH_DIR
    wt.mkdir(parents=True, exist_ok=True)
    if not (wt / ".git").exists():
        await OCM._git(wt, "init")
        await OCM._git(wt, "-c", "user.email=hub@local", "-c", "user.name=Agent Hub",
                       "commit", "--allow-empty", "-m", "scratch")
    OCM.materialize_agents(wt, base_branch="base", slug="scratch", headless=True)
    env = os.environ.copy()
    env["XDG_DATA_HOME"] = str(wt / ".ocdata")
    env["OPENCODE_CONFIG"] = str(OCM.OPENCODE_CONFIG)
    LLMK.inject(env)
    _path_with_python(env)
    started = time.time()
    proc = await asyncio.create_subprocess_exec(
        OCM.OPENCODE_EXE, "run", "--dir", str(wt), "--agent", agent, "--format", "json", *(["-m", pinned] if pinned else []), brief,
        cwd=str(wt), env=env, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    _assign_to_job(proc.pid)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        raise TimeoutError(f"{agent} did not answer in {int(timeout)}s")
    parts, failure = [], ""
    for line in out.decode("utf-8", "replace").splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if ev.get("type") == "error":
            err = ev.get("error") or {}
            failure = str((err.get("data") or {}).get("message") or err.get("name") or "the agent reported an error")
            continue
        parts.append((ev.get("part") or {}).get("text", ""))
    text = chr(10).join(p for p in parts if p).strip()
    if failure and not text:
        # Say what went wrong. Returning "" made the router tell the person the
        # agent "finished with nothing to say", which is not what happened.
        raise RuntimeError(f"the {agent} agent could not run: {failure[:160]}")
    # An agent told to write a file wrote one during this run; that is the answer.
    for pattern in _ANSWER_GLOBS:
        for f in sorted(wt.glob(pattern), key=lambda x: x.stat().st_mtime, reverse=True):
            if f.stat().st_mtime >= started - 1:
                body = f.read_text(encoding="utf-8", errors="replace").strip()
                if body:
                    return body[:6000]
    return text[:6000]


@routes.get("/api/missions")
async def api_board(request: web.Request) -> web.Response:
    _reconcile_orphans()
    ms = sorted(S.m.values(), key=lambda x: x.created, reverse=True)
    return web.json_response({"missions": [m.summary() for m in ms]})


async def _resolve_ref(ref: str) -> dict | None:
    ref = (ref or "").strip()
    if ref.startswith("new:"):
        return await _scaffold_new_project(ref[4:])
    return _resolve_project(ref)


@routes.post("/api/missions")
async def api_dispatch(request: web.Request) -> web.Response:
    b = await _body(request)
    brief = (b.get("brief") or "").strip()
    if not brief:
        raise web.HTTPBadRequest(text="a brief is required")
    kind = b.get("kind") if b.get("kind") in ("single", "team", "parallel", "orchestrator") else "single"
    model = b.get("model") or None
    runtime = b.get("runtime") if b.get("runtime") in RUNTIMES else None   # none chosen: the first engine installed here

    # project refs — a list for orchestrator, one for the rest
    refs = b.get("projects") or ([b["project"]] if b.get("project") else [])
    resolved: list[dict] = []
    seen: set[str] = set()
    try:
        for r in refs:
            p = await _resolve_ref(r)
            if p and p["path"] not in seen:
                seen.add(p["path"])
                resolved.append(p)
    except web.HTTPException:
        raise
    except Exception as exc:
        raise web.HTTPBadRequest(text=str(exc))
    if not resolved:
        raise web.HTTPBadRequest(text="pick at least one project (a real folder — not Scratch)")
    primary = resolved[0]
    agents = [a.strip() for a in (b.get("agents") or []) if a and a.strip()]
    profile = b.get("profile") if b.get("profile") in agent_knowledge.profiles() else "code"
    reference = bool(b.get("reference"))
    autonomy = b.get("autonomy") if b.get("autonomy") in ("ask", "plan", "auto") else "plan"

    try:
        if kind == "orchestrator":
            if len(resolved) > 1:
                names = ", ".join(p["name"] for p in resolved)
                brief = (f"Projects you may assign sub-missions to: {names}. Each sub-mission's "
                         f"\"project\" field must be one of those names (or \"same\" for "
                         f"{primary['name']}).\n\n" + brief)
            known = {a["name"] for a in agent_knowledge.list_agents()}
            m = await dispatch(primary, brief, "orchestrator", "orchestrator", model=model, runtime=runtime,
                               agents=[a for a in agents if a in known], profile=profile, reference=reference, autonomy=autonomy)
            return web.json_response(m.summary())

        if kind == "team":
            roster = agents or [(b.get("agent") or "coder").strip()]
            m = await dispatch(primary, brief, roster[0], "team", model=model, agents=roster, runtime=runtime,
                               profile=profile, reference=reference)
            return web.json_response(m.summary())

        if kind == "parallel":
            roster = agents or [(b.get("agent") or "coder").strip()]
            gid = "g" + uuid.uuid4().hex[:8]
            out = [(await dispatch(primary, brief, ag, "single", model=model, group_id=gid, runtime=runtime,
                                   profile=profile, reference=reference)).summary()
                   for ag in roster]
            return web.json_response({"group": gid, "missions": out})

        agent = (b.get("agent") or "coder").strip()
        m = await dispatch(primary, brief, agent, "single", model=model, runtime=runtime,
                           profile=profile, reference=reference)
        return web.json_response(m.summary())
    except web.HTTPException:
        raise
    except Exception as exc:
        raise web.HTTPBadRequest(text=str(exc))


@routes.get("/api/missions/{id}")
async def api_detail(request: web.Request) -> web.Response:
    m = S.m.get(request.match_info["id"])
    if not m:
        raise web.HTTPNotFound(text="no such mission")
    # live changed-files for an in-flight or disk-recovered mission so RESULT isn't stale
    if m.status in ("running", "orphaned") and Path(m.worktree).is_dir():
        try:
            m.changed_files = await OCM.ak_status.worktree_changed_files(Path(m.worktree))
        except Exception:
            pass
    d = m.summary()
    d["changed_files"] = m.changed_files
    d["events"] = _parse_events_text(list(S.events.get(m.id, [])))
    d["runmap"] = _run_stats(m)
    d["children"] = [c.summary() for c in S.m.values() if c.parent_id == m.id]
    d["judge"] = _judge_view(m)
    try:
        from . import schedule as _SCH
        d["schedule"] = _SCH.for_mission(m.id)
    except Exception:
        d["schedule"] = None
    return web.json_response(d)


def _node_rows(jsonl: Path, node: str, text_max: int = 400) -> list[dict]:
    """Transcript rows for ONE pipeline node, read from mission.jsonl (persistent, unlike the in-memory tail).
    Segments are delimited by the hub_run markers: `orch` = the orchestrator's calls, `<step id>` = that step
    (+ its idle-nudges), `gate` = hub-check fixes and review revisions."""
    try:
        lines = jsonl.read_text(encoding="utf-8", errors="replace").splitlines()
    except Exception:
        return []
    owner, cur_match, evs = "", False, []
    for l in lines:
        try:
            e = json.loads(l)
        except Exception:
            continue
        if e.get("type") == "hub_run":
            ph, ag = e.get("phase") or "", e.get("agent") or ""
            mo = re.match(r"step (\S+) ", ph)
            if mo:
                owner = mo.group(1)
                who = owner
            elif ph.startswith(("fix ", "revise", "re-review")):
                who = "gate"
            elif ph.startswith("nudge"):
                who = owner
            else:
                who = "orch" if ag == "orchestrator" else owner
            cur_match = (who == node) or node == "all"
            if cur_match:
                evs.append({"type": "step_start", "part": {"phase": f"{ag} · {ph or 'run'} · {(e.get('model') or '').replace('opencode/', '').replace('ollama/', '')}"}})
            continue
        if cur_match:
            evs.append(e)
    return _parse_events_text(evs, text_max)


@routes.get("/api/missions/{id}/rows")
async def api_rows(request: web.Request) -> web.Response:
    m = S.m.get(request.match_info["id"])
    if not m:
        raise web.HTTPNotFound(text="no such mission")
    node = request.query.get("node", "orch")
    tmax = 8000 if request.query.get("full") else 400
    rows = await asyncio.get_running_loop().run_in_executor(
        None, _node_rows, Path(m.worktree) / ".ocdata" / "mission.jsonl", node, tmax)
    return web.json_response({"rows": rows, "live": m.status == "running"})


@routes.get("/api/missions/{id}/events")
async def api_events(request: web.Request) -> web.StreamResponse:
    m = S.m.get(request.match_info["id"])
    if not m:
        raise web.HTTPNotFound(text="no such mission")
    resp = web.StreamResponse(headers={"Content-Type": "text/event-stream",
                                       "Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
    await resp.prepare(request)
    sent = 0
    try:
        while True:
            evs = list(S.events.get(m.id, []))
            rows = _parse_events_text(evs)
            for r in rows[sent:]:
                await resp.write(f"data: {json.dumps(r)}\n\n".encode())
            sent = len(rows)
            if m.status not in _ACTIVE:
                await resp.write(f"data: {json.dumps({'k':'done','text':m.status})}\n\n".encode())
                break
            await asyncio.sleep(1.5)
    except (asyncio.CancelledError, ConnectionResetError):
        pass
    return resp


@routes.get("/api/missions/{id}/diff")
async def api_diff(request: web.Request) -> web.Response:
    m = S.m.get(request.match_info["id"])
    if not m:
        raise web.HTTPNotFound(text="no such mission")
    wt = Path(m.worktree)
    rel = request.query.get("path")
    if rel:
        return web.Response(text=await OCM.ak_status.worktree_file_diff(wt, rel),
                            content_type="text/plain")
    await OCM._git(wt, "add", "-N", "--", *OCM._SCAFFOLD_EXCLUDE, ".")
    _, out = await OCM._git(wt, "--no-pager", "diff", m.base_branch, "--", *OCM._SCAFFOLD_EXCLUDE)
    return web.Response(text=out, content_type="text/plain")


@routes.post("/api/missions/{id}/abort")
async def api_abort(request: web.Request) -> web.Response:
    await abort(request.match_info["id"])
    return web.json_response({"ok": True})


@routes.post("/api/missions/{id}/apply")
async def api_apply(request: web.Request) -> web.Response:
    return web.json_response(await apply(request.match_info["id"]))


@routes.post("/api/missions/{id}/discard")
async def api_discard(request: web.Request) -> web.Response:
    """Stop the mission and delete its working copy — the row stays on the board
    as `discarded` (history). Use /forget to remove the row entirely."""
    await discard(request.match_info["id"])
    return web.json_response({"ok": True})


@routes.post("/api/missions/{id}/archive")
async def api_archive(request: web.Request) -> web.Response:
    """Put it away without deciding on it.

    Gmail's archive, not its delete: the working copy and the transcript stay, so
    an archived ask can still be read and its diff still applied. A run that is
    still going is stopped first — archiving something mid-flight and leaving it
    running would be the worst of both.
    """
    mid = request.match_info["id"]
    m = S.m.get(mid)
    if not m:
        raise web.HTTPNotFound(text="no such ask")
    if m.status in ("running", "queued", "blocked"):
        await abort(mid)
    async with S.lock(mid):
        m.status = "archived"
        S.save(m)
    return web.json_response({"ok": True, "status": "archived"})


@routes.post("/api/missions/{id}/forget")
async def api_forget(request: web.Request) -> web.Response:
    await forget(request.match_info["id"])
    return web.json_response({"ok": True})


@routes.post("/api/missions/{id}/retry")
async def api_retry(request: web.Request) -> web.Response:
    b = await _body(request)
    m = await retry(request.match_info["id"], model=(b.get("model") or None))
    return web.json_response(m.summary())


@routes.post("/api/missions/{id}/continue")
async def api_continue(request: web.Request) -> web.Response:
    b = await _body(request)
    msg = (b.get("message") or "").strip()
    if not msg:
        raise web.HTTPBadRequest(text="message required")
    await continue_(request.match_info["id"], msg)
    return web.json_response({"ok": True})


@routes.post("/api/missions/{id}/answer")
async def api_answer(request: web.Request) -> web.Response:
    """Answer the orchestrator's clarifying questions; it then plans (no further questions)."""
    b = await _body(request)
    ans = b.get("answers")
    if not isinstance(ans, list):
        raise web.HTTPBadRequest(text="answers: [{q, a}] required")
    m = await answer(request.match_info["id"], [a for a in ans if isinstance(a, dict)])
    return web.json_response(m.summary())


@routes.post("/api/missions/{id}/plan")
async def api_edit_plan(request: web.Request) -> web.Response:
    """Edit the plan before DISPATCH: steps [{id, agent, brief, depends_on, model?}] (agent/model/brief/deps/removal)."""
    m = S.m.get(request.match_info["id"])
    if not m or m.status != "plan_ready":
        raise web.HTTPBadRequest(text="the plan can only be edited while it is waiting for DISPATCH")
    b = await _body(request)
    steps = _normalise_plan(b.get("steps") or [], _allowed_agents(m))
    if not steps:
        raise web.HTTPBadRequest(text="a plan needs at least one step with a brief")
    m.plan = steps
    S.save(m)
    return web.json_response(m.summary())


@routes.post("/api/missions/{id}/resume")
async def api_resume(request: web.Request) -> web.Response:
    b = await _body(request)
    m = await resume(request.match_info["id"], (b.get("from_step") or None))
    return web.json_response(m.summary())


_IMG_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg"}


@routes.get("/api/missions/{id}/file")
async def api_file(request: web.Request) -> web.StreamResponse:
    """The CONTENT of one result file (not a diff) so you can read what the agents produced."""
    m = S.m.get(request.match_info["id"])
    if not m or not m.worktree:
        raise web.HTTPNotFound(text="no such mission")
    rel = (request.query.get("path") or "").replace("\\", "/").lstrip("/")
    wt = Path(m.worktree).resolve()
    f = (wt / rel).resolve()
    if not rel or rel.startswith(_DENY_PATHS) or (wt != f and wt not in f.parents) or not f.is_file():
        raise web.HTTPNotFound(text="no such file")
    if request.query.get("raw"):
        return web.FileResponse(f)
    ext = f.suffix.lower()
    if ext in _IMG_EXT and ext != ".svg":
        return web.json_response({"kind": "image", "size": f.stat().st_size, "path": rel})
    try:
        data = f.read_bytes()
    except Exception as exc:
        raise web.HTTPNotFound(text=str(exc))
    if b"\x00" in data[:4000]:
        return web.json_response({"kind": "binary", "size": len(data), "path": rel})
    return web.json_response({"kind": "text", "path": rel, "size": len(data), "truncated": len(data) > 200000,
                              "text": data[:200000].decode("utf-8", "replace")})


@routes.post("/api/missions/{id}/run-plan")
async def api_run_plan(request: web.Request) -> web.Response:
    """DISPATCH: run the orchestrator's plan as one pipeline in the mission's working copy."""
    b = await _body(request)
    m = await run_plan(request.match_info["id"], use_suggested=bool(b.get("use_suggested")))
    return web.json_response(m.summary())


@routes.post("/api/missions/{id}/dispatch")
async def api_dispatch_one(request: web.Request) -> web.Response:
    """Promote one 'proposed' orchestrator child to a running mission."""
    m = S.m.get(request.match_info["id"])
    if not m or m.status != "proposed":
        raise web.HTTPBadRequest(text="not a proposed mission")
    proj = {"slug": m.project_slug, "name": m.project_name, "path": m.project_path}
    child = await dispatch(proj, m.brief, m.agent, "single", parent_id=m.parent_id,
                           depends_on=m.depends_on)
    child.__dict__["_plan_id"] = m.__dict__.get("_plan_id")
    S.forget(m.id)
    return web.json_response(child.summary())


@routes.post("/api/missions/plan/{id}/dispatch-all")
async def api_dispatch_all(request: web.Request) -> web.Response:
    parent = request.match_info["id"]
    out = []
    for m in [x for x in S.m.values() if x.parent_id == parent and x.status == "proposed"]:
        proj = {"slug": m.project_slug, "name": m.project_name, "path": m.project_path}
        child = await dispatch(proj, m.brief, m.agent, "single", parent_id=parent,
                               depends_on=m.depends_on)
        child.__dict__["_plan_id"] = m.__dict__.get("_plan_id")
        S.forget(m.id)
        out.append(child.summary())
    return web.json_response({"dispatched": out})


@routes.post("/api/missions/{id}/transcript")
async def api_transcript(request: web.Request) -> web.Response:
    b = await _body(request)
    return web.json_response(await transcript(request.match_info["id"], request.host, (b.get("session_id") or None)))


@routes.post("/api/missions/{id}/folder")
async def api_open_folder(request: web.Request) -> web.Response:
    return web.json_response(await open_folder(request.match_info["id"]))


@routes.get("/api/model-policy")
async def api_get_model_policy(request: web.Request) -> web.Response:
    pol = agent_knowledge.model_policy()
    return web.json_response({
        "policy": pol,
        "resolved": agent_knowledge.resolved_default_model(),
        "fast_free": agent_knowledge.FAST_FREE_MODEL,
        "local": agent_knowledge.LOCAL_MODEL,
        "has_paid_key": agent_knowledge._paid_provider_model() is not None,
    })


@routes.post("/api/model-policy")
async def api_set_model_policy(request: web.Request) -> web.Response:
    b = await _body(request)
    agent_knowledge.set_model_policy((b.get("policy") or "auto").strip())
    return web.json_response({"ok": True, "policy": agent_knowledge.model_policy()})


@routes.get("/api/chat-engine")
async def api_get_chat_engine(request: web.Request) -> web.Response:
    """Who answers chat: the person's choice, and which choices this machine can use right now."""
    from . import chat_engine as CE
    return web.json_response(CE.status())


@routes.post("/api/chat-engine/sign-in")
async def api_sign_in(request: web.Request) -> web.Response:
    """Open the chosen command's own sign-in in a terminal window. Only on the person's press."""
    from . import chat_engine as CE
    b = await _body(request)
    eng = str(b.get("engine") or "")
    if eng not in CE.CLI:
        raise web.HTTPBadRequest(text="engine must be claude-code or codex")
    try:
        return web.json_response({"ok": True, "say": CE.open_sign_in(eng)})
    except RuntimeError as exc:
        return web.json_response({"ok": False, "say": str(exc)})


@routes.post("/api/chat-engine")
async def api_set_chat_engine(request: web.Request) -> web.Response:
    from . import chat_engine as CE
    b = await _body(request)
    try:
        CE.set_engine(str(b.get("engine") or "follow"))
    except ValueError as exc:
        raise web.HTTPBadRequest(text=str(exc))
    return web.json_response(CE.status())


@routes.get("/api/llm/status")
async def api_llm_status(request: web.Request) -> web.Response:
    """What each way of reaching a model is doing: Ollama here, the Zen free models, Claude Code, API keys. Reads the last check; asks only cheap things live."""
    from ..agent_knowledge import llm_status as LS
    return web.json_response(await LS.snapshot())


@routes.post("/api/llm/check")
async def api_llm_check(request: web.Request) -> web.Response:
    """Ask each cloud model and each free model one question now (about 15 s). {"deep": true} also loads this PC's default model once, then unloads it."""
    from ..agent_knowledge import llm_status as LS
    try:
        deep = bool((await request.json()).get("deep"))
    except Exception:  # noqa: BLE001
        deep = False
    return web.json_response(await LS.snapshot(check=True, deep=deep))


def setup(app: web.Application) -> None:
    async def _on_startup(_app: web.Application) -> None:
        S.load()
        _reconcile_orphans()
        _app["missions_watchdog"] = asyncio.create_task(_watchdog())
        asyncio.get_running_loop().run_in_executor(None, OCM._known_models)      # warm `opencode models` (1.2 s) off the request path

    async def _on_cleanup(_app: web.Application) -> None:
        t = _app.get("missions_watchdog")
        if t:
            t.cancel()

    app.on_startup.append(_on_startup)
    app.on_cleanup.append(_on_cleanup)
