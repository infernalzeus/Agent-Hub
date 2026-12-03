"""The hub's voice / chat assistant: what the TALK button (and the Missions input bar) talk to.

  speech -> text        local faster-whisper on this PC (or the browser's speech API as a fallback)
  text -> reply+action  1. rules for the obvious commands (instant)  2. small talk (instant)  3. the local/cloud Ollama model, given a
                        snapshot of the hub, the list of things it CAN do and the list of things it CANNOT (it must say so plainly)
  reply -> speech       Microsoft's neural voices through edge-tts (only the reply text leaves this PC), browser voice as the fallback

The microphone is always the one on the device whose browser is open (phone or PC); the audio is uploaded here to be transcribed.

Everything the assistant can do is an entry in ACTIONS below: id, arguments, whether it needs a yes first, and what it does. The model may
only pick from that list; the server re-validates every action, so a made-up mission id or an action that does not fit the mission's
state is refused with an explanation instead of being run.

  GET  /api/voice/status         {whisper, model, note}
  GET  /api/voice/voices         the selectable speaking voices
  POST /api/voice/transcribe     raw audio -> {text}
  POST /api/voice/chat           {text, history?, mission?} -> {say, action?, confirm, url?, backend, heard}
  POST /api/voice/act            {id, args} -> {say, url?}         runs an action (after the user said yes when it needs one)
  POST /api/voice/speak          {text, voice?} -> audio/mpeg
  GET  /smith-icon.png
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import shutil
import sys
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.parse import quote, quote_plus

from aiohttp import web

from .. import agent_knowledge, decide as DEC
from ..config import logger
from .. import runtime as RT

from .. import config

routes = web.RouteTableDef()

# ── what the assistant can do ────────────────────────────────────────────────────────────────────────────────────────
PAGES = {"missions": "/missions", "agents": "/agents", "graph": "/graph", "locations": "/setup", "yard": "/yard", "hub": "/"}
ACTIONS = {
    "open_page": {"desc": "Open a page: missions, agents, graph, locations, yard (the practice yard), hub.", "args": "page", "confirm": False},
    "status": {"desc": "Say what is waiting for the user and what is running, hub-wide.", "args": "", "confirm": False},
    # An automation that stops to ask is useless if the answer can only be typed.
    "automation_waiting": {"desc": "Say which automation runs are waiting, and what each one is waiting for.", "args": "", "confirm": False},
    "automation_answer": {"desc": "Answer what an automation run asked for, by voice: the value goes to the run that is waiting.", "args": "value, run (optional)", "confirm": True},
    "automation_approve": {"desc": "Approve the step an automation run is holding at.", "args": "run (optional)", "confirm": True},
    "mission_info": {"desc": "Explain one ask: its state, progress, open questions, checks, and what the user should do next.", "args": "mission", "confirm": False},
    "open_mission": {"desc": "Open the Missions page on one specific ask AND read its summary aloud (use when the user says open it, show me, read it).", "args": "mission", "confirm": False},
    "new_ask": {"desc": "Open the new-ask form filled with the user's words (optionally for a named project).", "args": "text, project", "confirm": False},
    "answer_defaults": {"desc": "Answer an ask's clarifying questions with the recommended defaults so it carries on planning.", "args": "mission", "confirm": True},
    "run_plan": {"desc": "Start an ask's plan (the same as RUN PIPELINE).", "args": "mission", "confirm": True},
    "apply": {"desc": "APPLY a finished ask: merge its work into the project.", "args": "mission", "confirm": True},
    "discard": {"desc": "DISCARD an ask and delete its working copy.", "args": "mission", "confirm": True},
    "pause": {"desc": "Pause one running ask, or every running ask when no mission is given.", "args": "mission (optional)", "confirm": True},
    "resume": {"desc": "Resume a paused or stopped ask.", "args": "mission", "confirm": True},
    "remember_fact": {"desc": "The user states or corrects a fact about themselves: their location (a town), timezone, name or units. key is one of location, timezone, name, units; value is just the town / zone / name, not the sentence.", "args": "key, value", "confirm": True},
    "start_mission": {"desc": "Start an autonomous mission: agents work on the user's request inside a copy of the named project and stop at a review. Only for real project work.", "args": "project, text", "confirm": True},
    "rename_routine": {"desc": "Rename the routine that was just recorded and saved.", "args": "name", "confirm": False},
    "open_address": {"desc": "Open an app the hub has ingested through the address Windows registered for it (for example obsidian://), checking a window appears.", "args": "name", "confirm": False},
    "ingest_installed": {"desc": "Read an installed Electron app's own files (with REA) to see what it exposes; changes nothing and offers the result for review.", "args": "name", "confirm": False},
    "ingest_app": {"desc": "Ingest a web app from a git URL so the hub can run it (starts an ingest ask that waits for review).", "args": "url", "confirm": True},
    "pc_control": {"desc": "Switch PC control (click, type, apps on this computer, for TALK and OpenCode agents) on or off.", "args": "state: on|off", "confirm": False},
    "ytdl_download": {"desc": "Download a video or audio with the Hub's own downloader (Media Vault, yt-dlp) after the user says yes. Use for download requests; never click through a web page for this.", "args": "url, format (video|audio), title", "confirm": True},
    "pc_steps": {"desc": "Do a task on a web page or in an app from discrete steps the user gave (go to, click, type, press, expect), checking each step on screen. Offered after the user writes 'steps: ...', never chosen by a model.", "args": "steps, request", "confirm": True},
    "pc_path": {"desc": "Press a short, shown path of controls in a Windows app (for example open its navigation, then the item asked for), checking each step. Offered by the PC pipeline, never chosen by a model.", "args": "app, then, request, steps", "confirm": True},
    "pc_direct": {"desc": "Carry out a bounded PC command directly: open Edge, YouTube, Google, or a web search. PC control must be on.", "args": "kind, value (optional)", "confirm": False},
    "media": {"desc": "Pause, resume, skip to the next song or go back, through the Windows media session, whatever player is open. Rules only.", "args": "command: pause|play|next|previous", "confirm": False},
    "desktop_task": {"desc": "Do something INSIDE an installed app on this computer - play a song or a playlist, open a page, search, press a control. It opens the app, works it step by step from its real controls, checks the result (for music: that the system says it is playing) and keeps what worked as a routine. Use it for any such request; never say you cannot control an app.", "args": "app (the installed app's name), goal (what to do inside it, in the user's words)", "confirm": False},
    "pc_app": {"desc": "Open a named application on this computer through the PC-control App tool and learn its launch routine. 'then' is the rest of the request, if the sentence asked for something inside the app as well.", "args": "app, request, then", "confirm": False},
    # The three ways the half of a request that lives inside another app's window
    # can be finished. Each is offered by pc_app's own answer, never chosen by a
    # model, and each needs a yes: they move a real mouse on a real desktop.
    "pc_do": {"desc": "Click a named element in an app's window, after the user agreed to it, and keep it as a routine.", "args": "app, then, request, name, control, window", "confirm": True},
    "pc_pick": {"desc": "List the matching things on screen when more than one could have been meant.", "args": "app, then", "confirm": False},
    "pc_record": {"desc": "Start recording so the user can demonstrate the step the hub could not work out.", "args": "then", "confirm": True},
    "pc_task": {"desc": "Use a fresh OpenCode Quick Chat with PC control to carry out an explicit desktop request.", "args": "text, state (optional: on)", "confirm": False},
    "mcp_status": {"desc": "Report which MCP servers OpenCode has configured, and what that means the assistant can and cannot do.", "args": "", "confirm": False},
    "list_projects": {"desc": "List the project folders the hub knows.", "args": "", "confirm": False},
    "list_agents": {"desc": "List the agents (personas) and what each does.", "args": "", "confirm": False},
}
def limits() -> list:
    from . import mcp as MCP
    win = MCP.pc_server()
    if not win:
        pc = "Control the rest of the PC: NOT possible; no MCP server is configured. It would need PC control installed (Settings > Tools > PC control > INSTALL) and the user's approval."
    elif not win["installed"]:
        pc = "Control the rest of the PC: NOT possible; a PC-control entry exists but its program is missing."
    elif not win["enabled"]:
        pc = ("Control the rest of the PC: currently OFF. PC control is installed and can be switched on with pc_control (needs a yes); until then, say that PC control "
              "is off and offer to switch it on. Never say you are unable to control an app.")
    else:
        pc = ("Control the rest of the PC: ON. You CAN work inside any installed app (play music, open a playlist, search, press controls): use the desktop_task action "
              "with the app's name and the goal. You see the app's real controls and check the result, so do not say you cannot control it.")
    return [pc,
            "Add, edit or remove MCP servers by voice: NOT built. You can only report them and switch PC control on or off.",
            "Change folder locations by voice: NOT built; you can open the Settings page.",
            "Read out or take a web address reliably from speech: NOT reliable; ask the user to type the URL in the text box.",
            "Edit code or documents directly: NOT possible; that is what an ask (a mission) is for."]


# rule patterns for the obvious commands (matched against the lower-cased utterance)
# "ingest an app" captured "an" as the app's name and said "Reading an." The words that are not a name:
_NOT_AN_APP_NAME = {"", "a", "an", "the", "app", "apps", "application", "one", "it", "something"}

_REGEX_COMMANDS = [          # kept only as a fallback if hub/commands.json is missing or unreadable
    {"id": "open_missions", "action": ("open_page", {"page": "missions"}), "rx": [r"\b(open|show|go to|take me to|bring up|view)\b.*\b(missions?|asks?)\b", r"^(the )?missions?( page)?$"]},
    {"id": "open_agents", "action": ("open_page", {"page": "agents"}), "rx": [r"\b(open|show|go to|take me to|bring up|view)\b.*\bagents?\b", r"^(the )?agents?( page)?$"]},
    {"id": "open_graph", "action": ("open_page", {"page": "graph"}), "rx": [r"\b(open|show|go to|take me to|bring up|view)\b.*\b(graph|projects map)\b", r"^(the )?graph$"]},
    {"id": "open_locations", "action": ("open_page", {"page": "locations"}), "rx": [r"\b(open|show|go to|take me to|bring up|change|edit)\b.*\b(locations?|settings|setup|folders?|paths?)\b"]},
    {"id": "open_hub", "action": ("open_page", {"page": "hub"}), "rx": [r"\b(go|take me|back)\b.*\b(home|hub|main menu|dashboard)\b", r"^(home|main menu|dashboard)$"]},
    {"id": "new_ask", "action": ("new_ask", None), "rx": [r"^ask (?:the )?hub (?:to |for )?(?P<arg>.+)$", r"^(?:please )?(?:start |make |create )?(?:a )?(?:new )?(?:ask|mission)(?: to| for| about| that)? (?P<arg>.+)$"]},
    {"id": "status", "action": ("status", {}), "rx": [r"\b(status|what(?:'s| is| are)? (?:waiting|running|happening|going on)|anything (?:waiting|needs me|running|in progress|active|going on)|any updates?|inbox|what(?:'s| is) in progress)\b"]},
    {"id": "pause_all", "action": ("pause", {}), "rx": [r"\b(stop|pause|halt)\b.*\b(everything|all|running|agents?|asks?|missions?)\b"]},
]
def _load_commands() -> list:
    """The command phrases live in hub/commands.json (and your own commands_user.json) as templates."""
    try:
        from .. import templates as _T
        got = _T.load_commands()
        if {c["id"] for c in got} >= {c["id"] for c in _REGEX_COMMANDS}:
            return got
    except Exception as exc:
        logger.info("voice: command templates unavailable, using built-in rules: %s", exc)
    return _REGEX_COMMANDS


COMMANDS = _load_commands()
_BY_ID = {c["id"]: c for c in COMMANDS}
INTRO = "Good evening. I can open pages, report on your asks, or start an ingest. State your objective."
_GREET = re.compile(r"^(hello|hi|hey|good (morning|afternoon|evening))\b")


def smalltalk(text: str, history: list) -> "str | None":
    """Instant replies for chit-chat. The introduction is given once per conversation; after that a greeting gets a short, varied answer."""
    t = _clean(text)
    said = [h for h in (history or []) if h.get("role") in ("assistant", "hub")]
    n = len(said)
    if re.search(r"\bhow are you\b", t):
        return "I'm operational. How may I assist?"
    if re.fullmatch(r"(?:(?:okay|ok|alright|right|yes|yeah)\s*)+", t):
        return "Acknowledged. State your next request when ready."
    if re.fullmatch(r"(?:stop|cancel|never mind|that's enough|that is enough)", t):
        return "Understood. I'll stand by."
    if _GREET.search(t):
        if not any("I can open pages" in str(h.get("text", "")) for h in said):
            return INTRO
        if "again" in t:
            return "Good evening. What do you need?"
        return ["Good evening. How may I assist?", "I'm listening. State your request.", "Good evening. What do you need?"][n % 3]
    if re.search(r"^(thanks|thank you|cheers)\b", t):
        return ["You're welcome.", "At your service.", "Certainly."][n % 3]
    return None


def _clean(text: str) -> str:
    t = re.sub(r"[^\w\s'’-]", " ", (text or "").lower())
    return re.sub(r"\s+", " ", t.replace("’", "'")).strip()


_COMMAND_WORDS = ("ingest", "inspect", "analyse", "analyze", "record", "rename", "launch", "pause", "resume", "discard", "apply")
_FILLER = re.compile(r"^(?:(?:hey|ok|okay|agent|hub|um|uh|so|please|can you|could you)\s+)+")


def _forgive(t: str) -> str:
    """Put a command word back when the recogniser got a letter or two wrong ("injust" -> "ingest").

    Only the first two words, and only against the words commands actually start with: a
    sentence is never rewritten, a mistyped verb is.
    """
    import difflib
    t = _FILLER.sub("", t)
    words = t.split()
    for i in range(min(2, len(words))):
        w = words[i]
        if len(w) < 5 or w in _COMMAND_WORDS:
            continue
        best = [c for c in difflib.get_close_matches(w, _COMMAND_WORDS, n=1, cutoff=0.65) if c[0] == w[0] and abs(len(c) - len(w)) <= 2]
        if best:
            words[i] = best[0]
            break
    return " ".join(words)


def match_rules(text: str) -> "tuple[dict, str, float] | None":
    t = _forgive(_clean(text))
    if not t:
        return None
    for c in [_BY_ID["new_ask"], _BY_ID["pause_all"]] + [x for x in COMMANDS if x["id"] not in ("new_ask", "pause_all")]:
        for rx in c["rx"]:
            m = re.search(rx, t)
            if m:
                arg = (m.groupdict().get("arg") or "").strip()
                if c["id"] == "new_ask" and len(arg) < 3:
                    continue
                return c, arg, 1.0
    return None


# ── the hub, as the assistant sees it ────────────────────────────────────────────────────────────────────────────────
_WAITING = ("needs_input", "plan_ready", "awaiting_review", "paused")
_SHORT = {"needs_input": "waiting for answers", "plan_ready": "plan ready, waiting for you to run it", "awaiting_review": "finished, waiting for your review",
          "paused": "paused", "running": "running", "queued": "queued", "failed": "failed", "timed_out": "timed out", "applied": "applied",
          "discarded": "discarded", "orphaned": "recovered from disk"}


def _missions() -> list:
    from . import missions as M
    return sorted((m for m in M.S.m.values() if m.status != "orphaned"), key=lambda m: -(m.created or 0))


def status_line() -> str:
    ms = _missions()
    need = [m for m in ms if m.status in _WAITING]
    run = [m for m in ms if m.status in ("running", "queued")]
    if not need and not run:
        return "Nothing is waiting for you and nothing is running."
    bits = []
    if need:
        bits.append(f"{len(need)} ask{'s' if len(need) != 1 else ''} waiting for you")
    if run:
        bits.append(f"{len(run)} running")
    return ", ".join(bits).capitalize() + "."


def snapshot(mission_id: str | None = None) -> str:
    ms = _missions()[:12]
    lines = []
    for m in ms:
        done = sum(1 for s in (m.plan or []) if s.get("status") == "done")
        prog = f", {done}/{len(m.plan)} steps done" if m.plan else ""
        lines.append(f"- {m.id}: {m.project_name} | {_SHORT.get(m.status, m.status)}{prog} | \"{(m.brief or '').splitlines()[0][:70] if m.brief else ''}\"")
    cur = ""
    if mission_id:
        m = next((x for x in ms if x.id == mission_id), None)
        if m:
            cur = f"\nThe user is looking at ask {m.id} ({m.project_name}) right now."
            if m.status == "needs_input" and m.questions:
                cur += " Its questions: " + "; ".join(q.get("q", "") for q in m.questions[:3]) + "."
            if m.error:
                cur += f" Its error: {m.error[:120]}."
    return ("Asks (newest first):\n" + "\n".join(lines) if lines else "There are no asks yet.") + cur


def _mcp_servers() -> dict:
    try:
        from . import opencode as OCM
        return (json.loads(Path(OCM.OPENCODE_CONFIG).read_text(encoding="utf-8")).get("mcp") or {})
    except Exception:
        return {}


def capabilities_text() -> str:
    can = "\n".join(f"- {k}({v['args']}): {v['desc']}{' [needs the user to say yes first]' if v['confirm'] else ''}" for k, v in ACTIONS.items())
    return "YOU CAN DO (action ids):\n" + can + "\n\nYOU CANNOT DO (say so plainly, and say what would be needed):\n" + "\n".join("- " + x for x in limits())


def machine_text() -> str:
    """What is on this PC, for the model: without it the model only knew about asks and said it could not do anything else."""
    try:
        from . import pc_control as PC
        hist = sorted(PC._launch_history().items(), key=lambda kv: -kv[1])[:12]
        with PC._db() as db:
            known = [r["title"] for r in db.execute("SELECT title FROM pc_routines WHERE status!='disabled' AND tool IN ('ui','surface') ORDER BY updated DESC LIMIT 10")]
    except Exception:
        hist, known = [], []
    lines = []
    if hist:
        lines.append("Apps the user opens: " + ", ".join(PC.display_app_name(a) for a, _ in hist) + ".")
    if known:
        lines.append("Things already learned on this PC (replayed with no thinking): " + "; ".join(known) + ".")
    return ("\n\nTHIS PC:\n" + "\n".join(lines)) if lines else ""


def help_text() -> str:
    return ("I can open pages, say what's waiting, explain an ask, start a new ask, answer its questions with the defaults, run, apply, discard, pause or resume one, "
            "ingest an app from a git address, and report on MCP servers or switch PC control on and off. I can't click things myself, add MCP servers, or read out web addresses reliably.")


# ── executing actions ────────────────────────────────────────────────────────────────────────────────────────────────
def _find(mid):
    from . import missions as M
    return M.S.m.get(str(mid or "").strip())


def _direct_pc_request(text: str) -> dict | None:
    """Recognise only bounded, launch-only TALK commands. Complex GUI work stays with MCP/Quick Chat."""
    t = _clean(text)
    # More specific actions must precede a generic "open YouTube" match.
    t = re.sub(r"\s*,\s*", " and ", t)                      # "open youtube, search X, play the first" reads as one chain
    patterns = (
        r"\b(?:search(?: (?:on|in))? youtube(?: for)?|search youtube for|open youtube (?:and |then )*search(?: for)?)\s+(.+)",
        r"\byoutube\s+(?:search|search for)\s+(.+)",
        # the YouTube part after the query: "search for trick2g on youtube (and play the first video)"
        r"\bsearch(?: for)?\s+(.+?)\s+(?:on|in) youtube\b(.*)",
    )
    for pattern in patterns:
        m = re.search(pattern, t)
        if m and len(m.group(1).strip()) >= 2:
            query = m.group(1).strip()
            if m.lastindex and m.lastindex >= 2 and m.group(2).strip():
                query = query + " " + m.group(2).strip()          # the rest goes through the same "and then ..." split below
            # "search X and open the latest video": the second half is a separate request, not part of the query.
            tail = re.match(r"^(.+?)\s+(?:and then|then|and)\s+((?:open|play|click|watch|download|go to|show|select|pick|press|start)\b.*)$", query)
            then = ""
            if tail:
                query, then = tail.group(1).strip(), tail.group(2).strip()
            out = {"kind": "url", "value": "https://www.youtube.com/results?search_query=" + quote_plus(query), "label": "that YouTube search"}
            if then:
                out["then"] = then
            return out
    if re.search(r"\b(open|launch|start)\b.*\b(edge|browser)\b", t):
        return {"kind": "edge"}
    if re.search(r"\b(open|launch|start|go to|take me to)\b.*\byoutube\b", t):
        return {"kind": "url", "value": "https://www.youtube.com/", "label": "YouTube"}
    if re.search(r"\b(open|launch|start|go to|take me to)\b.*\bgoogle\b", t):
        return {"kind": "url", "value": "https://www.google.com/", "label": "Google"}
    m = re.search(r"\b(?:search(?: (?:the )?(?:web|internet))?(?: for)?|google|look up)\s+(.+)", t)
    if m:
        query = m.group(1).strip()
        query = re.sub(r"\b(?:in|on|using) (?:the )?(?:edge|browser|google)\b", "", query).strip()
        if len(query) >= 2:
            return {"kind": "url", "value": "https://www.google.com/search?q=" + quote_plus(query), "label": "a web search"}
    return None

def _edge_executable() -> Path | None:
    roots = [os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"), os.environ.get("LOCALAPPDATA")]
    tails = [
        ("Microsoft", "Edge", "Application", "msedge.exe"),
        ("Microsoft", "Edge", "Application", "msedge.exe"),
        ("Microsoft", "Edge", "Application", "msedge.exe"),
    ]
    for root, tail in zip(roots, tails):
        candidate = Path(root, *tail) if root else None
        if candidate and candidate.is_file():
            return candidate
    found = shutil.which("msedge.exe") or shutil.which("msedge")
    return Path(found) if found else None


def browser_name() -> str:
    """The browser the Hub opens pages in, by its app name (what PC control reads and presses): Edge when it is installed, else Safari on a Mac."""
    if sys.platform == "darwin" and not Path("/Applications/Microsoft Edge.app").exists():
        return "Safari"
    return "Microsoft Edge"


def _launch_edge(url: str | None = None) -> None:
    if sys.platform == "darwin":                  # a Mac: the same browser every time, so what is learned in it can be replayed
        subprocess.Popen(["open", "-a", browser_name(), *([url] if url else [])],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
        return
    executable = _edge_executable()
    if executable:
        subprocess.Popen([str(executable), *( [url] if url else [] )], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
        return
    # Windows' registered Edge protocol is a safe fallback because `url` is generated above.
    os.startfile("microsoft-edge:" + (url or ""))


def _label(aid: str, args: dict) -> str:
    m = _find(args.get("mission")) if args.get("mission") else None
    on = f" for {m.project_name}" if m else ""
    return {"answer_defaults": "Answer with the defaults" + on, "run_plan": "Run the plan" + on, "apply": "Apply the work" + on, "discard": "Discard the ask" + on,
            "pause": "Pause " + (m.project_name if m else "every running ask"), "resume": "Resume" + on, "ingest_app": "Ingest " + str(args.get("url", ""))[:60],
            "pc_control": "Switch PC control " + str(args.get("state", "")),
            "start_mission": "Start a mission on " + str(args.get("project", "")),
            "ytdl_download": "Download " + str(args.get("title", "") or args.get("url", ""))[:60],
            "pc_steps": "Do the " + str(len(args.get("steps") or [])) + " steps",
            "pc_path": "Open the navigation and press the item for " + str(args.get("then", ""))[:50],
            "remember_fact": "Save " + str(args.get("value", "")) + " as your " + str(args.get("key", "location"))}.get(aid, aid)


async def run_action(aid: str, args: dict) -> dict:
    """Run one action. Returns {say, url?}; a refusal is a normal answer, not an error."""
    from . import missions as M
    args = args if isinstance(args, dict) else {}
    if aid not in ACTIONS:
        return {"say": "I don't have that ability."}
    try:
        if aid == "open_page":
            page = str(args.get("page", "")).lower()
            return {"say": f"Opening {page}.", "url": PAGES[page]} if page in PAGES else {"say": "I can open missions, agents, graph, locations or the hub."}
        if aid == "status":
            need = [m for m in _missions() if m.status in _WAITING][:4]
            more = ("  " + " ".join(f"{m.project_name}: {_SHORT[m.status]}." for m in need)) if need else ""
            return {"say": status_line() + more}
        if aid in ("automation_waiting", "automation_answer", "automation_approve"):
            from . import automations as A
            waiting = A.waiting_runs()
            if not waiting:
                return {"say": "Nothing is waiting on an automation."}

            def _pick():
                want = str(args.get("run") or "").strip().lower()
                if want:
                    for r in waiting:
                        if want in r["id"].lower() or want in r["name"].lower():
                            return r
                    return None
                return waiting[0] if len(waiting) == 1 else None

            if aid == "automation_waiting":
                lines = []
                for r in waiting[:4]:
                    if r["status"] == "awaiting_input":
                        step = next((x for x in r["steps"] if x["status"] == "awaiting_input"), {})
                        wants = ", ".join(n["label"] for n in (step.get("needs") or []))
                        lines.append(f"{r['name']} needs {wants or 'something'}.")
                    else:
                        lines.append(f"{r['name']} is waiting for you to approve a step.")
                return {"say": " ".join(lines), "url": "/automations"}

            run = _pick()
            if not run:
                names = ", ".join(r["name"] for r in waiting[:4])
                return {"say": f"Which one? {names}."}

            if aid == "automation_approve":
                if run["status"] != "awaiting_approval":
                    return {"say": f"{run['name']} is waiting for a value, not for approval."}
                await A.approve(run["id"], True)
                return {"say": f"Approved. {run['name']} is carrying on.", "url": "/automations"}

            value = str(args.get("value") or "").strip()
            if not value:
                return {"say": "Say the value and I'll pass it on."}
            if run["status"] != "awaiting_input":
                return {"say": f"{run['name']} is waiting for approval, not for a value."}
            step = next((x for x in run["steps"] if x["status"] == "awaiting_input"), {})
            needs = step.get("needs") or []
            if not needs:
                return {"say": "That run is not asking for anything just now."}
            # One value answers the one thing it asked for. Several at once by
            # voice would be guesswork about which went where.
            await A.provide(run["id"], {needs[0]["key"]: value})
            left = [n["label"] for n in (A.get_run(run["id"]) or {}).get("steps", [{}])[0].get("needs", [])]
            tail = f" It still needs {', '.join(left)}." if left else ""
            return {"say": f"Noted for {run['name']}.{tail}", "url": "/automations"}

        if aid == "list_projects":
            from ..agent_knowledge.projects import discover_projects
            ps = [p for p in discover_projects() if not p.get("readonly")]
            return {"say": f"There are {len(ps)} project folders. Some of them: " + ", ".join(p["name"] for p in ps[:6]) + "."}
        if aid == "list_agents":
            ags = [a for a in agent_knowledge.list_agents() if a["name"] not in agent_knowledge.UTILITY_AGENTS]
            return {"say": f"{len(ags)} agents, including " + ", ".join(a["name"] for a in ags[:7]) + ". Open the agents page for what each one does."}
        if aid == "mcp_status":
            s = _mcp_servers()
            if not s:
                return {"say": "No MCP servers are configured for OpenCode. So I can work inside the hub and its asks, but I can't control other programs or files on this PC. PC control (Settings > Tools) would add that, and I'd need your approval to install it."}
            names = ", ".join(f"{k}{'' if v.get('enabled', True) else ' (switched off)'}" for k, v in s.items())
            extra = " Say enable PC control to switch it on." if any(not v.get("enabled", True) for v in s.values()) else ""
            return {"say": f"OpenCode has {len(s)} MCP server{'s' if len(s) != 1 else ''}: {names}. I can report on them and switch PC control on or off, but not add or change servers.{extra}"}
        if aid == "media":
            from . import desktop_agent as DA
            return await DA.media_control(str(args.get("command") or ""))
        if aid == "desktop_task":
            from . import pc_control as PC
            app, goal = str(args.get("app") or ""), str(args.get("goal") or args.get("text") or "")
            if not app or not goal:
                return {"ok": False, "say": "Tell me which app, and what to do in it."}
            return await PC.launch_app(app, goal, goal)
        if aid == "pc_app":
            from . import pc_control as PC
            return await PC.launch_app(str(args.get("app") or ""), str(args.get("request") or args.get("app") or ""),
                                       str(args.get("then") or ""))
        if aid == "ytdl_download":
            from . import youtube as YT
            try:
                got = await YT.start_download(str(args.get("url") or ""), str(args.get("format") or "video"))
            except ValueError as exc:
                return {"ok": False, "say": f"I can't download that: {exc}."}
            title = str(args.get("title") or "it")[:60]
            return {"ok": True, "say": (f"Queued {title}; {got['position']} ahead of it." if got.get("queued")
                                        else f"Downloading {title}. It is in the video downloads folder when it finishes.")}
        if aid == "pc_steps":
            from . import pc_steps as PS
            why = PS.pc_ready()
            if why:
                return {"ok": False, "say": why}
            return await PS.run(args.get("steps") or [], str(args.get("request") or "steps"))
        if aid == "pc_path":
            from . import pc_control as PC
            return await PC.do_path(str(args.get("app") or ""), str(args.get("then") or ""),
                                    str(args.get("request") or ""), args.get("steps") or [])
        if aid == "pc_do":
            from . import pc_control as PC
            return await PC.do_on_screen(
                str(args.get("app") or ""), str(args.get("then") or ""),
                str(args.get("request") or ""), {"name": str(args.get("name") or "")})
        if aid == "pc_pick":
            # Several things on screen matched. Reading a list aloud is worse than
            # showing it, so this hands over to the screen rather than guessing.
            from . import pc_control as PC
            try:
                app = str(args.get("app") or "")
                got = PC.locate(await PC._raw_tree(app), str(args.get("then") or ""), app)
                hits = got.get("choices") or ([got["target"]] if got.get("target") else [])
            except Exception:
                hits = []
            names = ", ".join(f"“{h['name']}”" for h in hits[:4])
            return {"say": (f"Say the exact name and I will click it: {names}." if names
                            else "I cannot see those on screen any more. Ask again and I will look afresh.")}
        if aid == "pc_record":
            from . import machine_recorder as REC
            if not REC.available():
                return {"say": "Recording needs PC control and the learning and screen tools: Settings > Tools installs both. "
                               "Then ask me again."}
            if REC.current() and REC.current().running:
                return {"say": "A recording is already running — stop or discard it just below, "
                               "then ask me again."}
            try:
                REC.begin(str(args.get("app") or ""), str(args.get("then") or ""))
            except Exception as exc:
                return {"say": f"I could not start recording: {str(exc)[:140]}."}
            then = str(args.get("then") or "it")
            # No url: sending someone to another page to find STOP and SAVE is
            # how this failed in practice. The recording strip appears in the
            # panel they are already in.
            return {"say": "Recording. Press STOP when you're done."}
        if aid == "pc_direct":
            from . import mcp as MCP
            if str(args.get("state") or "").lower() == "on":
                MCP.set_enabled("windows", True)
            win = MCP.pc_server()
            if not win or not win["installed"]:
                return {"say": "PC control is not installed."}
            if not win["enabled"]:
                return {"say": "PC control is off. Switch on the wireframe PC button beside TALK, then ask again."}
            kind, value = str(args.get("kind") or ""), str(args.get("value") or "")
            if kind == "edge":
                _launch_edge()
                return {"say": "Opening Edge."}
            if kind == "url" and value.startswith("https://"):
                _launch_edge(value)
                then = str(args.get("then") or "").strip()
                if then:
                    # "...and play the first video": the browser's own page, worked by the PC agent like any app. A success is
                    # kept as a routine (browser + what was asked), so the next time it replays instead of thinking again.
                    from . import pc_control as PC
                    await asyncio.sleep(3.0)                         # the page has to load before its controls can be read
                    got = await PC.after(PC.canonical_app_name(browser_name()), then, str(args.get("request") or then))
                    return {**got, "say": got.get("say") or f"Opened {args.get('label') or 'the page'}."}
                return {"say": "Opening " + str(args.get("label") or "that page") + " in " + browser_name() + "."}
            return {"say": "I can directly open Edge, YouTube, Google, or a web search. For other PC work, I will use the PC agent."}
        if aid == "pc_task":
            from . import mcp as MCP
            from . import opencode as OCM
            task = str(args.get("text", "")).strip()
            if not task:
                return {"say": "Tell me what you would like the PC agent to do."}
            if str(args.get("state", "")).lower() == "on":
                MCP.set_enabled("windows", True)
                await OCM.OC.stop_project(OCM.SCRATCH_SLUG)
            win = MCP.pc_server()
            if not win or not win["installed"]:
                return {"say": "PC control is not installed."}
            if not win["enabled"]:
                return {"say": "PC control is off. Switch on the wireframe PC button, then ask again."}
            rt = await OCM.OC.open_scratch()
            status, session = await rt._api("POST", "session", json={})
            if not (status and status < 400 and isinstance(session, dict)):
                return {"say": "I could not start a Quick Chat for that PC task."}
            sid = session.get("id") or session.get("sessionID")
            prompt = {"parts": [{"type": "text", "text": "Use the PC-control MCP tools to fulfil this explicit desktop request. Do not edit project files. Briefly report what you did.\n\nREQUEST: " + task}]}
            status, _ = await rt._api("POST", f"session/{sid}/prompt_async", json=prompt, timeout=15)
            if not status or status >= 400:
                asyncio.create_task(rt._api("POST", f"session/{sid}/message", json=prompt, timeout=1800))
            ui = await rt.ui_dir()
            return {"say": "Opening a fresh Quick Chat to carry that out.", "url": rt.open_url("127.0.0.1") + f"/{ui}/session/{sid}"}
        if aid == "pc_control":
            from . import mcp as MCP
            state = str(args.get("state", "")).lower()
            if state not in ("on", "off"):
                return {"say": "Please specify whether PC control should be on or off."}
            want = state == "on"
            try:
                r = MCP.set_enabled("windows", want)
            except KeyError:
                return {"say": "PC control isn't installed, so there's nothing to switch."}
            except FileNotFoundError as exc:
                return {"say": "I can't switch it on: " + str(exc)}
            message = (f"PC control is {'on' if want else 'off'}." if r["changed"] else f"PC control was already {'on' if want else 'off'}.")
            return {"say": message + " This setting is used when an OpenCode workspace or mission is prepared. Restart existing workspaces to reload it; an already prepared mission may retain its previous setting."}
        if aid == "new_ask":
            text = str(args.get("text", "")).strip()
            if len(text) < 3:
                return {"say": "What should the new ask say?"}
            url = "/missions?ask=" + quote(text) + (("&project=" + quote(str(args["project"]))) if args.get("project") else "")
            return {"say": "Opening a new ask with that.", "url": url}
        if aid == "open_mission":
            m0 = _find(args.get("mission"))
            if not m0:
                return {"say": "I can't find that ask."}
            return {"say": "Opening it.", "url": "/missions?open=" + m0.id}
        if aid == "remember_fact":
            from . import user_facts as F
            key = str(args.get("key") or "location").lower().replace(" ", "")
            value = str(args.get("value") or "").strip()
            if key == "location":
                value = F.clean_place(value)
            if key not in F.KNOWN or not value:
                return {"say": "I didn't catch what to remember."}
            try:
                F.remember(key, value, how="told")
            except ValueError as exc:
                return {"say": str(exc)}
            return {"say": f"Noted: your {key} is {value}."}
        if aid == "start_mission":
            project = await M._resolve_ref(str(args.get("project") or ""))
            brief = str(args.get("text") or "").strip()
            if not project or not brief:
                return {"say": "I need a project and what to do in it."}
            m = await M.dispatch(project, brief, "orchestrator", "orchestrator", autonomy="auto")
            return {"say": f"Started. It will wait for your review.", "url": "/missions?open=" + m.id, "handoff": "orchestrator", "mission": m.id}
        if aid == "rename_routine":
            from . import machine_recorder as REC
            from . import pc_control as PC
            new = " ".join(str(args.get("name") or "").split())
            last = REC.LAST_SAVED
            if not new:
                return {"say": "Call it what?"}
            cur = REC.current()
            if cur and (cur.running or not last.get("id")):         # still recording, or stopped and not yet saved
                cur.title = new
                return {"say": f"Calling it {new}."}
            if not last.get("id") or not PC.rename_routine(last["id"], new):
                return {"say": "There's no recording to rename."}
            last["title"] = new
            return {"say": f"Renamed to {new}."}
        if aid == "open_address":
            from . import pc_control as PC
            name = str(args.get("name") or "").strip()
            if not name:
                return {"say": "Which app?"}
            got = await PC.open_address(name, f"open {name} by its address")
            return {"say": got["say"], **({"routine": got["routine"]} if got.get("routine") else {})}
        if aid == "ingest_installed":
            from . import converse as _C
            name = str(args.get("name") or "").strip()
            if name.casefold() in ("app", "apps", "application", "an app", "the app", "something", "it", "one", "an application"):
                name = ""
            if re.match(r"^(?:https?://|git@)|^[\w.-]+/[\w.-]+$", name):          # a git address: the other kind of ingest
                return await run_action("ingest_app", {"url": name})
            if not name:
                _C._open(kind="app")
                return {"say": "Which app?"}
            return {"say": (await _C.ingest_by_name(name))["say"]}
        if aid == "ingest_app":
            url = str(args.get("url", "")).strip()
            if re.match(r"^[\w.-]+/[\w.-]+$", url):
                url = "https://github.com/" + url                      # "owner/repo" is easy to say; a full URL is not
            if not re.match(r"^(https?://|git@)", url):
                return {"say": "I need a git address I can trust. Speech makes those unreliable, so please type it in the box, or say it as owner slash repo."}
            try:
                m = await M.dispatch_ingest(url)
            except ValueError as exc:
                return {"ok": False, "say": f"I can't ingest that: {exc}."}
            return {"say": f"Started ingesting {m.project_name}. It will wait in your inbox for review before anything is wired in.", "url": "/missions"}
        if aid == "pause" and not args.get("mission"):
            n = 0
            for m in list(M.S.m.values()):
                if m.status == "running":
                    await M.abort(m.id)
                    n += 1
            return {"say": f"Paused {n} running ask{'s' if n != 1 else ''}." if n else "Nothing was running."}
        m = _find(args.get("mission"))
        if aid in ("mission_info", "answer_defaults", "run_plan", "apply", "discard", "pause", "resume") and not m:
            return {"say": "I can't find that ask. Tell me the project name, or open Missions and pick it."}
        if aid == "mission_info":
            done = sum(1 for s in (m.plan or []) if s.get("status") == "done")
            bits = [f"{m.project_name} is {_SHORT.get(m.status, m.status)}."]
            if m.plan:
                bits.append(f"{done} of {len(m.plan)} steps done.")
            if m.status == "needs_input":
                bits.append("It asks: " + "; ".join(q.get("q", "") for q in (m.questions or [])[:3]) + ".")
            if m.verify:
                bits.append("Hub checks " + ("passed." if m.verify.get("ok") else "failed."))
            nxt = {"needs_input": "Say answer with defaults, or open it to choose.", "plan_ready": "Say run the plan, or open it to edit the steps.",
                   "awaiting_review": "Say apply it, or open it to read the result first.", "paused": "Say resume.", "failed": "Say resume, or open it to see why."}.get(m.status)
            return {"say": " ".join(bits + ([nxt] if nxt else []))}
        need_state = {"answer_defaults": ("needs_input",), "run_plan": ("plan_ready",), "apply": ("awaiting_review",), "resume": ("paused", "failed", "timed_out", "awaiting_review")}
        if aid in need_state and m.status not in need_state[aid]:
            return {"say": f"I can't do that: {m.project_name} is {_SHORT.get(m.status, m.status)}."}
        if aid == "answer_defaults":
            await M.answer(m.id, [])
            return {"say": f"Answered {m.project_name}'s questions with the defaults. It's planning now."}
        if aid == "run_plan":
            await M.run_plan(m.id)
            return {"say": f"Started the plan for {m.project_name}."}
        if aid == "apply":
            r = await M.apply(m.id)
            return {"say": f"Applied {m.project_name}." if r.get("ok") else "It was not merged: " + str(r.get("reason") or r.get("output") or "see the Missions page")[:140]}
        if aid == "discard":
            await M.discard(m.id)
            return {"say": f"Discarded the {m.project_name} ask."}
        if aid == "pause":
            await M.abort(m.id)
            return {"say": f"Paused {m.project_name}."}
        if aid == "resume":
            await M.resume(m.id)
            return {"say": f"Resuming {m.project_name}."}
    except web.HTTPException as exc:
        return {"say": "I can't do that: " + (exc.text or exc.reason or "it was refused")[:140]}
    except Exception as exc:
        logger.warning("voice action %s failed: %s", aid, exc)
        return {"say": "That didn't work: " + str(exc)[:120]}
    return {"say": "I don't know how to do that yet."}


# ── the reply ────────────────────────────────────────────────────────────────────────────────────────────────────────
def _reply(say: str, action: "tuple[str, dict] | None", backend: str, heard: str) -> dict:
    out = {"say": say, "action": None, "confirm": False, "url": None, "backend": backend, "heard": heard}
    if action:
        aid, args = action
        out["action"] = {"id": aid, "args": args, "label": _label(aid, args)}
        out["confirm"] = ACTIONS[aid]["confirm"]
        if aid == "open_page" and args.get("page") in PAGES:
            out["url"] = PAGES[args["page"]]
        elif aid == "open_mission" and args.get("mission"):
            out["url"] = "/missions?open=" + quote(str(args["mission"]))
        elif aid == "new_ask":
            out["url"] = "/missions?ask=" + quote(str(args.get("text", ""))) + (("&project=" + quote(str(args["project"]))) if args.get("project") else "")
    return out


def _schema() -> dict:
    return {"type": "object", "properties": {
        "say": {"type": "string"},
        "action": {"type": "string", "enum": ["none"] + list(ACTIONS)},
        "page": {"type": "string"}, "mission": {"type": "string"}, "text": {"type": "string"}, "project": {"type": "string"}, "url": {"type": "string"}, "state": {"type": "string", "enum": ["on", "off"]}, "key": {"type": "string"}, "value": {"type": "string"}, "name": {"type": "string"}, "app": {"type": "string"}, "goal": {"type": "string"}},
        "required": ["say", "action"]}


_SYSTEM = (
    "You are the voice of Agent Hub, a personal hub that runs AI 'asks' (missions) on the user's projects and fronts a few apps. You are talking "
    "aloud, so answer in one or two short plain sentences, British English, no lists, no markdown. Be professional, warm and respectful; "
    "avoid sarcasm, jokes about failures, curt replies like 'Yes?', and repeating your introduction. Use ONLY the facts in HUB STATE and THIS PC; never invent "
    "an ask, a project or a result. If the user wants something you can do, set action to its id and fill the fields it needs (mission = an exact "
    "ask id from HUB STATE); otherwise action is none. When the user says open it, show me or read it about an ask, use open_mission. Always put a short sentence in say. Actions that need a yes are only proposed: say what you are about to do and ask for a yes. "
    "If the user asks for something you cannot do, say so plainly and say what would be needed. When a request is about music, a video or a document and names no app, use the app the user opens most that fits, from THIS PC. If it is unclear which ask they mean, ask one short "
    "question instead of guessing. If they just chat, chat back briefly and offer what you can do.\n\n")


_LLM_WHY = ""           # "", "unavailable" (could not be reached or started), or "empty"


def _routed(res: dict, heard: str) -> dict:
    """Wrap a router answer in the same shape every other reply has."""
    out = _reply(str(res.get("say") or ""), res.get("action"), "router", heard)
    out["route"] = res.get("route")
    return out


_PROBATION_USED: "list" = []        # [(rule id, when)] for rules on probation that were in the last model prompt
_CORRECTION = re.compile(r"^\W*(no\b|nope|wrong|that'?s not|that is not|not that|i said|stop\b|cancel|never mind)", re.I)


def _memory_text(text: str) -> str:
    """What the three memory tiers hand the model: every rule that is on, plus facts and events that match the question."""
    try:
        from . import memory_tiers as MT
        rules = MT.prompt_block()
        extra = MT.recall(text, ("semantic", "episodic"))
        _PROBATION_USED[:] = [(k, time.time()) for k, v in MT.rules().items() if v.get("probation")]
        return ("\n\nRULES YOU HAVE BEEN GIVEN:\n" + rules if rules else "") + ("\n\nRELEVANT MEMORY:\n" + extra if extra else "")
    except Exception:
        return ""


def _settle_outcomes(text: str) -> None:
    """A rule on probation is judged by the next thing you say: a correction is a loss, anything else a win."""
    if not _PROBATION_USED:
        return
    try:
        from . import memory_tiers as MT
        lost = bool(_CORRECTION.search(text))
        for rid, at in list(_PROBATION_USED):
            if time.time() - at < 300:
                MT.record_outcome(rid, not lost)
    except Exception:
        pass
    _PROBATION_USED.clear()


async def _llm(text: str, history: list, mission_id: "str | None") -> "dict | None":
    global _LLM_WHY
    _LLM_WHY = "empty"
    from . import missions as _M
    from . import chat_engine as CE
    cli = await CE.action_cli()                                       # Claude Code / Codex: chosen, or the only model here
    if cli:
        msgs0 = _SYSTEM + capabilities_text() + "\n\nHUB STATE:\n" + snapshot(mission_id) + machine_text() + _memory_text(text)
        try:
            j = await CE.ask_json(cli, msgs0, history or [], text, _schema())
        except Exception as exc:  # noqa: BLE001
            logger.info("voice: %s failed: %s", cli, exc)
            _LLM_WHY = "cli:" + str(exc)[:200]
            return None
        if j and (str(j.get("say") or "").strip() or str(j.get("action") or "none") != "none"):
            return j
        return None
    chain = [x for x in agent_knowledge.model_chain(None, None) if x.startswith("ollama/")]
    extra = await CE.local_chat_model()                               # any chat model pulled here, not only the Hub's default one
    if extra and "ollama/" + extra not in chain:
        chain.append("ollama/" + extra)
    # Conversation wants an answer in seconds: a model on this PC that is small enough to load quickly goes first.
    chain.sort(key=lambda m: "32k" not in m and "e4b" not in m and "e2b" not in m)
    own = agent_knowledge.helper_model("smith")                                  # the model you chose for Smith on the Agency page goes first
    if own:
        chain = [own if own.startswith("ollama/") else "ollama/" + own] + [m for m in chain if m != own]
    if not chain:
        _LLM_WHY = "unavailable"
        return None
    msgs = [{"role": "system", "content": _SYSTEM + capabilities_text() + "\n\nHUB STATE:\n" + snapshot(mission_id) + machine_text() + _memory_text(text)}]
    for h in (history or [])[-8:]:
        role = "assistant" if h.get("role") in ("assistant", "hub") else "user"
        msgs.append({"role": role, "content": str(h.get("text", ""))[:400]})
    msgs.append({"role": "user", "content": text})
    body = {"stream": False, "format": _schema(), "options": {"temperature": 0.4, "num_predict": 220, "num_ctx": 8192}, "messages": msgs}
    try:                                                                   # the preset you chose for Smith (Agency or the Talk window)
        from ..yard import presets as _PRE
        use = _PRE.applied("smith")
        if use:
            body["options"].update({"temperature": use["temperature"], "top_p": use["top_p"], **use["options"]})
    except Exception:  # noqa: BLE001
        pass
    for mdl in chain[:2]:
        body["model"] = mdl.split("/", 1)[1]
        try:
            try:
                d = await asyncio.wait_for(DEC._ollama_raw(body), 22)
            except Exception:
                from . import missions as M
                if not await M._ensure_ollama():
                    _LLM_WHY = "unavailable"
                    raise
                d = await DEC._ollama_raw(body)
            _M.touch_ollama()
            raw = (d.get("message") or {}).get("content") or "{}"
            j = json.loads(raw)
            if isinstance(j, dict) and (str(j.get("say") or "").strip() or str(j.get("action") or "none") != "none"):
                return j                                            # an action with no spoken text is fine: the action's own result gets spoken
            logger.info("voice: %s gave nothing usable: %s", mdl, raw[:160])
        except Exception as exc:
            logger.info("voice: %s failed: %s", mdl, exc)
    return None


# ── what the hub knows about you ──────────────────────────────────────────────────────────────────────────────────────
# The pattern, in the order it has to happen: a request needs something about
# you -> the hub does not know it -> it ASKS -> it remembers the answer -> the
# next time the same request arrives it just works. Without the remembering this
# is an interrogation; without the asking it is a dead end.

_TELLING = re.compile(
    r"^(?:my |the )?(?P<key>location|timezone|time zone|name|units)\s*(?:is|=|:)\s*(?P<value>.+)$", re.I)
_CORRECT = re.compile(
    r"^(?:please\s+)?(?:(?:change|correct|update|set|fix|make|reset)\s+(?:my\s+|the\s+)?(?P<key>location|timezone|time zone|name|units)"
    r"[,;:\s]*(?:(?:to|as|is|should be)\s+)?(?P<value>.+)"
    r"|(?:i(?:'m| am)|we(?:'re| are)|i\s+(?:currently\s+|now\s+)?live)\s+(?:in|at|near|around|based in)\s+(?P<place>.+))$", re.I)
_FORGET = re.compile(r"^forget (?:my |the )?(?P<key>[a-z ]{2,30})$", re.I)
_WHAT_KNOWN = re.compile(r"^what do you know about me\b|^what have you remembered\b", re.I)


def _facts_reply(text: str) -> "dict | None":
    """Handle anything about the hub's memory of you, before anything else.

    Deterministic on purpose: remembering and forgetting must not depend on a
    model being available or on it answering in the right shape.
    """
    from . import user_facts as F
    t = (text or "").strip()

    if _WHAT_KNOWN.search(t):
        return _reply(F.describe(), None, "rules", text)

    m = _FORGET.match(t)
    if m:
        key = m.group("key").strip().lower().replace(" ", "_")
        return _reply(f"Forgotten: I no longer know your {m.group('key').strip()}."
                      if F.forget(key) else
                      f"I don't know your {m.group('key').strip()}, so there is nothing to forget.",
                      None, "rules", text)

    mc = _CORRECT.match(t)
    if mc:
        key = (mc.group("key") or "location").lower().replace(" ", "")
        value = (mc.group("value") or mc.group("place") or "").strip(" .")
        if key == "location":
            value = F.clean_place(value)
        try:
            F.remember(key, value, how="told")
        except ValueError as exc:
            return _reply(str(exc), None, "rules", text)
        return _reply(f"Noted: your {key} is {value}.", None, "rules", text)

    m = _TELLING.match(t)
    if m:
        key = m.group("key").lower().replace(" ", "")
        key = {"timezone": "timezone"}.get(key, key)
        value = m.group("value").strip(" .")
        if key == "location":
            value = F.clean_place(value)
        try:
            F.remember(key, value, how="told")
        except ValueError as exc:
            return _reply(str(exc), None, "rules", text)
        return _reply(f"Noted — your {key} is {value}. I'll use it from now on, and you can "
                      f"say forget my {key} whenever you like.", None, "rules", text)

    return None


async def _settle_with_decision_model(text: str, heard: str) -> "dict | None":
    from . import binning as BIN
    from . import converse as CONV
    try:
        first = BIN.decide(text)
        got = await BIN.refine(first, text)
    except Exception:
        return None
    if got.get("by") in (None, "rules") or got["bin"] == first["bin"]:
        return None
    b = got["bin"]
    if b == "mission_ask":
        return _reply("That sounds like work on a project. Opening a new ask with it.",
                      ("new_ask", {"text": text}), got["by"], heard)
    if b == "automation_ask":
        out = _reply("That sounds like something for an automation. Opening the automations page.", None, got["by"], heard)
        out["url"] = "/automations"
        return out
    if b == "lookup_agent":
        return _routed(await CONV._answer_with_agent(text), heard)
    return None


TURN_DEADLINE_S = 40          # one request, start to finish; the page's own ceiling is a little longer


@routes.post("/api/voice/cancel")
async def api_cancel(request: web.Request) -> web.Response:
    """STOP: end any research the hub started for a question that has not been answered, and any task running on this PC."""
    from . import converse as CONV
    from . import pc_control as PCC
    PCC.stop_all()
    n = 0
    for j in list(CONV._JOBS.values()):
        t = j.get("task")
        if t is not None and not t.done():
            t.cancel()
            n += 1
    return web.json_response({"stopped": n})


_LAST_U: dict = {}          # what the decision model understood this turn, for the log


async def _by_understanding(text: str, heard: str) -> "dict | None":
    """Ask the local decision model what was meant, and act on it if it is sure. None = carry on with the rules."""
    from . import converse as CONV
    from . import pc_control as PC
    from . import understand as UND
    _LAST_U.clear()
    u = await UND.understand(text, want_project=True)
    if not u:
        return None
    _LAST_U.update(u)
    it, app = u["intent"], u["app"]
    if u["p_intent"] < UND.MIN_INTENT:
        return None
    if it in ("open_app", "open_by_address", "ingest_app"):
        if not app:
            CONV._open(kind="app", then={"open_app": "open", "open_by_address": "address", "ingest_app": "ingest"}[it])
            return _reply("Which app?", None, "model", heard)
        if it == "ingest_app":
            return _reply(f"Reading {app}.", ("ingest_installed", {"name": app}), "model", heard)
        if it == "open_by_address":
            return _reply(f"Opening {app}.", ("open_address", {"name": app}), "model", heard)
        task = PC.classify_request(text) or {}
        return _reply(f"Opening {PC.display_app_name(app)}.",
                      ("pc_app", {"app": app, "request": text, "then": (task.get("then") or "").strip()}), "model", heard)
    if it == "ask_result":
        got = CONV._follow_up()
        return _routed(got, heard) if got else _reply("Nothing is running.", None, "model", heard)
    if it == "tell_location":
        place = await CONV.find_place_in(text)
        if place:
            return _reply(f"Save {place} as your location?", ("remember_fact", {"key": "location", "value": place}), "model", heard)
        CONV._open(kind="fact")
        return _reply("Which town?", None, "model", heard)
    if it in ("weather", "time"):
        got = await CONV.handle(text, allow_agent=False)
        return _routed(got, heard) if got else None
    if it == "start_project_work" and u.get("project"):
        return _reply(f"Start a mission on {u['project']}?", ("start_mission", {"project": u["project"], "text": text}), "model", heard)
    if it == "schedule_work":
        out = _reply("I can't create automations by voice yet. I've opened the Automations page.", None, "model", heard)
        out["url"] = "/automations"
        return out
    if it == "research":
        return _routed(await CONV._answer_with_agent(text), heard)
    if it == "name_recording":
        m = re.search(r"(?:called|call it|name it)\s+(.+)$", text, re.I)
        if m:
            return _reply(f"Renaming it to {m.group(1).strip(' .!?')}.", ("rename_routine", {"name": m.group(1).strip(" .!?")}), "model", heard)
    return None


async def chat(text: str, history: "list | None" = None, mission_id: "str | None" = None, use_model: bool = True) -> dict:
    """One request in, one reply out - and a record of which bin it was put in and what ran."""
    from . import binning as BIN
    _settle_outcomes(text)
    BIN.verdict_on_last(text)                  # what you say next labels the last decision (a correction is a loss, thanks a win)
    _LAST_U.clear()
    try:
        decision = BIN.decide(text)
    except Exception:
        decision = {"bin": "conversation", "confidence": 0.0, "by": "rules", "why": "could not decide"}
    t0 = time.time()
    timed_out = False
    try:
        out = await asyncio.wait_for(_chat(text, history, mission_id, use_model), timeout=TURN_DEADLINE_S)
    except asyncio.TimeoutError:
        timed_out = True
        out = _reply("That's taking too long, so I stopped. Try again, or say it another way.", None, "rules", text)
    try:
        asked = ([{"backend": "tev", "answer": _LAST_U.get("intent"), "p": round(_LAST_U.get("p_intent", 0), 2),
                   "ms": _LAST_U.get("ms", 0), "note": f"app={_LAST_U.get('app')}"}] if _LAST_U else [])
        BIN.record(text, {**decision, "asked": asked}, {"action": (out.get("action") or {}).get("id"),
                                                         "backend": out.get("backend"), "said": str(out.get("say") or "")[:120],
                                                         "ms": int((time.time() - t0) * 1000),
                                                         "timed_out": timed_out or "took too long" in str(out.get("say") or "")})
    except Exception:
        pass
    return out


async def _location_statement(text: str, heard: str) -> "dict | None":
    """"I live in X" is a statement: confirm it. "Change my location to X" is an instruction: do it.

    Either way the town is checked against a geocoder first, so a mis-heard "MadeStone" is kept
    as Maidstone, and the person is told what was kept.
    """
    from . import converse as CONV
    from . import user_facts as F
    t = (text or "").strip()
    mc = _CORRECT.match(t)
    mt = _TELLING.match(t)
    if mt and mt.group("key").lower().replace(" ", "") == "location":
        raw, explicit = mt.group("value"), True
    elif mc and ((mc.group("key") or "location").lower().replace(" ", "") == "location"):
        raw, explicit = (mc.group("value") or mc.group("place") or ""), bool(mc.group("key"))
    else:
        return None
    raw = F.clean_place(raw)
    if not raw:
        return None
    place = await CONV.find_place_in(raw) or raw
    heard_as = f" (you said {raw})" if place.lower() != raw.lower() else ""
    if explicit:
        try:
            F.remember("location", place, how="told")
        except ValueError as exc:
            return _reply(str(exc), None, "rules", heard)
        return _reply(f"Noted: your location is {place}{heard_as}.", None, "rules", heard)
    return _reply(f"Save {place} as your location?{heard_as}", ("remember_fact", {"key": "location", "value": place}), "rules", heard)


# "Pause", "skip this song", "resume the music": the media session answers these; nothing needs clicking.
_NOW_RX = re.compile(r"^(?:(?:can you |could you )?(?:tell me |say )?)?(?:what(?:'s| is)(?: the)?(?: song| track| music| tune)?(?: that(?:'s| is))? (?:playing|on)(?: right now| now)?|what am i listening to|what song is (?:this|playing)|what(?:'s| is) this (?:song|track)|who(?:'s| is) (?:singing|playing) this)[?.!]*$")
_VOLUME_RX = re.compile(r"^(?:please |can you |could you )*(?:turn (?:the )?volume (up|down)|volume (up|down)|turn it (up|down)|(louder|quieter|softer)|(mute|unmute)(?: it| the sound| the music)?)(?: please)?[.!?]*$")
_MEDIA_RX = re.compile(r"^(?:please |can you |could you |hey smith )*(pause|stop|resume|continue|unpause|play|next|skip|previous|back)"
                       r"(?: the| this| that| my)?(?: (?:music|song|track|playback|songs|tune|playing))?(?: please)?[.!?]*$")


async def _chat(text: str, history: "list | None" = None, mission_id: "str | None" = None, use_model: bool = True) -> dict:
    heard = text
    located = await _location_statement(text, heard)
    if located:
        return located
    known = _facts_reply(text)
    if known:
        return known
    hit = match_rules(text)
    if hit:
        c, arg, _p = hit
        aid, args = c["action"]
        args = {"text": arg} if aid == "new_ask" else ({"name": (re.search(r"https?://\S+|git@\S+|\b[\w.-]+/[\w.-]+\b", text) or [arg])[0] if aid == "ingest_installed" and arg else arg}
                if aid in ("ingest_installed", "open_address", "rename_routine") else dict(args or {}))
        say = {"status": status_line(), "pause": "Pause every running ask? Say yes to confirm.",
               "ingest_installed": (f"Reading {args.get('name')}." if str(args.get("name") or "").casefold() not in _NOT_AN_APP_NAME else "Which app should I read?"),
               "open_address": f"Opening {args.get('name')} through its address.",
               "rename_routine": f"Renaming it to {args.get('name')}.",
               "start_mission": f"Start a mission on {args.get('project')}?",
               "remember_fact": f"Save {args.get('value')} as your {args.get('key') or 'location'}?"}.get(aid) or (f"Opening {args.get('page')}." if aid == "open_page" else f"Starting a new ask: {args.get('text')}.")
        return _reply(say, (aid, args), "rules", heard)
    # The hub asked a question last turn ("where are you?"); a short reply is its
    # answer, not a new request. Rules above still win, so "cancel" and "open X"
    # keep their meaning.
    from . import converse as CONV
    pend = await CONV.answer_pending(text)
    if pend:
        return _routed(pend, heard)
    t = _clean(text)
    pc = re.fullmatch(r"(?:please )?(?:(enable|start|activate|disable) (?:pc control|mcp)|(?:switch|turn) (?:pc control|mcp) (on|off))(?: please)?", t)
    if pc:
        state = "on" if (pc.group(1) in ("enable", "start", "activate") or pc.group(2) == "on") else "off"
        return _reply(f"Turning PC control {state}.", ("pc_control", {"state": state}), "rules", heard)
    if re.fullmatch(r"(?:what (?:mcp tools|pc control tools)(?: are available)?|mcp status|pc control status)", t):
        return _reply("", ("mcp_status", {}), "rules", heard)
    # "steps: go to ...; click ...; type ..." - discrete instructions: show the whole path, ask once.
    if _NOW_RX.match(t):
        from . import desktop_agent as DA
        now = await DA.media_sessions()
        top = next((m for m in now if m.get("status") == "Playing"), None) or (now[0] if now else None)
        if not top or not top.get("title"):
            return _reply("Nothing is playing that Windows can see.", None, "rules", heard)
        state = "is playing" if top.get("status") == "Playing" else "is paused on"
        by = f" by {top.get('artist')}" if top.get("artist") else ""
        from . import pc_control as PC
        who = next((n for n in await PC.start_app_names() if PC._squash(n) and PC._squash(n) in PC._squash(top.get("app"))), "") or "Your player"
        return _reply(f"{who} {state} “{top.get('title')}”{by}.", None, "rules", heard)
    vol = _VOLUME_RX.match(t)
    if vol:
        word = next(g for g in vol.groups() if g)
        command = {"up": "volume_up", "louder": "volume_up", "down": "volume_down", "quieter": "volume_down", "softer": "volume_down", "mute": "mute", "unmute": "mute"}[word]
        return _reply({"volume_up": "Turning it up.", "volume_down": "Turning it down.", "mute": "Toggling mute."}[command], ("media", {"command": command}), "rules", heard)
    heard_media = _MEDIA_RX.match(t)
    if heard_media:
        word = heard_media.group(1)
        command = {"pause": "pause", "stop": "pause", "resume": "play", "continue": "play", "play": "play", "unpause": "play",
                   "next": "next", "skip": "next", "previous": "previous", "back": "previous"}.get(word, "")
        if command:
            return _reply({"pause": "Pausing.", "play": "Resuming.", "next": "Skipping.", "previous": "Going back."}[command],
                          ("media", {"command": command}), "rules", heard)
    from . import pc_steps as PS
    planned = PS.plan_reply(text)
    if planned:
        return _reply(planned["say"], planned["action"], "rules", heard)
    # A video ask ("open their latest video", "download it") is answered with the Hub's own tools, not clicks.
    try:
        from . import media_asks as MA
        asked = await MA.handle(text)
    except Exception as exc:
        logger.info("voice: media ask failed: %s", exc)
        asked = None
    if asked:
        act = asked.get("action")
        if act and act[0] == "pc_direct":
            from . import mcp as MCP
            win = MCP.pc_server()
            if not (win and win["enabled"]):
                return _reply(asked["say"].split(":")[0] + ". PC control is off, so I did not open it. "
                              "Switch on the wireframe PC button beside TALK and ask again.", None, "rules", heard)
        return _reply(asked["say"], act, "rules", heard)
    from . import pc_control as PC
    taught = PC.untaught(text)
    if taught != text:                                  # "record a routine for playing X": doing it once, checked, is how it is learned
        text = taught
        t = _clean(text)
    mention = None
    if use_model and not PC.classify_request(text):
        try:
            from . import desktop_agent as DA
            mention = await PC.mention_task(text, await DA.media_sessions() if re.match(r"^(?:(?:can|could|would) you |please )*(?:play|put on|shuffle|queue)\b", t) else None)
        except Exception as exc:
            logger.info("voice: could not tell which app that was about: %s", exc)
    direct = None if mention else _direct_pc_request(text)
    if direct:
        from . import mcp as MCP
        win = MCP.pc_server()
        wants_on = bool(re.search(r"\b(?:enable|start|activate|turn on|switch on)\s+(?:pc control|mcp)\b", t))
        if win and (win["enabled"] or wants_on):
            if wants_on:
                direct["state"] = "on"
                return _reply("Turning PC control on and carrying that out directly.", ("pc_direct", direct), "rules", heard)
            rest = direct.get("then") or ""
            direct["request"] = text
            if rest:                            # the second half goes to the PC agent, which works the page and keeps what worked as a routine
                return _reply(f"Opening it, then: {rest}.", ("pc_direct", direct), "rules", heard)
            return _reply("Carrying that out directly.", ("pc_direct", direct), "rules", heard)
        return _reply("PC control is off. Switch on the wireframe PC button beside TALK, then I can directly open Edge, YouTube, Google, or a web search.", None, "rules", heard)
    task = PC.classify_request(text) or mention
    # The launcher is sure of an app it can place. When it is not - a name it cannot find, or no command
    # at all - the decision model is asked what was meant, before anything is guessed at.
    sure = False
    if task and task["kind"] == "launch_app":
        try:
            found = PC.resolve_app(task["app"], await PC.start_app_names())
            sure = found["status"] in ("exact", "likely")
            if found["status"] == "unknown" and task.get("explicit") and await PC.start_app_names():
                # "play something on Spotify" with no Spotify installed: say so, instead of asking "which app?" about an app that was named
                near = ", ".join(found["options"][:3])
                return _reply(f"I can't find an app called {task['app'].title()} on this PC." + (f" The closest are {near}." if near else ""), None, "rules", heard)
        except Exception:
            sure = True
    if use_model and not sure and not CONV.match(text) and not smalltalk(text, history or []):
        understood = await _by_understanding(text, heard)
        if understood:
            return understood
    if task and task["kind"] == "launch_app":
        from . import mcp as MCP
        win = MCP.pc_server()
        if win and win["enabled"]:
            # The sentence often carries a second request - "open Apple Music AND
            # PLAY the ADHD playlist". Opening is a call and happens now; the
            # rest is inside the app's own window, which is a routine, and
            # pretending otherwise is how a hub silently does half a job.
            # This reply is never spoken: pc_app carries its own result, so the
            # UI says that instead (see voice.js `serverResult`). The second
            # request therefore has to travel WITH the action, not in this
            # sentence, or it is dropped between the two calls.
            name = PC.display_app_name(task["app"])
            extra = (task.get("then") or "").strip()
            return _reply(f"Opening {name} through PC control.",
                          ("pc_app", {"app": task["app"], "request": text, "then": extra}),
                          "rules", heard)
        return _reply("PC control is off. Switch on the wireframe PC button beside TALK, then ask me to open the application.", None, "rules", heard)
    if re.search(r"\b(open|launch|start)\b.*\b(chrome|firefox|notepad)\b", t):
        from . import mcp as MCP
        win = MCP.pc_server()
        wants_on = bool(re.search(r"\b(?:enable|turn on|switch on)\s+(?:pc control|mcp)\b", t))
        if (win and win["enabled"]) or wants_on:
            say = "I will switch PC control on and hand that to a fresh Quick Chat." if wants_on else "I will hand that to a fresh Quick Chat with PC control."
            return _reply(say, ("pc_task", {"text": text, "state": "on" if wants_on else ""}), "rules", heard)
        return _reply("PC control is off. Switch on the wireframe PC button beside TALK, then I can hand that to the PC agent.", None, "rules", heard)
    chit = smalltalk(text, history or [])
    if chit:
        return _reply(chit, None, "rules", heard)
    if re.search(r"^(help|what can you do|what do you do|what are your limits)\b", t):
        return _reply(help_text(), None, "rules", heard)
    # Rungs 2 and 3: a routine that can do it, else an agent that can look it up.
    # Only then an open model call. `use_model=False` means no agent either.
    routed = await CONV.handle(text, allow_agent=use_model)
    if routed:
        return _routed(routed, heard)
    # Work on a named project is a mission. The decision is made from the words, not by a model.
    try:
        from . import binning as _B
        first = _B.decide(text)
        if first["bin"] == "mission_ask" and first.get("project") and not first.get("scheduled"):
            return _reply(f"Start a mission on {first['project']}?",
                          ("start_mission", {"project": first["project"], "text": text}), "rules", heard)
    except Exception:
        pass
    # The rules had nothing. Before an open model call, a decision model may say what kind of
    # request this is - only if it is switched on for that kind (see /decisions).
    if use_model:
        settled = await _settle_with_decision_model(text, heard)
        if settled:
            return settled
    if use_model:
        try:
            got = await asyncio.wait_for(_llm(text, history or [], mission_id), timeout=35)
        except asyncio.TimeoutError:
            return _reply("That response took too long. Please try again, or use a simple command such as open missions.", None, "rules", heard)
        if got:
            j, aid = got, str(got.get("action") or "none")
            args = {k: j[k] for k in ("page", "mission", "text", "project", "url", "state", "key", "value", "name", "app", "goal") if j.get(k)}
            if aid == "pc_control" and args.get("state") not in ("on", "off"):
                return _reply("Would you like PC control switched on or off?", None, "model", heard)
            if aid in ("open_mission", "mission_info") and not args.get("mission") and mission_id:
                args["mission"] = mission_id                      # "open it" while an ask is open means that ask
            action = (aid, args) if aid in ACTIONS else None
            if action and action[0] in ("open_mission", "mission_info", "answer_defaults", "run_plan", "apply", "discard", "resume") and not _find(args.get("mission")):
                return _reply("Which ask do you mean? Tell me the project name.", None, "model", heard)
            say = str(j.get("say") or "").strip()[:400]
            if action and action[0] == "open_mission":
                info = (await run_action("mission_info", args))["say"]
                return _reply("Opening it. " + info, action, "model", heard)
            return _reply(say, action, "model", heard)
        if _LLM_WHY.startswith("cli:"):
            return _reply(_LLM_WHY[4:], None, "rules", heard)
        if _LLM_WHY == "unavailable" or not await _any_model_here():
            # Say which thing is missing. "Gave nothing usable" read as the model
            # being bad at the question, when the model was simply not running.
            from . import chat_engine as _CE
            return _reply("I can't hold an open conversation yet: no model is set up to answer. Opening pages, the weather and the time "
                          "still work. " + _CE.nothing_message(), None, "rules", heard)
        return _reply("My language model didn't give me anything I could use for that. I can still open pages, say what's waiting, or start an ask. Try asking again, or say what you'd like to do.", None, "rules", heard)
    return _reply("I did not catch a command. Try 'open missions', 'status' or 'new ask to write a post'.", None, "rules", heard)


async def _body(request: web.Request) -> dict:
    try:
        d = await request.json()
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


async def _loop(path: str) -> dict:
    import aiohttp
    origin = f"http://127.0.0.1:{config.PORT}"
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60)) as s:
        async with s.post(origin + path, json={}, headers={"Origin": origin}) as r:
            return {"ok": r.status == 200, "status": r.status}


async def _screen_command(text: str, ui: dict) -> "dict | None":
    """Commands about the screen itself (clear it, open Home, sleep, the doctor) are answered here and never reach the router:
    the router would hear "clear the dashboard" as a request to open a page."""
    from . import support as SUP
    say = None
    if ui.get("sleep"):
        say = "Okay."
    elif ui.get("clear"):
        say = "Cleared."
    elif ui.get("open"):
        say = "Opening Home."
    elif ui.get("board"):
        say = {"tidy": "Tidied.", "fit": "Everything is in view.", "zoom-in": "Zoomed in.", "zoom-out": "Zoomed out."}.get(ui["board"], "Switched the view.")
    elif ui.get("focus"):
        say = "Here."
    elif ui.get("help"):
        say = ("You can say: show the dashboard, what is running, how is the PC, how much have I used, maximise the usage chart, "
               "clear the dashboard, open Home, something is wrong with the Hub, or go to sleep.")
    elif ui.get("restart"):
        return {"say": "Restart Agent Hub now? Say yes.", "action": None, "confirm": False, "backend": "rules", "heard": text, "ask": "restart"}
    elif ui.get("doctor"):
        try:
            m = await SUP.start(text if len(text) > 25 else "")
            ui["doctor_id"] = m["id"]
            say = "The doctor is looking at the Hub. I will show you what it finds."
        except Exception as exc:  # noqa: BLE001
            say = f"I could not start the doctor: {str(exc)[:120]}"
    elif ui.get("apply") or ui.get("discard"):
        row = SUP.latest()
        if row:
            got = await _loop(f"/api/missions/{row['id']}/{'apply' if ui.get('apply') else 'discard'}")
            say = ("Applied. Say restart the Hub to use it." if ui.get("apply") else "Discarded.") if got["ok"] else ("That did not work: " + str(got.get("reason") or "the Support page has the details")[:220])
    if say is None:
        return None
    return {"say": say, "action": None, "confirm": False, "backend": "rules", "heard": text}


async def _window_command(query: str) -> dict:
    """Open a window of this PC (or a Claude Code session) as a panel on the dashboard. The answer carries `ui.window`: {title, url}; the board opens it."""
    from . import agent_sessions as AS, pc_control as PC, window_mirror as WM
    words = [w for w in re.findall(r"[a-z0-9]+", query.casefold()) if w not in ("the", "a", "an", "my", "session", "chat", "window", "app", "status", "update")]
    wants_session = bool(re.search(r"\b(session|chat|status|claude code|codex)\b", query, re.I))
    def session_for() -> "dict | None":
        for r in AS.scan(time.time(), 30):
            hay = f"{r['title']} {r['project']} {r['agent']}".casefold()
            if words and all(w in hay for w in words):
                return r
        return None
    if wants_session:
        r = session_for()
        if r:
            return {"say": f"Here is the session {r['title'][:60]}.", "window": {"title": r["title"][:40], "url": f"/session?id={r['id']}"}}
    w = await asyncio.to_thread(WM.find_window, query)
    if w:
        return {"say": f"Here is {w['title'][:50]}.", "window": {"title": w["title"][:40], "url": f"/mirror?id={w['id']}"}}
    r = session_for()
    if r:
        return {"say": f"Here is the session {r['title'][:60]}.", "window": {"title": r["title"][:40], "url": f"/session?id={r['id']}"}}
    try:                                                              # not open yet: open it the usual way, then wait for its window
        await PC.launch_app(query, f"open {query}")
    except Exception:  # noqa: BLE001
        pass
    for _ in range(14):
        w = await asyncio.to_thread(WM.find_window, query)
        if w:
            return {"say": f"Opened {query} and here it is.", "window": {"title": w["title"][:40], "url": f"/mirror?id={w['id']}"}}
        await asyncio.sleep(1.0)
    return {"say": f"I could not find a window called {query}, and opening it did not show one."}


@routes.post("/api/voice/chat")
async def api_chat(request: web.Request) -> web.Response:
    b = await _body(request)
    text = str(b.get("text") or "").strip()[:500]
    if not text:
        raise web.HTTPBadRequest(text="no text")
    from . import talk_agents as TA
    history = b.get("history") if isinstance(b.get("history"), list) else []
    speaker = str(b.get("speaker") or "smith").lower()
    sm = TA.summon(text, speaker if speaker in TA.SPEAKERS else "smith")      # "Smith, pull up Viktor": the conversation moves, and the one leaving says so
    if sm:
        to, frm = sm["to"], sm["from"]
        move = {"from": frm, "to": to, "from_name": TA.NAME[frm], "to_name": TA.NAME[to], "designation": TA.DESIGNATION[to]}
        if sm["same"] and not sm["rest"]:
            return web.json_response({"say": f"{TA.NAME[to]} is already here.", "action": None, "confirm": False, "backend": to, "speaker": to, "ui": {}})
        got = await TA.speak_as(to, sm["rest"], history, b.get("mission") or None, chat)
        if not sm["same"]:
            move["line"] = TA.handoff_line(frm, to)
            got["transition"] = move
        return web.json_response({**got, "ui": got.get("ui") or {}})
    from . import home_state as HS
    scene = b.get("scene") if isinstance(b.get("scene"), list) else None
    try:
        ui = HS.ui_for(text, "", scene)
    except Exception:
        ui = {}
    if ui.get("window_query"):
        got = await _window_command(ui["window_query"])
        if got.get("window"):
            ui["window"] = got["window"]
            try:
                from . import window_mirror as _WM
                _WM.add_panel(got["window"]["title"], got["window"]["url"])      # every device that has the dashboard open shows it
            except Exception:  # noqa: BLE001
                pass
        return web.json_response({"say": got["say"], "action": None, "confirm": False, "backend": "rules", "heard": text, "ui": ui})
    quick = await _screen_command(text, ui) if ui else None
    if quick:
        return web.json_response({**quick, "ui": ui})
    if ui.get("topic") and ui.get("blocks"):
        # a question the screen can answer with its own data is answered from that data: no router, no model, no wait
        say = HS.summary(ui["topic"], ui["blocks"]) or "Here you go."
        try:
            BIN = __import__("hub.features.binning", fromlist=["x"])
            BIN.record(text, {"bin": "hub_command", "confidence": 1.0, "by": "rules", "why": f"answered from the screen's own data ({ui['topic']})", "asked": []},
                       {"action": None, "backend": "screen", "said": say[:120], "ms": 0, "timed_out": False})
        except Exception:
            pass
        return web.json_response({"say": say, "action": None, "confirm": False, "backend": "screen", "heard": text, "ui": ui})
    named, rest = TA.address(text)                                            # "Neo, draft an agent ...": a leading name picks who answers this sentence
    if named:
        speaker, text = named, rest
    speaker = speaker if speaker in TA.SPEAKERS else "smith"
    if speaker != "smith" or (named and not text):
        got = await TA.speak_as(speaker, text, history, b.get("mission") or None, chat)
        return web.json_response({**got, "ui": {**ui, **(got.get("ui") or {})}})
    res = await chat(text, history, b.get("mission") or None)
    return web.json_response({**res, "speaker": "smith", "ui": ui})


_DOES_SOMETHING = re.compile(r"^\W*(?:(?:hey|ok|okay|hi)\W+)?(?:smith\W+)?(?:(?:can|could|would|will) you |please |i want you to |i'd like you to |i would like you to |go ahead and |just )*"
                             r"(open|launch|start|play|pause|resume|stop|show|bring|get|put|call|run|set|turn|switch|go|close|search|find|send|email|remind|write|create|make|draft|fix|restart|apply|discard|record|learn|teach|"
                             r"mute|unmute|type|click|press|download|install|delete|remove|add|save|list|read|check|look|summari[sz]e|tell me what|what'?s running|how much|how many|schedule|cancel|undo|redo)\b", re.I)


class _AsBody:
    """Hands a dict to the code that reads a request body."""
    def __init__(self, b: dict):
        self.b = b

    async def json(self):
        return self.b


async def _any_model_here() -> bool:
    """Is there anything at all that could answer: a local chat model, Claude Code or Codex?"""
    from . import chat_engine as CE
    try:
        return bool(await CE.local_chat_model() or CE.available_cli())
    except Exception:  # noqa: BLE001
        return True


async def _is_plain_conversation(b: dict, text: str, speaker: str) -> bool:
    """True only for talk the quick lane can answer well: Smith, no pending question, no dashboard command, no app or PC task, no routine, nothing the router would act on."""
    if speaker != "smith" or b.get("pending") or len(text.split()) < 3:
        return False
    if _DOES_SOMETHING.search(text):                                # a request to do something goes the long way, which knows how
        return False
    try:
        from . import talk_agents as _TA
        if _TA.summon(text, speaker) or _TA.address(text)[0]:        # a request for an agent, or one addressed to an agent by name
            return False
    except Exception:  # noqa: BLE001
        return False
    try:
        from . import binning as BIN, converse as CONV, home_state as HS, pc_control as PC
        if BIN.decide(text).get("bin") != "conversation":
            return False
        if CONV.match(text) or PC.classify_request(text) or smalltalk(text, b.get("history") if isinstance(b.get("history"), list) else []):
            return False
        ui = HS.ui_for(text, "", None) or {}
        return not any(ui.get(k) for k in ("topic", "blocks", "window_query", "open", "clear", "focus", "sleep", "help", "doctor_id", "apply", "discard", "window"))
    except Exception:  # noqa: BLE001 - when in doubt, the long route
        return False


@routes.post("/api/voice/stream")
async def api_stream(request: web.Request) -> web.StreamResponse:
    """The answer as it is written, one line of JSON per event: {"t":"say","text":"one sentence"} as each sentence is ready, then {"t":"result","data":{...}} (the same shape /api/voice/chat returns).
    Plain conversation is answered by the small local model with a short prompt (sentences within about half a second); everything else is the long route, whole, as one result."""
    b = await _body(request)
    text = str(b.get("text") or "").strip()[:500]
    if not text:
        raise web.HTTPBadRequest(text="no text")
    speaker = str(b.get("speaker") or "smith").lower()
    resp = web.StreamResponse(headers={"Content-Type": "application/x-ndjson", "Cache-Control": "no-store"})
    await resp.prepare(request)

    async def send(d: dict) -> None:
        await resp.write((json.dumps(d) + "\n").encode("utf-8"))
    try:
        from . import chat_engine as CE, fast_chat as FC
        eng = CE.engine()                                           # the person's choice under Agency > Chat answers by
        plain = await _is_plain_conversation(b, text, speaker)
        if plain and eng in CE.CLI:
            model = eng                                             # their signed-in Claude Code or Codex answers
        else:
            model = await CE.local_chat_model() if plain and CE.local_lane_allowed() else None
            if plain and not model and eng == "follow":
                model = next(iter(CE.available_cli()), None)        # no local model here: Claude Code or Codex, if one is installed
        if not model:
            full = await api_chat(_AsBody(b))                       # the long route, exactly as before
            await send({"t": "result", "data": json.loads(full.text)})
            await resp.write_eof()
            return resp
        from . import binning as BIN, talk_agents as TA
        _settle_outcomes(text)
        BIN.verdict_on_last(text)
        t0, said = time.time(), []
        try:
            hist = b.get("history") if isinstance(b.get("history"), list) else []
            lane = CE.stream(model, text, hist, TA.NAME["smith"], TA.DESIGNATION["smith"]) if model in CE.CLI \
                else FC.stream(text, hist, TA.NAME["smith"], TA.DESIGNATION["smith"], model)
            async for sentence in lane:
                said.append(sentence)
                await send({"t": "say", "text": sentence})
        except Exception as exc:  # noqa: BLE001 - the model did not answer: nothing was said yet, so the long route takes it
            logger.info("voice: quick lane failed (%s)", exc)
            if not said:
                full = await api_chat(_AsBody(b))
                await send({"t": "result", "data": json.loads(full.text)})
                await resp.write_eof()
                return resp
        answer = " ".join(said)
        try:
            BIN.record(text, {"bin": "conversation", "confidence": 1.0, "by": "rules", "why": "plain conversation: the quick lane", "asked": []},
                       {"action": None, "backend": f"fast:{model}", "said": answer[:120], "ms": int((time.time() - t0) * 1000), "timed_out": False})
        except Exception:  # noqa: BLE001
            pass
        await send({"t": "result", "data": {"say": answer, "action": None, "confirm": False, "backend": f"fast:{model}", "speaker": "smith", "heard": text, "ui": {}}})
    except (ConnectionResetError, asyncio.CancelledError):           # STOP: the page closed the request; nothing more to send
        return resp
    except Exception as exc:  # noqa: BLE001
        try:
            await send({"t": "error", "text": str(exc)[:160]})
        except Exception:  # noqa: BLE001
            pass
    try:
        await resp.write_eof()
    except Exception:  # noqa: BLE001
        pass
    return resp


@routes.post("/api/voice/act")
async def api_act(request: web.Request) -> web.Response:
    b = await _body(request)
    aid = str(b.get("id", ""))
    got = await run_action(aid, b.get("args") or {})
    try:                                     # what the router's choice actually led to, after any yes
        from . import binning as BIN
        BIN.record_outcome(aid, got.get("ok") if isinstance(got, dict) else None, str((got or {}).get("say") or ""))
    except Exception:
        pass
    return web.json_response(got)


# ── local speech-to-text ─────────────────────────────────────────────────────────────────────────────────────────────
_MODEL: dict = {}
_LOCK = asyncio.Lock()
_HALLUCINATIONS = {"you", "thank you for watching", "thanks for watching", "bye", "bye bye", "so", "uh", "um", "hmm", "mm", "mhm", "oh", "ah", "the", "i", "okay", "ok",
                   "music", "applause", "laughter", "silence", "noise", "static", "subtitles by the amara org community", "subtitles by amara org",
                   "please subscribe", "see you next time", "see you in the next video"}
# Speech-to-text invents words from hiss and hum. A segment the model itself doubts (it thinks there was no speech and is unsure of the words) is dropped,
# and so is a bracketed sound description such as "[music]" or "(static)". A bare "thank you" is kept only when the model was sure of it.
_SOUND_NOTE = re.compile(r"^\s*[\[(*♪].*[\])*♪]\s*$")


def _keep_segment(text: str, no_speech_prob: float = 0.0, avg_logprob: float = 0.0, compression_ratio: float = 1.0) -> bool:
    t = (text or "").strip()
    if not t or _SOUND_NOTE.match(t):
        return False
    if no_speech_prob > 0.6 and avg_logprob < -0.8:
        return False
    if compression_ratio > 2.6:                      # the same few words repeated: a loop on noise
        return False
    if _clean(t) in ("thank you", "thanks") and (no_speech_prob > 0.3 or avg_logprob < -0.6):
        return False
    return True


def _whisper_roots() -> "list[Path]":
    """Where a Whisper model may be: the Hub's own models folder first (Settings > Everything optional downloads there), then the shared cache."""
    return [RT.STATE / "models", Path(os.environ.get("HF_HOME") or (Path(os.environ.get("USERPROFILE") or Path.home()) / ".cache" / "huggingface")) / "hub"]


def _cached_model_name() -> "str | None":
    for root in _whisper_roots():
        for name in ("base", "tiny", "small"):
            snaps = root / f"models--Systran--faster-whisper-{name}" / "snapshots"
            if snaps.is_dir() and any(snaps.iterdir()):
                return name
    return None


def whisper_status() -> dict:
    if RT.PACKAGED:
        from .onboarding import state
        name = state().get("speech_model")
        ready = (name in ("tiny", "base", "small") and RT.python_for("speech").is_file()
                 and (RT.STATE / "models" / (name + ".ready")).is_file())
        return {"whisper": bool(ready), "model": name if ready else None,
                "note": "" if ready else "Open Setup tools → TALK speech to install speech and choose a model.",
                "setup_url": "/onboarding#speech"}
    try:
        import faster_whisper  # noqa: F401
    except Exception:
        return {"whisper": False, "model": None, "note": "Speech recognition is not installed: Settings > Everything optional > Hearing you > INSTALL.", "setup_url": "/setup#parts"}
    name = _cached_model_name()
    return {"whisper": bool(name), "model": name, "note": "" if name else "No speech model yet: Settings > Everything optional > Hearing you > DOWNLOAD a model.", "setup_url": "/setup#parts"}


def _load_model(name: str):
    if name not in _MODEL:
        from faster_whisper import WhisperModel
        own = RT.STATE / "models"
        here = (own / f"models--Systran--faster-whisper-{name}" / "snapshots").is_dir()
        _MODEL[name] = WhisperModel(name, device="cpu", compute_type="int8", local_files_only=True, **({"download_root": str(own)} if here else {}))
    return _MODEL[name]


def _speech_hint() -> str:
    """Words the recogniser should expect: the apps actually installed here.

    "Apple Music" was heard as "our music" - ordinary words, so nothing about the
    transcript looked wrong. Whisper accepts a prompt of expected vocabulary;
    giving it the installed names is the cheapest accuracy gain available, and
    the launcher's resolver is the net for what still slips through.
    """
    try:
        from . import pc_control as PC
        names = list(PC._START_APPS.get("names") or [])
        used = PC._launch_history()
    except Exception:
        return ""
    ranked = sorted(names, key=lambda n: (-used.get(n.casefold(), 0), len(n)))[:24]
    if not ranked:
        return ""
    head = "Smith, show the dashboard. Smith, clear the dashboard. Smith, open Home. " + " ".join(f"Open {n}." for n in ranked[:8])
    rest = ", ".join(ranked[8:])
    extra = ["ingest", "record", "rename", "Agent Hub", "missions", "automations", "the weather"]
    try:
        from . import rea_inspect as REA
        extra += [p.stem for p in sorted(REA.EVIDENCE.glob("*.json"))][:8]
        from . import user_facts as F
        loc = str(F.get("location") or "").split(",")[0].strip()
        if loc:
            extra.append(loc)
    except Exception:
        pass
    return (head + (" " + rest + "." if rest else "") + " " + ", ".join(extra) + ".")[:700]


def _transcribe_file(path: str, name: str, lang: "str | None", hint: str = "") -> str:
    if RT.PACKAGED:
        r = RT.run([str(RT.python_for("speech")), str(RT.ASSETS / "packaging" / "speech_worker.py"),
                    "transcribe", name, str(RT.STATE / "models"), path, lang or ""], 180)
        if r.returncode:
            raise RuntimeError(r.stderr[-1000:])
        text = json.loads(r.stdout)["text"]
        return "" if _clean(text) in _HALLUCINATIONS else text
    # beam_size 3 rather than 1 (greedy): a little slower on CPU, and the
    # difference is mostly in exactly the short proper-noun commands used here.
    segs, _info = _load_model(name).transcribe(path, language=lang, vad_filter=True, beam_size=3,
                                               condition_on_previous_text=False,
                                               initial_prompt=hint or None)
    text = " ".join(s.text.strip() for s in segs
                    if _keep_segment(s.text, getattr(s, "no_speech_prob", 0.0), getattr(s, "avg_logprob", 0.0), getattr(s, "compression_ratio", 1.0))).strip()
    return "" if _clean(text) in _HALLUCINATIONS else text


@routes.get("/api/voice/status")
async def api_status(request: web.Request) -> web.Response:
    return web.json_response(await asyncio.get_running_loop().run_in_executor(None, whisper_status))


@routes.get("/api/voice/turn/status")
async def api_turn_status(request: web.Request) -> web.Response:
    from .. import turn_model as TM
    return web.json_response(TM.status())


@routes.post("/api/voice/turn/install")
async def api_turn_install(request: web.Request) -> web.Response:
    """The one place the turn-detection models are downloaded: on request, never at start-up."""
    from .. import turn_model as TM
    try:
        got = await asyncio.get_running_loop().run_in_executor(None, TM.install)
    except Exception as exc:
        raise web.HTTPBadGateway(text=f"download failed: {str(exc)[:140]}")
    return web.json_response(got)


@routes.post("/api/voice/turn")
async def api_turn(request: web.Request) -> web.Response:
    """Is the person's turn finished? Body is one audio segment; X-Turn groups segments of one turn."""
    from .. import turn_model as TM
    data = await request.read()
    if not data or len(data) > 8 * 1024 * 1024:
        raise web.HTTPBadRequest(text="send 1 byte to 8 MB of audio")
    tid = (request.headers.get("X-Turn") or "default")[:40]
    got = await asyncio.get_running_loop().run_in_executor(
        None, TM.judge, tid, data, request.headers.get("X-Reset") == "1")
    return web.json_response(got)


@routes.post("/api/voice/transcribe")
async def api_transcribe(request: web.Request) -> web.Response:
    st = whisper_status()
    if not st["whisper"]:
        raise web.HTTPNotImplemented(text=st["note"])
    data = await request.read()
    if not data or len(data) > 8 * 1024 * 1024:
        raise web.HTTPBadRequest(text="send 1 byte to 8 MB of audio")
    ct = (request.content_type or "").lower()
    fd, path = tempfile.mkstemp(suffix=".wav" if "wav" in ct else ".ogg" if "ogg" in ct else ".mp4" if "mp4" in ct else ".webm")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        t0 = time.time()
        try:                                   # warm the installed-app list; cached after the first call
            from . import pc_control as PC
            await PC.start_app_names()
        except Exception:
            pass
        hint = _speech_hint()
        async with _LOCK:
            text = await asyncio.get_running_loop().run_in_executor(
                None, _transcribe_file, path, st["model"], request.query.get("lang", "en") or None, hint)
        return web.json_response({"text": text, "model": st["model"], "seconds": round(time.time() - t0, 2)})
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


# ── speaking: Microsoft neural voices via edge-tts (the reply text is sent, never your audio) ───────────────────────────
VOICES = [
    {"id": "smith", "name": "Smith · Australian, deep, normal pace", "voice": "en-AU-WilliamMultilingualNeural", "rate": "+0%", "pitch": "-22Hz"},
    {"id": "smith-deep", "name": "Smith · deep, a little slower", "voice": "en-AU-WilliamMultilingualNeural", "rate": "-8%", "pitch": "-22Hz"},
    {"id": "smith-low", "name": "Smith · lower and measured (the earlier default)", "voice": "en-AU-WilliamMultilingualNeural", "rate": "-10%", "pitch": "-12Hz"},
    {"id": "sonia", "name": "Sonia · British, female", "voice": "en-GB-SoniaNeural", "rate": "+4%", "pitch": "+0Hz"},
    {"id": "ryan", "name": "Ryan · British, male", "voice": "en-GB-RyanNeural", "rate": "+2%", "pitch": "+0Hz"},
    {"id": "libby", "name": "Libby · British, female", "voice": "en-GB-LibbyNeural", "rate": "+4%", "pitch": "+0Hz"},
    {"id": "thomas", "name": "Thomas · British, male", "voice": "en-GB-ThomasNeural", "rate": "+2%", "pitch": "+0Hz"},
    {"id": "aria", "name": "Aria · American, female", "voice": "en-US-AriaNeural", "rate": "+4%", "pitch": "+0Hz"},
    {"id": "guy", "name": "Guy · American, male", "voice": "en-US-GuyNeural", "rate": "+2%", "pitch": "+0Hz"},
    {"id": "natasha", "name": "Natasha · Australian, female", "voice": "en-AU-NatashaNeural", "rate": "+4%", "pitch": "+0Hz"},
    {"id": "christopher", "name": "Christopher · American, male, steady", "voice": "en-US-ChristopherNeural", "rate": "+0%", "pitch": "-4Hz"},
    {"id": "andrew", "name": "Andrew · American, male, warm", "voice": "en-US-AndrewNeural", "rate": "+0%", "pitch": "+0Hz"},
    {"id": "brian", "name": "Brian · American, male, relaxed", "voice": "en-US-BrianNeural", "rate": "+0%", "pitch": "+0Hz"},
    {"id": "jenny", "name": "Jenny · American, female", "voice": "en-US-JennyNeural", "rate": "+2%", "pitch": "+0Hz"},
    {"id": "connor", "name": "Connor · Irish, male", "voice": "en-IE-ConnorNeural", "rate": "+0%", "pitch": "+0Hz"},
    {"id": "emily", "name": "Emily · Irish, female", "voice": "en-IE-EmilyNeural", "rate": "+2%", "pitch": "+0Hz"},
    {"id": "liam", "name": "Liam · Canadian, male", "voice": "en-CA-LiamNeural", "rate": "+0%", "pitch": "+0Hz"},
    {"id": "prabhat", "name": "Prabhat · Indian, male", "voice": "en-IN-PrabhatNeural", "rate": "+0%", "pitch": "+0Hz"},
    {"id": "luke", "name": "Luke · South African, male", "voice": "en-ZA-LukeNeural", "rate": "+0%", "pitch": "+0Hz"},
    {"id": "viktor-soft", "name": "Viktor · soft British, slow and measured", "voice": "en-GB-ThomasNeural", "rate": "-8%", "pitch": "-8Hz"},
    {"id": "neo-calm", "name": "Neo · calm American, low and unhurried", "voice": "en-US-BrianNeural", "rate": "-6%", "pitch": "-6Hz"},
    {"id": "medic", "name": "Medic · German voice reading English", "voice": "de-DE-ChristophNeural", "rate": "-2%", "pitch": "-2Hz"},
    {"id": "remy", "name": "Remy · French accent, male", "voice": "fr-FR-RemyMultilingualNeural", "rate": "+0%", "pitch": "+0Hz"},
]
_VOICE_BY_ID = {v["id"]: v for v in VOICES}
_X_ID = re.compile(r"x:[a-z]{2,3}-[A-Za-z]{2,4}(?:-[A-Za-z]+)?-[A-Za-z0-9]+Neural")


def voice_by_id(vid: str) -> "dict | None":
    """One of the tuned voices above, or any other voice Microsoft offers as `x:<short name>` (for example x:de-DE-ChristophNeural) with its own pace and pitch untouched."""
    v = _VOICE_BY_ID.get(vid)
    if v:
        return v
    if isinstance(vid, str) and vid.startswith("k:"):                       # a Kokoro voice that is on this PC (see kokoro_tts)
        from . import kokoro_tts as KT
        k = next((x for x in KT.voices() if x["id"] == vid), None)
        return {"id": vid, "name": k["name"], "voice": k["voice"], "rate": "+0%", "pitch": "+0Hz", "engine": "kokoro"} if k else None
    if isinstance(vid, str) and _X_ID.fullmatch(vid):
        short = vid[2:]
        return {"id": vid, "name": short, "voice": short, "rate": "+0%", "pitch": "+0Hz"}
    return None


_CATALOG: dict = {"at": 0.0, "voices": []}


async def voice_catalog() -> "list[dict]":
    """Every voice Microsoft's service offers (about 300): [{"id": "x:...", "n": name, "l": locale, "g": "Male"|"Female", "lang": "German (Germany)"}]. Asked for once a week and kept in the state folder; nothing is sent but the request for the list."""
    now = time.time()
    if _CATALOG["voices"] and now - _CATALOG["at"] < 3 * 86400:
        return _CATALOG["voices"]
    f = RT.STATE / "voice_catalog.json"
    try:
        saved = json.loads(f.read_text(encoding="utf-8"))
        if isinstance(saved, dict) and saved.get("voices") and now - float(saved.get("at") or 0) < 7 * 86400:
            _CATALOG.update(saved)
            return _CATALOG["voices"]
    except (OSError, ValueError):
        saved = None
    try:
        import edge_tts
        raw = await asyncio.wait_for(edge_tts.list_voices(), timeout=8)
        out = []
        for v in raw:
            short = str(v.get("ShortName") or "")
            if not short.endswith("Neural") or not _X_ID.fullmatch("x:" + short):
                continue
            fr = str(v.get("FriendlyName") or "")
            lang = fr.split(" - ", 1)[1].strip() if " - " in fr else str(v.get("Locale") or "")
            nm = short.split("-", 2)[2].replace("MultilingualNeural", " (multilingual)").replace("Neural", "")
            out.append({"id": "x:" + short, "n": nm, "l": str(v.get("Locale") or ""), "g": str(v.get("Gender") or ""), "lang": lang})
        if out:
            _CATALOG.update({"at": now, "voices": out})
            RT.write_json(f, _CATALOG)
            return out
    except Exception as exc:  # noqa: BLE001 - offline or the package is not here: the tuned voices alone
        logger.info("voice: could not list Microsoft's voices: %s", exc)
    if isinstance(saved, dict) and saved.get("voices"):
        _CATALOG.update(saved)
    return _CATALOG["voices"]
# Each core agent has its own voice, picked in the Talk window and kept here. `fx` / `fxs` are the robotic layer (amount, style); absent for Smith means the one he already uses.
AGENT_VOICE_DEFAULTS = {"smith": {"voice": "smith"}, "orchestrator": {"voice": "viktor-soft", "fx": "off", "fxs": "radio"}, "neo": {"voice": "neo-calm", "fx": "off", "fxs": "radio"}, "doctor": {"voice": "medic", "fx": "off", "fxs": "radio"}}
# The sound each character is meant to have (the VOICE TEST panel's RECOMMENDED button). Only voices that exist in the free Microsoft set; nothing to download. None of this has been listened to by a person yet.
RECOMMENDED = {
    "smith": {"voice": "smith-deep", "fx": "p5", "fxs": "radio", "fast": "k:am_onyx", "note": "Agent Smith: low, slow, clipped, Australian male. Deep William a little slower, a 5% radio layer. Fast alternative on this PC: Onyx (deep American), with your robotic layer on top."},
    "orchestrator": {"voice": "viktor-soft", "fx": "off", "fxs": "radio", "fast": "k:am_onyx", "note": "Viktor (Arcane): soft, tired, precise, British male. Thomas, slow and low, no effect."},
    "neo": {"voice": "neo-calm", "fx": "off", "fxs": "radio", "fast": "k:am_onyx", "note": "Neo: quiet, flat, unhurried American male. Brian, slower and lower, no effect."},
    "doctor": {"voice": "medic", "fx": "off", "fxs": "radio", "note": "Medic (TF2): German accent, brisk, confident. A German neural voice reading English; Microsoft has no German-accent English voice, so this is the nearest."},
}
_FX_RE = re.compile(r"[a-z0-9]{1,8}")
# The line each agent speaks in the VOICE TEST panel until you type your own; whatever you type is kept for that agent.
AGENT_LINES = {"smith": "I have the results you asked for. Shall I go on?", "orchestrator": "I am more than I ever was.",
               "neo": "I can see it now. Let me show you.", "doctor": "Hold still. This will only hurt a little."}
# Shaped delivery: Microsoft's voice service rejects SSML (breaks, emphasis, nested prosody all return no audio, tested 14 Nov), so the only levers are the voice, its rate and pitch for a whole request.
# The page therefore cuts a line into phrases, asks for each with a slightly different rate and pitch, and leaves the pauses itself. `delivery` is {"on": bool, "pace": -20..20 (percent), "pauses": 0.5..2.5}.
_DELIVERY_KEYS = {"on": bool, "pace": int, "pauses": float}


def _clean_delivery(d) -> dict:
    out = {}
    if isinstance(d, dict):
        if isinstance(d.get("on"), bool):
            out["on"] = d["on"]
        if isinstance(d.get("pace"), (int, float)) and not isinstance(d.get("pace"), bool):
            out["pace"] = int(max(-20, min(20, d["pace"])))
        if isinstance(d.get("pauses"), (int, float)) and not isinstance(d.get("pauses"), bool):
            out["pauses"] = round(float(max(0.5, min(2.5, d["pauses"]))), 2)
    return out


def _adj(base: str, delta: int, unit: str, lo: int, hi: int) -> str:
    """A voice's own rate or pitch ("-8%", "-22Hz") moved by the page's adjustment, kept inside what the service accepts."""
    m = re.fullmatch(r"([+-]?\d+)\s*(?:%|Hz)", str(base or "0"))
    n = int(m.group(1)) if m else 0
    return f"{max(lo, min(hi, n + delta)):+d}{unit}"


def _agent_voice_file() -> Path:
    return RT.STATE / "agent_voices.json"


def _read_saved() -> dict:
    try:
        cur = json.loads(_agent_voice_file().read_text(encoding="utf-8"))
        return cur if isinstance(cur, dict) else {}
    except (OSError, ValueError):
        return {}


def agent_voices() -> dict:
    """Every core agent's voice setting: the saved one where it is still valid, else the default."""
    try:
        saved = json.loads(_agent_voice_file().read_text(encoding="utf-8"))
        saved = saved if isinstance(saved, dict) else {}
    except (OSError, ValueError):
        saved = {}
    out = {}
    for a, d in AGENT_VOICE_DEFAULTS.items():
        sv = saved.get(a) or {}
        row = {**d, **{k: v for k, v in sv.items() if k in ("voice", "fx", "fxs") and isinstance(v, str)}}
        if not voice_by_id(row.get("voice")):
            row["voice"] = d["voice"]
        row["line"] = sv["line"][:300] if isinstance(sv.get("line"), str) and sv["line"].strip() else AGENT_LINES[a]
        row["delivery"] = {"on": False, "pace": 0, "pauses": 1.0, **_clean_delivery(sv.get("delivery"))}
        out[a] = row
    return out
_TTS_CACHE: dict = {}
_TTS_LOCK = None
_VOICE_DOWN: dict = {}


@routes.get("/api/voice/voices")
async def api_voices(request: web.Request) -> web.Response:
    try:
        import edge_tts  # noqa: F401
        ok = True
    except Exception:
        ok = RT.PACKAGED and RT.python_for("speech").is_file()
    return web.json_response({"voices": [{"id": v["id"], "name": v["name"]} for v in VOICES], "default": VOICES[0]["id"], "neural": ok, "agents": agent_voices(), "recommended": RECOMMENDED, "catalog": (await voice_catalog()) if request.query.get("all") else [], "kokoro": _kokoro_voices()})


def _kokoro_voices() -> "list[dict]":
    try:
        from . import kokoro_tts as KT
        return [{"id": v["id"], "name": v["name"]} for v in KT.voices()]
    except Exception:  # noqa: BLE001
        return []


@routes.post("/api/voice/warm")
async def api_warm(request: web.Request) -> web.Response:
    """Load the on-PC speech model now, so the first sentence of a conversation is not the one that waits for it."""
    from . import kokoro_tts as KT
    return web.json_response({"ready": await KT.warm()})


@routes.post("/api/voice/agent-voice")
async def api_agent_voice(request: web.Request) -> web.Response:
    """{agent, voice, fx?, fxs?}: the voice (and robotic layer) one core agent speaks with from now on."""
    b = await _body(request)
    a = str(b.get("agent") or "")
    if a not in AGENT_VOICE_DEFAULTS:
        raise web.HTTPBadRequest(text="agent must be one of: " + ", ".join(AGENT_VOICE_DEFAULTS))
    if b.get("reset"):                                  # back to the built-in voice for this agent
        try:
            cur = json.loads(_agent_voice_file().read_text(encoding="utf-8"))
            cur = cur if isinstance(cur, dict) else {}
        except (OSError, ValueError):
            cur = {}
        cur.pop(a, None)
        RT.write_json(_agent_voice_file(), cur)
        return web.json_response({"ok": True, "agents": agent_voices()})
    row = {}
    if "line" in b:
        if not isinstance(b["line"], str):
            raise web.HTTPBadRequest(text="line must be text")
        row["line"] = b["line"].strip()[:300]
    if "delivery" in b:
        row["delivery"] = _clean_delivery(b["delivery"])
    if "voice" not in b and row:                        # only the test line or the delivery changed
        cur = _read_saved()
        cur[a] = {**(cur.get(a) or {}), **row}
        RT.write_json(_agent_voice_file(), cur)
        return web.json_response({"ok": True, "agents": agent_voices()})
    if not voice_by_id(str(b.get("voice") or "")):
        raise web.HTTPBadRequest(text="unknown voice")
    row["voice"] = str(b["voice"])
    for k in ("fx", "fxs"):
        if b.get(k) is not None:
            if not _FX_RE.fullmatch(str(b[k])):
                raise web.HTTPBadRequest(text=f"bad {k}")
            row[k] = str(b[k])
    try:
        cur = json.loads(_agent_voice_file().read_text(encoding="utf-8"))
        cur = cur if isinstance(cur, dict) else {}
    except (OSError, ValueError):
        cur = {}
    cur[a] = {**(cur.get(a) or {}), **row}
    RT.write_json(_agent_voice_file(), cur)
    return web.json_response({"ok": True, "agents": agent_voices()})


def _speakable(text: str) -> str:
    t = re.sub(r"[*_`#>\[\]]", "", text or "")
    return re.sub(r"\s+", " ", t).strip()[:600]


@routes.post("/api/voice/speak")
async def api_speak(request: web.Request) -> web.Response:
    b = await _body(request)
    text = _speakable(str(b.get("text") or ""))
    vid = str(b.get("voice") or "") or (agent_voices().get(str(b.get("agent") or "")) or {}).get("voice", "")          # a voice named in the request wins (the test box), else the agent's own
    v = voice_by_id(vid) or VOICES[0]
    if not text:
        raise web.HTTPBadRequest(text="no text")
    try:                                               # the page's shaped delivery: a little slower or lower for this phrase only
        ra, pa = int(float(b.get("rate") or 0)), int(float(b.get("pitch") or 0))
    except (TypeError, ValueError):
        ra = pa = 0
    ra, pa = max(-50, min(30, ra)), max(-30, min(20, pa))
    if ra or pa:
        v = {**v, "rate": _adj(v["rate"], ra, "%", -60, 60), "pitch": _adj(v["pitch"], pa, "Hz", -60, 40)}
    key = (text, v["id"], ra, pa)
    if v.get("engine") == "kokoro":
        if key in _TTS_CACHE:
            return web.Response(body=_TTS_CACHE[key][0], content_type="audio/wav", headers={"X-Voice-Used": v["voice"], "X-Voice-Fallback": "", "X-Voice-Cached": "1"})
        from . import kokoro_tts as KT
        t0 = time.time()
        try:
            wav = await KT.synth(text, v["voice"], 1.0 + int(re.sub(r"[^0-9+-]", "", v["rate"]) or 0) / 100.0)
            if len(_TTS_CACHE) > 80:
                _TTS_CACHE.pop(next(iter(_TTS_CACHE)))
            _TTS_CACHE[key] = (wav, v["voice"], "")
            return web.Response(body=wav, content_type="audio/wav", headers={"X-Voice-Used": v["voice"], "X-Voice-Fallback": "", "X-Engine-Ms": str(int((time.time() - t0) * 1000))})
        except Exception as exc:  # noqa: BLE001 - the on-PC model is not available just now: the same line is spoken by Microsoft's voice instead
            logger.info("voice: kokoro failed (%s); using a Microsoft voice", exc)
            v = _VOICE_BY_ID["ryan"]
            key = (text, v["id"], 0, 0)
    if key in _TTS_CACHE:
        return web.Response(body=_TTS_CACHE[key][0], content_type="audio/mpeg", headers={"X-Voice-Used": _TTS_CACHE[key][1], "X-Voice-Fallback": _TTS_CACHE[key][2], "X-Voice-Cached": "1"})
    try:
        import edge_tts
        in_process = True
    except Exception:
        in_process = False
        if not (RT.PACKAGED and RT.python_for("speech").is_file()):
            raise web.HTTPNotImplemented(text="Neural voices are not installed, so your browser's own voice is speaking. Settings > Everything optional > Neural voices > INSTALL.")

    async def go() -> bytes:
        if not in_process:
            # Neural TTS lives in the managed speech runtime, not in the Hub.
            proc = await asyncio.create_subprocess_exec(
                str(RT.python_for("speech")), str(RT.ASSETS / "packaging" / "speech_worker.py"), "speak",
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            try:
                out, err = await proc.communicate(json.dumps({"text": text, **v}).encode("utf-8"))
                if proc.returncode:
                    raise RuntimeError(err.decode(errors="replace")[-300:])
                return out
            finally:
                if proc.returncode is None:
                    proc.kill()
                    await proc.wait()
        buf = b""
        async for ch in edge_tts.Communicate(text, v["voice"], rate=v["rate"], pitch=v["pitch"]).stream():
            if ch["type"] == "audio":
                buf += ch["data"]
        return buf
    audio, last = b"", ""
    # Microsoft renames and retires voices (en-AU-WilliamNeural became en-AU-WilliamMultilingualNeural and the old name now answers with no audio at all): if the chosen voice returns
    # nothing, the same voice under its newer name is tried, then a British male voice, so Smith always speaks. A dropped first connection gets one more try.
    # Microsoft's service answers "no audio" for some voices much of the time (en-AU-William failed most requests when this was written; Ryan, Thomas and Guy did not). Waiting for a
    # voice that keeps failing made every reply slow, so a voice that fails is set aside for ten minutes and a reliable deep British voice speaks instead, at once. Pieces are made one at a time.
    global _TTS_LOCK
    if _TTS_LOCK is None:
        _TTS_LOCK = asyncio.Semaphore(2)               # two phrases at a time: shaped delivery asks for several, and one at a time made it slow
    asked_voice = v["voice"]
    fallback = {**v, "voice": "en-GB-RyanNeural", "pitch": "-18Hz"}
    async with _TTS_LOCK:
        order = [fallback] if _VOICE_DOWN.get(v["voice"], 0) > time.time() else [v, fallback]
        for attempt, cand in enumerate(order):
            v = cand
            try:
                audio = await asyncio.wait_for(go(), timeout=9)
                if audio:
                    break
            except Exception as exc:  # noqa: BLE001
                last = f"{type(exc).__name__}: {str(exc)[:120]}"
                logger.info("voice: edge-tts %s failed: %s", cand["voice"], last)
            if attempt == 0 and len(order) == 2:
                _VOICE_DOWN[order[0]["voice"]] = time.time() + 600
    if not audio and last:
        raise web.HTTPServiceUnavailable(text=f"edge-tts did not answer ({last})")
    if not audio:
        raise web.HTTPServiceUnavailable(text="no audio came back")
    fell_back = "1" if v["voice"] != asked_voice else ""                 # the chosen voice did not answer and Ryan spoke instead: the test panel says so
    if len(_TTS_CACHE) > 80:
        _TTS_CACHE.pop(next(iter(_TTS_CACHE)))
    if not fell_back:                                                    # a fallback is not cached under the chosen voice: the next try asks for the real one again
        _TTS_CACHE[key] = (audio, v["voice"], "")
    return web.Response(body=audio, content_type="audio/mpeg", headers={"X-Voice-Used": v["voice"], "X-Voice-Fallback": fell_back})


@routes.get("/smith-icon.png")
async def smith_icon(request: web.Request) -> web.Response:
    from .. import agents_ui
    # the small, still picture: this one sits on the Talk button at 28 px, so it must be cheap to draw (the animated vector is for the landing page and the Agency page)
    art = Path(__file__).resolve().parent.parent / "static" / "agent-art" / "smith-still.png"      # the full portrait, the same framing as the landing page's vector
    body = art.read_bytes() if art.is_file() else base64.b64decode(agents_ui._SMITH_D_B64)
    return web.Response(body=body, content_type="image/png", headers={"Cache-Control": "no-cache"})


