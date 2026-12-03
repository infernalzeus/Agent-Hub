"""Who answers when you chat with the Hub: your choice, changeable at any time, never fixed in code.

The Agency menu has two pickers. "All agents use" is the model missions run on (auto / free cloud / local / a pinned id).
"Chat answers by" is this one, for what you say in TALK and the research answers it gives back:

    follow       the same as all agents: this PC's quick local model for plain talk, then the mission model for lookups
    local        this PC's model through Ollama only
    free-cloud   the free cloud models through OpenCode; the local quick lane is skipped
    claude-code  your own Claude Code sign-in (the `claude` command), the same way the Doctor runs
    codex        your own Codex sign-in (the `codex` command)

Claude Code and Codex use whatever plan or key that command is signed in with; the Hub never sees or stores it. If the
command is not installed or not signed in, the answer says so and how to fix it, rather than silently using another model.
The setting lives with the model policy in hub/agent_knowledge/model_policy.json (git-ignored, per machine).
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import AsyncIterator

from ..config import logger

ENGINES = {
    "follow": "Same as all agents",
    "local": "This computer's model (Ollama)",
    "free-cloud": "Free cloud models",
    "claude-code": "Claude Code (your sign-in)",
    "codex": "Codex (your sign-in)",
}
CLI = {"claude-code": "claude", "codex": "codex"}
_HIDE = 0x08000000 if os.name == "nt" else 0          # no console window flashing up on Windows


def _policy_file() -> Path:
    from .. import agent_knowledge as AK
    return AK.POLICY_FILE


def engine() -> str:
    try:
        v = json.loads(_policy_file().read_text(encoding="utf-8")).get("chat")
        return v if v in ENGINES else "follow"
    except Exception:  # noqa: BLE001
        return "follow"


def set_engine(value: str) -> str:
    value = (value or "follow").strip()
    if value not in ENGINES:
        raise ValueError(f"unknown chat engine {value!r}")
    f = _policy_file()
    try:
        cur = json.loads(f.read_text(encoding="utf-8"))
        cur = cur if isinstance(cur, dict) else {}
    except Exception:  # noqa: BLE001
        cur = {}
    cur["chat"] = value
    f.write_text(json.dumps(cur, indent=2), encoding="utf-8")
    return value


# How to add each one yourself. The Hub does not run these installers: they install outside its folder, so they are yours to run.
HOW = {
    "claude-code": {"name": "Claude Code", "link": "https://docs.anthropic.com/en/docs/claude-code/setup",
                    "signin": "Open Terminal (Windows: PowerShell), type claude, and sign in when it asks (or type /login)."},
    "codex": {"name": "Codex", "link": "https://developers.openai.com/codex/cli",
              "signin": "Open Terminal (Windows: PowerShell), type codex login, and sign in in the browser window."},
}


_SIGNED: dict = {}


def signed_in(eng: str) -> "bool | None":
    """Is this command signed in? Asked of the command itself (claude auth status / codex login status), cached for a minute."""
    import subprocess
    import time as _t
    from .. import cli_tools as _CT
    hit = _SIGNED.get(eng)
    if hit and _t.time() - hit[1] < 60:
        return hit[0]
    exe = _CT.find(CLI[eng])
    if not exe:
        return None
    try:
        if eng == "claude-code":
            r = subprocess.run([exe, "auth", "status"], capture_output=True, text=True, timeout=15)
            ok = bool(json.loads(r.stdout or "{}").get("loggedIn"))
        else:
            r = subprocess.run([exe, "login", "status"], capture_output=True, text=True, timeout=15)
            ok = r.returncode == 0 and "logged in" in (r.stdout + r.stderr).lower()
    except Exception:  # noqa: BLE001
        return None
    _SIGNED[eng] = (ok, _t.time())
    return ok


def open_sign_in(eng: str) -> str:
    """Open a terminal window running the command's own sign-in, so the person signs in there. The Hub never sees the sign-in."""
    import shlex
    import subprocess
    from .. import cli_tools as _CT
    exe = _CT.find(CLI[eng])
    if not exe:
        raise RuntimeError(f"{ENGINES[eng]} is not installed on this computer.")
    args = [exe, "auth", "login"] if eng == "claude-code" else [exe, "login"]
    _SIGNED.pop(eng, None)
    if sys.platform == "darwin":
        line = " ".join(shlex.quote(a) for a in args)
        script = f'tell application "Terminal" to do script "{line.replace(chr(92), chr(92) * 2).replace(chr(34), chr(92) + chr(34))}"'
        subprocess.Popen(["osascript", "-e", script, "-e", 'tell application "Terminal" to activate'])
    elif os.name == "nt":
        subprocess.Popen(["cmd", "/c", "start", "powershell", "-NoExit", "-Command", "& " + " ".join(f"'{a}'" for a in args)])
    else:
        raise RuntimeError("Open a terminal and run: " + " ".join(args))
    return "A Terminal window opened with the sign-in. Finish it there, then come back here."


def status() -> dict:
    """What can be chosen and whether each command is on this machine. Looks only; runs nothing."""
    from .. import cli_tools as _CT
    found = {k: _CT.find(cmd) for k, cmd in CLI.items()}
    return {"engine": engine(), "opencode": has_opencode(),
            "engines": [{"id": k, **HOW[k], "installed": bool(found[k]), "where": _CT.where(CLI[k]),
                         "signed_in": signed_in(k) if found[k] else None} for k in CLI],
            "choices": [{"id": k, "name": v, "available": (bool(found[k]) if k in CLI else True),
                         "note": ("" if k not in CLI or found[k] else
                                  f"the `{CLI[k]}` command is not installed on this computer")} for k, v in ENGINES.items()]}


def local_lane_allowed() -> bool:
    """May plain talk use this PC's quick Ollama model? Not when the person chose a cloud or a signed-in engine."""
    e = engine()
    if e == "local":
        return True
    if e == "follow":
        from .. import agent_knowledge as AK
        return AK.model_policy() != "free-cloud"
    return False


def needs_ollama() -> bool:
    """Does the research answer rung need Ollama running? Only when its model goes through Ollama."""
    e = engine()
    if e in CLI or e == "free-cloud":
        return False
    from .. import agent_knowledge as AK
    return e == "local" or AK.resolved_default_model().startswith("ollama/")


def scratch_model() -> "str | None":
    """The OpenCode model the answer rung should pin, or None to use the agent's own / the policy."""
    from .. import agent_knowledge as AK
    e = engine()
    if e == "local":
        return AK.LOCAL_MODEL
    if e == "free-cloud":
        return AK.FAST_FREE_MODEL
    return None


# ── whatever is on this computer: the agents must work with any one of OpenCode, Claude Code, Codex or a local Ollama model ──
_NOT_CHAT = ("tev", "nimble", "embed", "nomic", "bge", "mxbai")      # decision / embedding models: they do not hold a conversation


def has_opencode() -> bool:
    from .opencode import OPENCODE_EXE
    return Path(OPENCODE_EXE).is_file()


def available_cli() -> "list[str]":
    from .. import cli_tools as _CT
    return [k for k, cmd in CLI.items() if _CT.find(cmd)]


async def local_chat_model() -> "str | None":
    """A chat model Ollama has here: the preferred small ones first, else any the person pulled (not a decision or embedding model)."""
    from . import fast_chat as FC
    best = await FC.pick_model()
    if best:
        return best
    names = await FC._installed()
    return next((n for n in names if not n.lower().startswith(_NOT_CHAT)), None)


async def answer_engine() -> str:
    """Who runs the agent answer rung (research questions, talking to a named agent): 'claude-code' | 'codex' | 'opencode' | 'ollama'.
    The person's choice wins. 'Same as all agents' uses OpenCode when it is installed, otherwise whichever of Claude Code, Codex or a local
    model is here, so the agents still work with only one of them. Raises with what to install when nothing can answer."""
    e = engine()
    if e in CLI:
        return e
    if has_opencode():
        return "opencode"
    if e == "free-cloud":
        raise RuntimeError("The free cloud models run through OpenCode, which is not installed. Install it from the setup banner "
                           "(Install OpenCode), or pick another engine under Agency > Chat answers by.")
    if e == "follow":
        av = available_cli()
        if av:
            return av[0]
    if await local_chat_model():
        return "ollama"
    raise RuntimeError(nothing_message())


def nothing_message() -> str:
    return ("No model is set up to answer yet. Any one of these is enough: install OpenCode from the setup banner, install Claude Code "
            "or Codex and sign in once (Settings > Models & agents shows how), or download a chat model in Settings > Models & agents.")


async def ask_local(agent: str, brief: str, timeout: float) -> str:
    """The answer rung on a local Ollama model alone (no OpenCode): the persona and the brief, one answer, no tools."""
    import aiohttp
    from . import fast_chat as FC
    model = await local_chat_model()
    if not model:
        raise RuntimeError(nothing_message())
    msgs = [{"role": "system", "content": _persona_text(agent) or "You are a helpful assistant in Agent Hub."},
            {"role": "user", "content": brief}]
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as s:
        async with s.post(FC.OLLAMA + "/api/chat", json={"model": model, "stream": False, "think": False, "messages": msgs}) as r:
            if r.status != 200:
                raise RuntimeError(f"Ollama answered {r.status}: {(await r.text())[:160]}")
            return str(((await r.json()).get("message") or {}).get("content") or "").strip()[:6000]


async def action_cli() -> "str | None":
    """Should the Hub's 'what do you want me to do' step use a signed-in command? Yes when the person chose one, or on
    'Same as all agents' when no local chat model is here and one of them is."""
    e = engine()
    if e in CLI:
        return e
    if e == "follow" and not await local_chat_model():
        av = available_cli()
        return av[0] if av else None
    return None


async def ask_json(eng: str, system: str, history: "list", text: str, schema: dict) -> "dict | None":
    """The Hub's action step through Claude Code or Codex: the same instructions and fields the local model gets, one JSON object back."""
    lines = [system, "", "Conversation so far:"]
    for h in (history or [])[-8:]:
        lines.append(("Hub" if h.get("role") in ("assistant", "hub") else "User") + ": " + str(h.get("text", ""))[:400])
    lines += ["User: " + text, "",
              "Reply with ONE JSON object only, no other text, matching this JSON schema:", json.dumps(schema)]
    raw = await ask(eng, "\n".join(lines), timeout=45.0)
    start, end = raw.find("{"), raw.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        j = json.loads(raw[start:end + 1])
        return j if isinstance(j, dict) else None
    except ValueError:
        return None


def _persona_text(agent: str) -> str:
    try:
        from .. import agent_knowledge as AK
        p = AK._load_persona(agent) or {}
        return (p.get("body") or "").strip()[:4000]
    except Exception:  # noqa: BLE001
        return ""


def _argv(eng: str, out_file: str, web: bool) -> "list[str]":
    from .. import cli_tools as _CT
    exe = _CT.find(CLI[eng])
    if not exe:
        raise RuntimeError(f"{ENGINES[eng]} was chosen for chat, but the `{CLI[eng]}` command is not installed on this computer. "
                           "Settings > Models & agents shows how to install it, or pick another engine under Agency > Chat answers by.")
    if eng == "claude-code":
        argv = [exe, "-p", "--output-format", "text"]
        if web:
            argv += ["--allowedTools", "WebSearch", "WebFetch"]
        model = os.environ.get("AGENTHUB_CHAT_CLAUDE_MODEL")
        return argv + (["--model", model] if model else [])
    argv = [exe, "exec", "--skip-git-repo-check", "--sandbox", "read-only", "--output-last-message", out_file]
    model = os.environ.get("AGENTHUB_CHAT_CODEX_MODEL")
    return argv + (["--model", model] if model else []) + ["-"]          # "-": the prompt comes on stdin


async def ask(eng: str, prompt: str, timeout: float = 120.0, web: bool = False, cwd: "Path | None" = None) -> str:
    """One answer from the signed-in Claude Code or Codex command. The prompt goes in on stdin (no command-line length limit)."""
    fd, out_file = tempfile.mkstemp(prefix="hub-chat-", suffix=".txt")
    os.close(fd)
    try:
        argv = _argv(eng, out_file, web)
        work = cwd or Path(tempfile.gettempdir())
        proc = await asyncio.create_subprocess_exec(*argv, cwd=str(work), stdin=asyncio.subprocess.PIPE,
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                                                    creationflags=_HIDE)
        try:
            out, err = await asyncio.wait_for(proc.communicate(prompt.encode("utf-8")), timeout=timeout)
        except asyncio.TimeoutError:
            proc.kill()
            raise TimeoutError(f"{ENGINES[eng]} did not answer in {int(timeout)}s")
        text = ""
        if eng == "codex":
            try:
                text = Path(out_file).read_text(encoding="utf-8", errors="replace").strip()
            except OSError:
                text = ""
        text = text or out.decode("utf-8", "replace").strip()
        if proc.returncode and not text:
            why = err.decode("utf-8", "replace").strip()[-300:]
            if eng == "claude-code" and ("login" in why.lower() or "401" in why or "auth" in why.lower()):
                why = "Claude Code is signed out. Open a terminal, run `claude`, sign in with /login, then ask again."
            elif eng == "codex" and ("login" in why.lower() or "401" in why or "auth" in why.lower()):
                why = "Codex is signed out. Open a terminal, run `codex login`, then ask again."
            raise RuntimeError(why or f"{ENGINES[eng]} stopped with code {proc.returncode}")
        return text
    finally:
        try:
            os.unlink(out_file)
        except OSError:
            pass


async def ask_as(eng: str, agent: str, brief: str, timeout: float) -> str:
    """The answer rung (research questions, talking to a named agent) through a signed-in command: the persona's own text, then the brief."""
    persona = _persona_text(agent)
    prompt = (f"You are acting as this Agent Hub persona:\n\n{persona}\n\n---\n\n" if persona else "") + brief
    logger.info("chat_engine: %s answers as %s", eng, agent)
    return (await ask(eng, prompt, timeout=timeout, web=True))[:6000]


async def stream(eng: str, text: str, history: "list | None", name: str, role: str) -> AsyncIterator[str]:
    """Plain talk through a signed-in command. It answers whole, so the sentences come together, not one by one."""
    from . import fast_chat as FC
    lines = [FC.SYSTEM.format(name=name, role=role), ""]
    for h in (history or [])[-6:]:
        t = str(h.get("text") or "")[:300]
        if t:
            lines.append(("You" if h.get("role") in ("assistant", "hub") else "User") + ": " + t)
    lines += ["User: " + text[:500], "", "Reply with your spoken answer only."]
    answer = await ask(eng, "\n".join(lines), timeout=60.0)
    sents, _ = FC.split_sentences(answer, final=True)
    for s in sents:
        yield s
