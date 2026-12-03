"""Setup-prerequisite detection.

Agent Hub has no install wizard, and it fronts things it doesn't ship (an
OpenCode install, your own app repos). Rather than a card silently failing
the first time you click it, this checks what's actually missing/unwired and
reports it so the UI can say so plainly — a link to the relevant README
section, not a mystery error.

Detection is the default for everything here. Two issues (OpenCode, YouTube
deps) additionally carry a same-machine, reversible `action` the UI can offer
as a one-click fix — see setup_actions.py for exactly what those run and why
they're the only ones. Everything else, and anything system-level (Node.js,
Tailscale), stays detect-and-point-at-the-README, or at most a copyable
command — never auto-installed.
"""
from __future__ import annotations

import asyncio
import os
import re
import shutil
import subprocess
import time
import sys
from pathlib import Path

from aiohttp import web

from .apps import APPS
from ..config import HUB_POWER_PIN, TAILSCALE_EXE, logger
from .opencode import OPENCODE_EXE
from . import setup_actions
from .. import runtime as RT

routes = web.RouteTableDef()

HERE = Path(__file__).resolve().parent.parent.parent  # Agent Hub/


def _module_missing_in(python_exe: str, modules: list[str]) -> list[str]:
    missing = []
    for mod in modules:
        try:
            r = subprocess.run([python_exe, "-c", f"import {mod}"],
                                capture_output=True, timeout=8)
            if r.returncode != 0:
                missing.append(mod)
        except Exception:
            missing.append(mod)
    return missing


OPENCODE_MIN_VERSION = (1, 18, 0)     # OpenCode Zen free tier rejects older clients with HTTP 426


def _opencode_version() -> tuple[int, ...] | None:
    try:
        r = subprocess.run([OPENCODE_EXE, "--version"], capture_output=True, text=True, timeout=8)
        m = re.search(r"(\d+)\.(\d+)\.(\d+)", r.stdout + r.stderr)
        return tuple(int(x) for x in m.groups()) if m else None
    except Exception:
        return None


def _check() -> list[dict]:
    issues: list[dict] = []

    from .. import locations as LOC
    why = {"saved": "your saved choice", "legacy": "set by this machine's local settings", "default": "the default"}
    for o in LOC.outside_hub():                 # the hub is meant to stay inside its own folder; say so for every place it is set to leave it
        issues.append({"severity": "warn", "title": f"{o['label']} is outside the Agent Hub folder",
                       "detail": f"{o['path']} ({why.get(o['source'], o['source'])}). The hub writes files there. Move it under {LOC.BASE} in LOCATIONS unless you mean it.",
                       "action": {"kind": "link", "label": "Review in SETTINGS", "href": "/setup"}})
    if LOC.configured():
        for r in LOC.REGISTRY:
            st = LOC.validate(r["key"], LOC.get(r["key"]))
            if st["level"] == "error":
                issues.append({"severity": "warn", "title": f"{r['label']}: {st['msg']}", "detail": r["purpose"],
                               "action": {"kind": "link", "label": "Fix in SETTINGS", "href": "/setup"}})

    if Path(OPENCODE_EXE).is_file():
        ver = _opencode_version()
        if ver and ver < OPENCODE_MIN_VERSION:
            issues.append({
                "severity": "warn", "title": f"OpenCode {'.'.join(map(str, ver))} is too old for the free models",
                "detail": "OpenCode Zen now rejects clients older than "
                          f"{'.'.join(map(str, OPENCODE_MIN_VERSION))} (HTTP 426) — every free-model mission fails until it's updated.",
                "readme_anchor": "#what-it-fronts",
                "action": {"kind": "install", "id": "update-opencode", "label": "Update OpenCode now"},
            })

    from . import chat_engine as CE
    if not Path(OPENCODE_EXE).is_file() and not CE.available_cli():
        # Only when no agent engine is here at all: OpenCode, Claude Code, Codex or a local model each make the agents work.
        issues.append({
            "severity": "info", "title": "No agent engine set up yet",
            "detail": "Chat, research answers and missions need any one of: OpenCode, Claude Code, Codex, or a chat model "
                      "on this computer. Install OpenCode here (inside the Hub's folder), or see Settings > Models & agents.",
            "action": {"kind": "install", "id": "install-opencode", "label": "Install OpenCode now"},
        })

    yt_missing = (_module_missing_in(setup_actions.yt_python_target(), ["yt_dlp", "mutagen"])
                  + _module_missing_in(sys.executable,
                                       ["googleapiclient", "google_auth_oauthlib"]))
    if yt_missing:
        issues.append({
            "severity": "info",
            "title": f"YouTube dependencies missing ({', '.join(sorted(set(yt_missing)))})",
            "detail": "YT Download and YT Upload won't work until these Python "
                       "packages are installed.",
            "readme_anchor": "#what-it-fronts",
            "action": {"kind": "install", "id": "install-yt-deps",
                       "label": "Install YouTube dependencies now"},
        })

    missing_apps = [cfg["name"] for cfg in APPS.values()
                     if not Path(cfg["cwd"]).is_dir()]
    if missing_apps:
        issues.append({
            "severity": "info",
            "title": f"{len(missing_apps)} app folder(s) not found: {', '.join(missing_apps)}",
            "detail": "These apps are on the dashboard but their folders are not on this computer. "
                       "Edit or remove them from the dashboard's app menu.",
            "readme_anchor": "#adding-a-new-app",
        })

    from .. import platforms as PF, power_settings as PS
    if PF.supports("power") and not PS.configured():
        issues.append({
            "severity": "warn", "title": "Power-menu PIN is not set",
            "detail": "Shutdown, restart, sleep and lock are open to anyone who can reach the Hub. Set a PIN in SETTINGS.",
            "action": {"kind": "link", "label": "Set a PIN in SETTINGS", "href": "/setup#hub"},
        })

    if os.name == "nt" and not (HERE / "Agent Hub.local.vbs").is_file():
        issues.append({
            "severity": "info", "title": "Agent Hub.local.vbs not set up",
            "detail": "Only needed for the desktop-app launcher's own-icon/"
                       "same-origin-as-phone bonus (Tailscale Serve URL). The "
                       "launcher works without it — falls back to localhost.",
            "readme_anchor": "#running-it-like-a-desktop-app-windows",
        })

    # Tailscale: technically optional, but it's what makes this a *remote*
    # control rather than a local page. Only flag if it's not even installed.
    tailscale = TAILSCALE_EXE if Path(TAILSCALE_EXE).is_file() else shutil.which("tailscale")
    if not tailscale:
        issues.append({
            "severity": "info", "title": "Tailscale not found",
            "detail": "The Hub runs fine on a plain LAN address, but Tailscale "
                       "is what lets you reach it from your phone anywhere. "
                       "Install it and sign in, then set up `tailscale serve` "
                       "for the HTTPS origin (see SETUP.md).",
            "readme_anchor": "#setup",
            "action": ({"kind": "command", "label": "Copy install command", "command": "winget install Tailscale.Tailscale"}
                       if os.name == "nt" else
                       {"kind": "link", "label": "Get Tailscale", "href": "https://tailscale.com/download"}),
        })
    else:
        try:
            r = subprocess.run([tailscale, "status"], capture_output=True,
                               text=True, timeout=4)
            if r.returncode != 0 or "Logged out" in (r.stdout + r.stderr):
                issues.append({
                    "severity": "info", "title": "Tailscale installed but not connected",
                    "detail": "Run `tailscale up` and sign in so other devices "
                               "can reach the Hub.",
                    "readme_anchor": "#setup",
                })
        except Exception:
            pass

    # Skills library: skills_sync publishes into OpenCode's global dir on every
    # hub start. If it's empty, the sync hasn't run (or failed).
    oc_skills = Path.home() / ".config" / "opencode" / "skills"
    if Path(OPENCODE_EXE).is_file() and not (oc_skills.is_dir() and any(oc_skills.iterdir())):
        issues.append({
            "severity": "info", "title": "Agent Skills not published yet",
            "detail": f"{oc_skills} is empty — the skill library hasn't synced. "
                       "It publishes automatically on hub start; check the log "
                       "for a `skills_sync` line.",
            "readme_anchor": "#agent-skills",
        })

    try:                                                   # every optional part that is not here, in one line, with the way to the list that adds it
        from . import optional_parts as OP
        need = [r for r in asyncio.run(OP.rows()) if r["state"] in OP.NEEDS]
        if need:
            issues.append({"severity": "info", "title": f"{len(need)} optional part(s) not ready: " + ", ".join(r["name"] for r in need[:6]) + ("…" if len(need) > 6 else ""),
                           "detail": "Each has its own INSTALL, DOWNLOAD or SIGN IN button in Settings > Everything optional. Nothing is added unless you press it.",
                           "action": {"kind": "link", "label": "Open Everything optional", "href": "/setup#parts"}})
    except Exception as exc:  # noqa: BLE001
        logger.info("setup_check: optional parts not checked: %s", exc)
    return issues


_CACHE: dict = {"at": 0.0, "issues": [], "busy": False}
_TTL = 60.0


def _safe_check() -> list[dict]:
    try:
        return _check()
    except Exception as exc:
        logger.warning("setup_check: %s", exc)
        return []


async def _refresh_cache() -> None:
    """`_check()` shells out (opencode --version, import probes, tailscale status) ~2s — it must run in a
    worker thread: run inline it froze EVERY request (menu tiles, status, clicks) while it ran."""
    if _CACHE["busy"]:
        return
    _CACHE["busy"] = True
    try:
        _CACHE["issues"] = await asyncio.get_running_loop().run_in_executor(None, _safe_check)
        _CACHE["at"] = time.time()
    finally:
        _CACHE["busy"] = False


@routes.get("/api/setup-status")
async def setup_status(request: web.Request) -> web.Response:
    # An installed build reports readiness through the onboarding wizard, which
    # owns the same capabilities — running these probes too would contradict it.
    if RT.PACKAGED:
        return web.json_response({"issues": []})
    if not _CACHE["at"]:
        await _refresh_cache()                       # first ever call: wait, but off the event loop
    elif time.time() - _CACHE["at"] > _TTL:
        asyncio.create_task(_refresh_cache())        # stale-while-revalidate: answer instantly, refresh behind
    return web.json_response({"issues": _CACHE["issues"]})


def setup(app: web.Application) -> None:
    if RT.PACKAGED:
        return                                       # onboarding owns capability state; nothing to probe
    async def _warm(_app: web.Application) -> None:
        asyncio.create_task(_refresh_cache())        # compute once in the background after the hub is listening
    app.on_startup.append(_warm)


@routes.post("/api/setup/install/{action_id}")
async def setup_install(request: web.Request) -> web.Response:
    """Run one of the safely-local install actions (setup_actions.ACTIONS) and
    report what happened. Never used for Node.js/Tailscale/anything
    system-level — those stay show-command-only issues, with no route here."""
    if RT.PACKAGED and request.match_info["action_id"] in ("install-whisper", "install-mcp", "install-tailscale", "install-yt-deps", "prepare-media"):
        from . import onboarding
        return await onboarding.legacy_install(request)
    action = setup_actions.ACTIONS.get(request.match_info["action_id"])
    if action is None:
        return web.json_response({"error": "unknown action"}, status=404)
    ok, log = await asyncio.get_event_loop().run_in_executor(None, action.run)
    _CACHE["at"] = 0.0                                  # something was just installed — re-probe on the next status call
    return web.json_response({"ok": ok, "log": log})

