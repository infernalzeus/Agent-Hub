"""Codex CLI as a third Missions runtime, alongside OpenCode and Claude Code.

Same role as `claude_runtime.py`: build the command, and turn what the program prints into events the rest of the mission
code already understands, so the private copy, the diff, review, APPLY / discard and the live feed need no changes.

    codex exec --json --full-auto --skip-git-repo-check [--model <id>] -      (the brief on stdin)

`--full-auto` lets it edit files inside the mission's private copy (its working folder) without asking; it cannot write
outside it. It runs on the person's own Codex sign-in (`codex login`); the Hub never sees that sign-in.

**Translation, not a second feed format.** Codex prints one JSON object per line (`thread.started`, `item.started` /
`item.completed` with an item of type agent_message, reasoning, command_execution, file_change, mcp_tool_call, web_search,
then `turn.completed` or `turn.failed`). Each is turned into the OpenCode-shaped event the feed, the transcript and the
final-answer reader already handle (`text`, `tool_use`, `reasoning`, `error`, `step_finish`). Older Codex builds wrap
events as `{"msg": {"type": ...}}`; both are read. What Codex printed, untouched, is kept beside the mission in
`codex.jsonl` for when something looks wrong.

**Personas.** Codex has no agent files of its own, so the persona's text goes at the top of the brief.
"""
from __future__ import annotations

import json
import shutil

from .. import cli_tools as _CT
CODEX_EXE = _CT.find("codex") or "codex"


def build_cmd(*, model: "str | None") -> "list[str]":
    exe = _CT.find("codex") or CODEX_EXE
    cmd = [exe, "exec", "--json", "--full-auto", "--skip-git-repo-check"]
    if model:
        cmd += ["--model", model]
    return cmd + ["-"]                       # "-": the brief comes on stdin (no command-line length limit)


def brief_with_persona(agent: str, brief: str, load_persona) -> str:
    try:
        p = load_persona(agent) or {}
        body = (p.get("body") or "").strip()
    except Exception:  # noqa: BLE001
        body = ""
    return (f"You are acting as this Agent Hub persona ({agent}):\n\n{body}\n\n---\n\n" if body else "") + brief


def _norm(ev: dict) -> dict:
    """The new flat shape, from either the flat one or the older {"msg": {...}} one."""
    msg = ev.get("msg")
    if isinstance(msg, dict) and msg.get("type"):
        t = msg["type"]
        if t == "agent_message":
            return {"type": "item.completed", "item": {"type": "agent_message", "text": msg.get("message", "")}}
        if t == "agent_reasoning":
            return {"type": "item.completed", "item": {"type": "reasoning", "text": msg.get("text", "")}}
        if t == "exec_command_begin":
            return {"type": "item.started", "item": {"type": "command_execution", "command": " ".join(msg.get("command") or [])}}
        if t == "exec_command_end":
            return {"type": "item.completed", "item": {"type": "command_execution", "command": "", "exit_code": msg.get("exit_code")}}
        if t in ("patch_apply_begin", "patch_apply_end"):
            return {"type": "item.completed", "item": {"type": "file_change", "changes": [{"path": p} for p in (msg.get("changes") or {})]}}
        if t == "task_complete":
            return {"type": "turn.completed"}
        if t in ("error", "stream_error"):
            return {"type": "error", "message": msg.get("message", "")}
        if t == "session_configured":
            return {"type": "thread.started", "thread_id": msg.get("session_id")}
        return {"type": "other"}
    return ev


def translate(ev: dict) -> "list[dict]":
    """One Codex event -> the OpenCode-shaped events the mission feed reads. [] for ones that show nothing."""
    ev = _norm(ev)
    t = ev.get("type")
    item = ev.get("item") or {}
    it = item.get("type")
    if t == "item.completed" and it == "agent_message":
        txt = str(item.get("text") or "").strip()
        return [{"type": "text", "part": {"text": txt}}] if txt else []
    if t == "item.completed" and it == "reasoning":
        return [{"type": "reasoning", "part": {"text": str(item.get("text") or "")}}]
    if t in ("item.started", "item.completed") and it == "command_execution":
        if t == "item.completed" and not item.get("command"):
            return []
        status = "running" if t == "item.started" else ("completed" if item.get("exit_code") in (0, None) else "error")
        return [{"type": "tool_use", "part": {"tool": "bash", "state": {"status": status, "input": {"command": item.get("command", "")}}}}]
    if t == "item.completed" and it == "file_change":
        return [{"type": "tool_use", "part": {"tool": "edit", "state": {"status": "completed", "input": {"filePath": str(c.get("path", ""))}}}}
                for c in (item.get("changes") or []) if isinstance(c, dict)]
    if t == "item.completed" and it in ("mcp_tool_call", "web_search"):
        hint = item.get("query") or item.get("tool") or it
        return [{"type": "tool_use", "part": {"tool": it, "state": {"status": "completed", "input": {"pattern": str(hint)}}}}]
    if t == "turn.completed":
        return [{"type": "step_finish", "part": {"reason": "stop"}}]
    if t == "turn.failed":
        return [{"type": "error", "error": error_text(ev) or "Codex stopped"}]
    if t == "error":
        return [{"type": "error", "error": error_text(ev) or "Codex reported an error"}]
    return []


def extract_session_id(ev: dict) -> "str | None":
    ev = _norm(ev)
    sid = ev.get("thread_id") if ev.get("type") == "thread.started" else None
    return sid if isinstance(sid, str) and sid else None


def error_text(ev: dict) -> "str | None":
    ev = _norm(ev)
    if ev.get("type") not in ("error", "turn.failed"):
        return None
    err = ev.get("error")
    text = (err.get("message") if isinstance(err, dict) else err) or ev.get("message") or json.dumps(ev)[:300]
    text = str(text)
    low = text.lower()
    if "login" in low or "401" in low or "unauthorized" in low or "not logged in" in low:
        return "Codex is signed out. Open a terminal, run `codex login`, then start the mission again."
    return text[:400]


def is_stop_event(ev: dict) -> bool:
    return _norm(ev).get("type") in ("turn.completed", "turn.failed")
