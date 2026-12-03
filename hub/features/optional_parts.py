"""Everything optional, in one list: what each part gives you, whether it is here, and the button that adds or fixes it.

Why this exists. Run from source (as on a Mac), the Hub used to assume the person had their own tools already, so a missing part did
nothing visible: Talk spoke with the browser's own voice, the R panel had no numpy, Media Vault had no yt-dlp, and nothing said so in
Settings. Every optional part is listed here instead, with its state, and Settings > Everything optional shows the list with an
INSTALL / DOWNLOAD / SIGN IN / OPEN button on every row that can be acted on. Nothing is installed or downloaded unless that button is pressed.

States: "ready", "missing" (can be added here), "partial" (some of it is here), "off" (here, switched off), "needs-you" (a step only the
person can take: a sign-in, a macOS permission), "not-here" (not built for this operating system yet; said plainly, never hidden).
"""
from __future__ import annotations

import asyncio
import importlib.util
import shutil
import sys
from pathlib import Path

from aiohttp import web

from .. import runtime as RT
from ..config import logger

routes = web.RouteTableDef()
MAC = sys.platform == "darwin"
WIN = sys.platform.startswith("win")
NEEDS = ("missing", "partial", "needs-you")


def _has(capability: str, modules: "list[str]") -> bool:
    """Can the Python that runs this part import these modules?"""
    py = RT.python_for(capability)
    if str(py) == sys.executable:
        try:
            return all(importlib.util.find_spec(m) is not None for m in modules)
        except (ImportError, ValueError):
            return False
    return RT.modules_ready(capability, modules)


def _row(id_, group, name, gives, state, detail="", action=None, link=None, size=""):
    return {"id": id_, "group": group, "name": name, "gives": gives, "state": state, "detail": detail,
            "action": action, "link": link, "size": size}


async def _ollama() -> dict:
    import aiohttp
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=2)) as s:
            async with s.get("http://127.0.0.1:11434/api/tags") as r:
                return {"up": True, "models": [m.get("name", "") for m in (await r.json()).get("models", [])]}
    except Exception:  # noqa: BLE001
        return {"up": False, "models": []}


def _ollama_installed() -> bool:
    if shutil.which("ollama"):
        return True
    if MAC:
        return Path("/Applications/Ollama.app").is_dir()
    import os
    return (Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Ollama" / "ollama.exe").is_file()


async def _talk(out: list) -> None:
    from . import voice as V
    from .setup_actions import kokoro_home
    neural = _has("speech", ["edge_tts"])
    out.append(_row("voice", "TALK", "Neural voices", "Smith, Viktor, Neo and the Doctor speak with Microsoft's natural voices. Without them your browser's own voice "
                    "speaks, which sounds flat and, with an agent's robotic layer on top, distorted.", "ready" if neural else "missing",
                    "Needs the internet while speaking; only the reply text is sent." if neural else "Not installed: the browser's own voice is speaking now.",
                    None if neural else {"id": "install-voice", "label": "INSTALL"}, size="about 1 MB"))
    whisper = _has("speech", ["faster_whisper"])
    model = V._cached_model_name() if whisper else None
    out.append(_row("hearing", "TALK", "Hearing you (Whisper)", "Speech recognition on this computer: what you say becomes text here, not in the browser's cloud service.",
                    "ready" if model else ("partial" if whisper else "missing"),
                    f"Model in use: {model}." if model else ("Installed; no model yet. tiny is fastest, small is most accurate." if whisper else
                                                              "Not installed: the browser's own speech recognition is used, where the browser has one."),
                    None if model else {"id": "speech-model-base", "label": "DOWNLOAD BASE", "more": [{"id": "speech-model-tiny", "label": "TINY"},
                                                                                                    {"id": "speech-model-small", "label": "SMALL"}]},
                    size="about 60 MB, plus the model: tiny 75 MB, base 145 MB, small 480 MB"))
    try:
        from . import kokoro_tts as KT
        kv = KT.voices()
    except Exception:  # noqa: BLE001
        kv = []
    ok_py = sys.version_info < (3, 13)
    out.append(_row("kokoro", "TALK", "Kokoro, the on-computer voice", "A natural voice with no internet. The quick conversation lane uses it for Smith (k:am_onyx); "
                    "without it that lane falls back to a Microsoft voice.", "ready" if kv else "missing",
                    (f"{len(kv)} voices here." if kv else ("Not installed. It goes into the Hub's own folder (models/huggingface)." if ok_py else
                                                            f"Needs Python 3.10 to 3.12; this Hub runs {sys.version_info.major}.{sys.version_info.minor}.")),
                    None if kv else {"id": "install-kokoro", "label": "INSTALL"}, size="PyTorch about 300 MB to 1 GB, model about 330 MB"))


async def _pc(out: list) -> None:
    vision = _has("vision", ["numpy", "PIL"])
    out.append(_row("learning", "PC CONTROL & LEARNING", "Learning and screen tools", "The R panel's learners (yard, Hub learner, scores), screen pictures, and recorded routines "
                    "that find what they clicked.", "ready" if vision else "missing", "" if vision else "Not installed: the R panel cannot train or score.",
                    None if vision else {"id": "install-vision", "label": "INSTALL"}, size="numpy and Pillow, about 40 MB"))
    try:
        from . import mcp as MCP
        cfg = MCP._read().get("mcp", {})
    except Exception:  # noqa: BLE001
        cfg = {}
    if MAC:
        pk = _has("mcp", ["mcp", "AppKit", "Quartz", "ApplicationServices"])
        on = bool((cfg.get("mac") or {}).get("enabled"))
        out.append(_row("pc", "PC CONTROL & LEARNING", "PC control for this Mac", "The Hub opens apps, reads their windows, clicks and types when you ask (the same tools as on Windows).",
                        "ready" if pk and on else ("off" if pk else "missing"),
                        "Installed and on." if pk and on else ("Installed, switched off: turn it on with the PC button." if pk else "Not installed."),
                        None if pk else {"id": "install-mcp", "label": "INSTALL"}, size="about 20 MB"))
        names = (("accessibility", "Accessibility"), ("screen", "Screen Recording"), ("input", "Input Monitoring"))
        try:
            from . import pc_permissions as PP
            st = PP.status()
        except Exception:  # noqa: BLE001
            st = {}
        missing = [n for k, n in names if st.get(k) is False]
        unknown = [n for k, n in names if st.get(k) is None]
        out.append(_row("perms", "PC CONTROL & LEARNING", "macOS permissions for Terminal", "Without them PC control cannot see windows, take pictures or watch a recording.",
                        "ready" if not missing and not unknown else "needs-you",
                        ("Not allowed yet: " + ", ".join(missing) + ". " if missing else "") + ("Not known until PC control is installed: " + ", ".join(unknown) + ". " if unknown else "")
                        + ("" if not missing and not unknown else "System Settings > Privacy & Security > each of these > Terminal on."),
                        link={"href": "/setup#pc", "label": "PC CONTROL SETTINGS"}))
    else:
        on = bool((cfg.get("windows") or {}).get("enabled"))
        out.append(_row("pc", "PC CONTROL & LEARNING", "PC control (Windows MCP)", "The Hub opens apps, reads their windows, clicks and types when you ask.",
                        "ready" if on else "off", "On." if on else "Off: turn it on with the PC button (INSTALL if it is not here yet).",
                        None if on else {"id": "install-mcp", "label": "INSTALL"}))
    try:
        from .. import hand_tracking as HT
        hs = HT.status()
        out.append(_row("hands", "PC CONTROL & LEARNING", "Hand tracking", "Control the board with your hands through the camera (runs in the browser).",
                        "ready" if hs.get("ready") else "missing", "" if hs.get("ready") else "Not downloaded.",
                        None if hs.get("ready") else {"post": "/api/hands/install", "label": "DOWNLOAD"}, size=f"about {hs.get('download_mb_approx', 18)} MB"))
    except Exception as exc:  # noqa: BLE001
        logger.info("optional parts: hand tracking status: %s", exc)


async def _models(out: list) -> None:
    from . import binning as BIN, missions as M, support as SUP
    from .chat_engine import signed_in
    ol = await _ollama()
    inst = _ollama_installed()
    out.append(_row("ollama", "MODELS & AGENTS", "Ollama (models on this computer)", "Runs the tev router, a free chat model and the optional picture checker here.",
                    "ready" if ol["up"] else ("off" if inst else "missing"),
                    (f"Running, {len(ol['models'])} model(s): " + (", ".join(ol["models"][:6]) or "none yet")) if ol["up"] else
                    ("Installed, not running: the Hub starts it when a model is needed." if inst else "Not installed. It is a separate app."),
                    link=None if inst else {"href": "https://ollama.com/download", "label": "GET OLLAMA", "external": True}))
    tev = BIN.settings()["local"]["model"]
    have = lambda prefixes: [m for m in ol["models"] if m.split(":")[0].startswith(prefixes)]   # noqa: E731
    have_tev = bool(have((tev.split(":")[0],)))
    out.append(_row("tev", "MODELS & AGENTS", f"tev, the request router ({tev})", "Decides what kind of request a sentence is when the rules are unsure.",
                    "ready" if have_tev else "missing", "" if have_tev else "Not downloaded: unsure requests keep the rules' guess.",
                    None if have_tev else {"pull": tev, "label": "DOWNLOAD"}, size="about 2.5 GB"))
    chat = have(("gemma", "llama", "qwen3", "qwen2.5:", "mistral", "phi"))
    out.append(_row("chat", "MODELS & AGENTS", "A chat model on this computer", "Talk and the agents can answer with no account and no internet.",
                    "ready" if chat else "missing", ("Here: " + ", ".join(chat[:4])) if chat else "None yet.",
                    None if chat else {"pull": BIN.CHAT_SUGGESTIONS[0], "label": "DOWNLOAD " + BIN.CHAT_SUGGESTIONS[0].upper(),
                                       "more": [{"pull": m, "label": m.upper()} for m in BIN.CHAT_SUGGESTIONS[1:]]}, size="several GB"))
    vis = have(("qwen2.5vl", "llava", "moondream", "gemma3", "llama3.2-vision", "minicpm-v", "bakllava"))
    out.append(_row("visionmodel", "MODELS & AGENTS", "Picture checker (a vision model)", "Optional: after a PC task it looks at the after picture and says whether it worked "
                    "(one more piece of evidence; switch it on in the R panel, KNOBS > Task confidence).", "ready" if vis else "missing",
                    ("Here: " + ", ".join(vis[:3])) if vis else "None yet.",
                    None if vis else {"pull": BIN.VISION_SUGGESTIONS[0], "label": "DOWNLOAD MOONDREAM", "more": [{"pull": BIN.VISION_SUGGESTIONS[1], "label": "QWEN2.5VL 3B"}]},
                    size="moondream about 1.7 GB, qwen2.5vl:3b about 3.2 GB"))
    for rt, nm, gives in (("opencode", "OpenCode", "Missions and agents on any model (local, free cloud or a key)."),
                          ("claude-code", "Claude Code", "Missions, chat and the Doctor on your Claude sign-in."),
                          ("codex", "Codex", "Missions and chat on your ChatGPT sign-in.")):
        here = M.runtime_installed(rt)
        si = None if rt == "opencode" or not here else await asyncio.to_thread(signed_in, rt)
        state = "ready" if here and si is not False else ("needs-you" if here else "missing")
        detail = ("Installed." if rt == "opencode" else ("Signed in." if si else "Installed, signed out.")) if here else (
            "Not installed. INSTALL puts it inside the Hub's folder." if rt == "opencode" else
            "Not installed. It comes with the " + ("Claude" if rt == "claude-code" else "ChatGPT") + " desktop app.")
        out.append(_row(rt, "MODELS & AGENTS", nm, gives, state, detail, {"id": "install-opencode", "label": "INSTALL"} if rt == "opencode" and not here else None,
                        link={"href": "/setup#models", "label": "SIGN IN" if state == "needs-you" else "MODELS & AGENTS"} if state != "ready" else None))
    can = [r for r in SUP.RUNTIMES if M.runtime_installed(r) and not (r == "claude-code" and SUP.claude_health().get("ok") is False)]
    out.append(_row("doctor", "MODELS & AGENTS", "The Doctor", "Finds what is wrong with the Hub and proposes a fix you APPLY or DISCARD.",
                    "ready" if can else "needs-you", ("Can run on: " + ", ".join(can) + ".") if can else "No engine it can run on: sign in to Claude Code or Codex, or install OpenCode.",
                    link={"href": "/support", "label": "OPEN THE DOCTOR"}))


async def _media(out: list) -> None:
    yt = _has("media", ["yt_dlp"])
    ff = _has("media", ["imageio_ffmpeg"]) or bool(shutil.which("ffmpeg"))
    out.append(_row("media", "MEDIA & DEVICES", "Media Vault and YouTube", "Download and upload videos; ffmpeg for audio and video work.",
                    "ready" if yt and ff else ("partial" if yt or ff else "missing"), f"yt-dlp {'here' if yt else 'missing'}, ffmpeg {'here' if ff else 'missing'}.",
                    None if yt and ff else {"id": "prepare-media", "label": "INSTALL"}, size="about 80 MB"))
    if WIN:
        out.append(_row("phonevideo", "MEDIA & DEVICES", "Video of a window on your phone", "Watch a mirrored window as video, with sound.", "ready" if ff else "missing",
                        "" if ff else "Needs ffmpeg (Media Vault INSTALL).", None if ff else {"id": "prepare-media", "label": "INSTALL"}))
    else:
        out.append(_row("phonevideo", "MEDIA & DEVICES", "Video of a window on your phone", "Watch a mirrored window as video, with sound.", "not-here",
                        "Built for Windows only so far. On a Mac the mirror sends pictures, not video (video needs ScreenCaptureKit; it is on the plan)."))
    try:
        from . import onboarding as OB
        ts = OB._tailscale()
        con = bool(ts) and await asyncio.to_thread(OB.connected)
    except Exception:  # noqa: BLE001
        ts, con = None, False
    out.append(_row("tailscale", "MEDIA & DEVICES", "Tailscale (your phone and other devices)", "Reach the Hub privately from your phone and other computers.",
                    "ready" if con else ("needs-you" if ts else "missing"),
                    "Connected." if con else ("Installed, not signed in: open Tailscale and sign in." if ts else "Not installed. It is a separate app."),
                    {"id": "install-tailscale", "label": "INSTALL"} if (WIN and not ts) else None,
                    link=None if ts or WIN else {"href": "https://tailscale.com/download/mac", "label": "GET TAILSCALE", "external": True}))


async def rows() -> "list[dict]":
    out: "list[dict]" = []
    for part in (_talk, _pc, _models, _media):
        try:
            await part(out)
        except Exception as exc:  # noqa: BLE001 - one broken check must not hide the rest; it is shown as its own row
            logger.warning("optional parts: %s failed: %s", part.__name__, exc)
            out.append(_row("error-" + part.__name__, "CHECKS", "A check could not run", "", "needs-you", f"{part.__name__[1:]}: {str(exc)[:200]}"))
    return out


@routes.get("/api/optional-parts")
async def api_rows(request: web.Request) -> web.Response:
    rs = await rows()
    return web.json_response({"rows": rs, "missing": sum(1 for r in rs if r["state"] in NEEDS), "platform": "mac" if MAC else ("windows" if WIN else "linux")})
