"""Locations ("pointers"): every folder and tool the hub reads or writes, in one place, editable from the UI (/setup).

Precedence for each key: hub/locations.json (what the user saved) > this machine's pre-existing layout (only while it really exists on disk,
so an upgrade changes nothing) > a default INSIDE THE HUB'S OWN FOLDER (BASE below). The hub never picks a place outside its own folder by itself;
a location you choose outside it is allowed but raises a warning everywhere it is shown. Nothing here imports the rest of the hub, so config.py, projects.py,
opencode.py and agent_knowledge can all read it at import time.

Project folders are a LIST of sources, each either
  {"kind": "project",    "path": ...}   one project (the folder itself)
  {"kind": "collection", "path": ...}   every sub-folder is a project (a "category" in the graph)
with optional "readonly", "slug"/"name" (project) and "collapsed" {folder: {slug, name}} (collection: shown as ONE node).
"""
from __future__ import annotations

import json
import os
from urllib.parse import quote
import shutil
import sys
import tempfile
from pathlib import Path

from .runtime import ASSETS, PACKAGED, STATE, python_for

FILE = STATE / "locations.json"          # per machine, gitignored (repo hub/ from source)
HOME = Path(os.environ.get("USERPROFILE") or Path.home())


def _default_base() -> Path:
    """Where the hub keeps what it creates (mission working copies, downloads, inbox, outputs, new projects): always inside the hub's own folder.

    From source: <hub folder>/data (gitignored). Packaged: next to the state folder, <app data>/AgentHub/data. A hub started with its own state
    folder (tests, a second copy) keeps it under that state folder, so nothing it makes can land anywhere else. Earlier versions (22 Sep to 5 Nov 2026)
    picked the drive with the most free space and made a folder called AgentHub at its root; `python -m hub.migrate_data` moves that folder in.
    """
    if os.environ.get("AGENTHUB_STATE_DIR"):
        return Path(os.environ["AGENTHUB_STATE_DIR"]) / "data"
    if PACKAGED:
        return STATE.parent / "data"
    return ASSETS / "data"


# The installer sets AGENTHUB_WORK_ROOT to the data folder the user chose; that choice is explicit, so it counts as inside.
BASE = Path(os.environ.get("AGENTHUB_WORK_ROOT") or _default_base())

# Locations the hub WRITES to. Reading a project from another folder is normal (missions work on copies of it), writing there is not.
WRITE_KEYS = ("work_dir", "opencode_home", "dl_audio", "dl_video", "inbox", "outputs")


def inside_hub(path) -> bool:
    """True when `path` is under the hub's own folder: the data folder, the program folder or the state folder."""
    try:
        p = Path(path).resolve()
    except (OSError, ValueError):
        return False
    for root in (BASE, ASSETS, STATE):
        try:
            p.relative_to(Path(root).resolve())
            return True
        except (ValueError, OSError):
            continue
    return False


def outside_hub() -> list[dict]:
    """The write locations that are set to somewhere outside the hub's own folder, with where each value came from. Empty is the goal."""
    out = []
    for key in WRITE_KEYS:
        v = str(get(key) or "").strip()
        if v and not inside_hub(v):
            out.append({"key": key, "label": _BY_KEY[key]["label"], "path": v, "source": source(key)})
    return out


OUTSIDE_MSG = "outside the Agent Hub folder: the hub will write files here. Keep it inside the hub's data folder unless you mean it"


# key, label, group, kind (folder | file | sources | share), required, needs-restart, purpose
REGISTRY = [
    dict(key="project_sources", label="Project folders", group="PROJECTS", kind="sources", required=True, restart=False,
         purpose="Folders holding your git projects. Missions work on copies of these."),
    dict(key="work_dir", label="Missions work folder", group="MISSIONS", kind="folder", required=True, restart=True,
         purpose="Private working copies. APPLY merges into your project; DISCARD deletes the copy."),
    dict(key="opencode_home", label="OpenCode install folder", group="MISSIONS", kind="folder", required=False, restart=True,
         purpose="Where OpenCode is installed when you install it from the Hub (optional: Claude Code or Codex can run missions instead), and where PC control is registered (opencode.json)."),
    dict(key="wiki_root", label="Second brain", group="PROJECTS", kind="folder", required=False, restart=True,
         purpose="Optional notes about your projects, read for context and never written to."),
    dict(key="dl_audio", label="YouTube audio downloads", group="FILES", kind="folder", required=False, restart=True,
         purpose="Where audio downloads are saved."),
    dict(key="dl_video", label="YouTube video downloads", group="FILES", kind="folder", required=False, restart=True,
         purpose="Where video downloads are saved."),
    dict(key="dl_cookies", label="YouTube cookies file", group="FILES", kind="file", required=False, restart=True,
         purpose="Optional cookies.txt for signed-in downloads. Empty = read Firefox cookies."),
    dict(key="inbox", label="Phone inbox (Taildrop)", group="FILES", kind="folder", required=False, restart=True,
         purpose="Files you send from your phone land here."),
    dict(key="outputs", label="Finished videos (for upload)", group="FILES", kind="folder", required=False, restart=True,
         purpose="Where the clipper writes finished videos; the YouTube uploader picks them from here."),
    dict(key="file_root", label="File Browser root", group="FILES", kind="folder", required=False, restart=True,
         purpose="The top of what File Browser can see."),
    dict(key="smb_share", label="Shared drive", group="FILES", kind="share", required=False, restart=False,
         purpose="Optional shared drive (\\\\server\\share or smb://server/share), shown as a button on the File Browser card."),
    dict(key="tailscale_exe", label="Tailscale program", group="TOOLS", kind="file", required=False, restart=True,
         purpose="Used for the phone inbox. Found automatically on PATH when possible."),
    dict(key="yt_python", label="Python that has yt-dlp", group="TOOLS", kind="file", required=False, restart=True,
         purpose="The Python interpreter used for YouTube downloads."),
]
_BY_KEY = {r["key"]: r for r in REGISTRY}

# ── this machine's layout from before this module existed (migration aid only; ignored once saved, or when the folder is gone) ─────────
# The real values live in hub/local_settings.py, which is GITIGNORED — one machine's
# disk layout must never ship in the repo, and a clone must not inherit someone else's
# folders as its defaults. Absent or empty ⇒ no migration, _default() applies.
# See local_settings.example.py for LEGACY_PATHS / LEGACY_SOURCES.
def _legacy_settings() -> tuple[dict, list]:
    if os.environ.get("AGENTHUB_NO_LEGACY"):      # test hubs: never fall back to this machine's real OpenCode folder, work folder or projects
        return {}, []
    try:
        from . import local_settings as ls
    except Exception:
        return {}, []
    paths = getattr(ls, "LEGACY_PATHS", None)
    srcs = getattr(ls, "LEGACY_SOURCES", None)
    return (paths if isinstance(paths, dict) else {}, srcs if isinstance(srcs, list) else [])


def _legacy_sources() -> list[dict]:
    return [s for s in _legacy_settings()[1]
            if isinstance(s, dict) and s.get("path") and Path(s["path"]).is_dir()]


def _default(key: str):
    return {"project_sources": [], "opencode_home": str(BASE / "opencode"), "work_dir": str(BASE / "work"), "wiki_root": "",
            "dl_audio": str(BASE / "downloads" / "audio"), "dl_video": str(BASE / "downloads" / "video"),
            "dl_cookies": "", "inbox": str(BASE / "inbox"), "outputs": str(BASE / "outputs"),
            "tailscale_exe": shutil.which("tailscale") or r"C:\Program Files\Tailscale\tailscale.exe",
            "yt_python": str(python_for("media")), "file_root": str(HOME), "smb_share": ""}[key]


# ── storage ───────────────────────────────────────────────────────────────────────────────────────────────────────────
_CACHE: dict = {"stamp": None, "data": {}}


def saved() -> dict:
    try:
        st = FILE.stat()
        stamp = (st.st_mtime_ns, st.st_size)
    except OSError:
        return {}
    if _CACHE["stamp"] != stamp:
        try:
            _CACHE["data"] = json.loads(FILE.read_text(encoding="utf-8"))
        except Exception:
            _CACHE["data"] = {}
        _CACHE["stamp"] = stamp
    return _CACHE["data"]


def configured() -> bool:
    return FILE.is_file()


def _legacy(key: str):
    if key == "project_sources":
        return _legacy_sources() or None
    p = _legacy_settings()[0].get(key)
    return p if p and Path(p).exists() else None


def source(key: str) -> str:
    """saved | legacy | default — where the current value comes from."""
    if key in saved():
        return "saved"
    return "legacy" if _legacy(key) else "default"


def get(key: str):
    d = saved()
    if key in d:
        return d[key]
    lg = _legacy(key)
    return lg if lg is not None else _default(key)


def sources() -> list[dict]:
    v = get("project_sources")
    return [x for x in v if isinstance(x, dict) and x.get("path")] if isinstance(v, list) else []


def new_project_parent() -> Path:
    """Where a brand-new project (created from a mission or an ingest) is made: the collection flagged for it, else the first collection."""
    cols = [s for s in sources() if s.get("kind") == "collection" and not s.get("readonly")]
    flagged = [s for s in cols if s.get("new_projects_here")]
    pick = (flagged or cols or [None])[0]
    return Path(pick["path"]) if pick else BASE / "projects"


def apply_to_config(g: dict) -> None:
    """config.py calls this last: a location the user saved wins over env vars and local_settings.py."""
    d = saved()
    m = {"inbox": ("TAILDROP_DIR", Path), "outputs": ("MC_OUTPUT_DIR", Path), "dl_audio": ("YT_DL_AUDIO_DIR", str), "dl_video": ("YT_DL_VIDEO_DIR", str),
         "dl_cookies": ("YT_DL_COOKIES", str), "tailscale_exe": ("TAILSCALE_EXE", str), "yt_python": ("YT_DL_PYTHON", str)}
    for key, (name, cast) in m.items():
        if key in d and str(d[key]).strip():
            g[name] = cast(d[key])


# ── validation ────────────────────────────────────────────────────────────────────────────────────────────────────────
# File Browser is read-only and exists to browse a whole drive, so a drive root
# is the point there, not a mistake. Everywhere else it means "the hub may write
# anywhere on this disk", which is what this rule is for.
_DRIVE_ROOT_OK = {"file_root"}


def _forbidden(p: Path, key: str = "") -> str:
    if p.parent == p and key not in _DRIVE_ROOT_OK:
        return "a drive root is too broad, pick a folder inside it"
    win = os.environ.get("SystemRoot")
    if win and (p == Path(win) or Path(win) in p.parents):
        return "not inside the Windows folder"
    return ""


def _count_git(p: Path, limit: int = 400) -> tuple[int, int]:
    dirs = repos = 0
    try:
        for i, c in enumerate(p.iterdir()):
            if i >= limit:
                break
            if c.is_dir() and not c.name.startswith("."):
                dirs += 1
                repos += int((c / ".git").exists())
    except OSError:
        pass
    return dirs, repos


def _validate_path_inner(key: str, value: str, meta: dict) -> dict:
    v = (value or "").strip()
    if not v:
        return {"level": "error" if meta["required"] else "ok", "msg": "required" if meta["required"] else "off (not set)"}
    if meta["kind"] == "file":
        if Path(v).is_file() or shutil.which(v):
            return {"level": "ok", "msg": "found"}
        return {"level": "warn", "msg": "not found"}
    p = Path(v)
    if not p.is_absolute():
        return {"level": "error", "msg": "use a full path (like C:\\Users\\you\\Projects)"}
    bad = _forbidden(p, key)
    if bad:
        return {"level": "error", "msg": bad}
    if p.is_file():
        return {"level": "error", "msg": "this is a file, not a folder"}
    if not p.exists():
        return {"level": "warn", "msg": "missing: it is created when you save", "create": True}
    if key in ("work_dir", "dl_audio", "dl_video", "inbox", "opencode_home") and not os.access(p, os.W_OK):
        return {"level": "error", "msg": "not writable"}
    try:
        free = shutil.disk_usage(p).free / 2**30
        return {"level": "ok", "msg": f"ok · {free:.0f} GB free"}
    except OSError:
        return {"level": "ok", "msg": "ok"}


def _validate_path(key: str, value: str, meta: dict) -> dict:
    r = _validate_path_inner(key, value, meta)
    v = (value or "").strip()
    if key in WRITE_KEYS and v and meta["kind"] == "folder" and r["level"] != "error" and not inside_hub(v):
        return {**r, "level": "warn", "msg": OUTSIDE_MSG + (" · " + r["msg"] if r.get("msg") else ""), "outside": True}
    return r


def validate_source(s: dict) -> dict:
    p = Path(str(s.get("path", "")).strip())
    if s.get("kind") not in ("project", "collection"):
        return {"level": "error", "msg": "kind must be project or collection"}
    if not str(p) or not p.is_absolute():
        return {"level": "error", "msg": "use a full path"}
    bad = _forbidden(p)
    if bad:
        return {"level": "error", "msg": bad}
    if not p.is_dir():
        return {"level": "warn", "msg": "folder not found"}
    if s["kind"] == "collection":
        dirs, repos = _count_git(p)
        return {"level": "ok" if dirs else "warn", "msg": f"{dirs} folders, {repos} git repos" if dirs else "empty: nothing to list yet"}
    return {"level": "ok" if (p / ".git").exists() else "warn", "msg": "git repo" if (p / ".git").exists() else "not a git repo (missions need one)"}


def share_href(value: str) -> str:
    """A shared drive as the link a browser opens: \\\\server\\share\\dir (Windows) or smb://server/share/dir (Mac) become
    smb://server/share/dir. "" when it is neither."""
    v = str(value or "").strip()
    if v.lower().startswith("smb://"):
        parts = [x for x in v[6:].split("/") if x]
    elif v.startswith("\\\\"):
        parts = [x for x in v[2:].split("\\") if x]
    else:
        return ""
    if len(parts) < 2 or any(x in (".", "..") or any(c in x for c in '\r\n"<>|?*') for x in parts):
        return ""
    return "smb://" + "/".join(quote(x) for x in parts)          # a space in a share name is %20 in the link


def validate(key: str, value) -> dict:
    meta = _BY_KEY.get(key)
    if not meta:
        return {"level": "error", "msg": "unknown location"}
    if meta["kind"] == "share":
        v = str(value or "").strip()
        ok = not v or bool(share_href(v))
        return {"level": "ok" if ok else "error",
                "msg": "optional shared drive" if ok else "use \\\\server\\share (Windows) or smb://server/share (Mac)"}
    if meta["kind"] == "sources":
        if not isinstance(value, list) or (meta["required"] and not value):
            return {"level": "warn" if isinstance(value, list) else "error", "msg": "add at least one project folder"}
        worst = [validate_source(x) for x in value if isinstance(x, dict)]
        bad = [w for w in worst if w["level"] == "error"]
        return {"level": "error" if bad else "ok", "msg": bad[0]["msg"] if bad else f"{len(value)} source(s)"}
    return _validate_path(key, str(value or ""), meta)


def save(values: dict) -> dict:
    """Validate and store. Returns {key: message} for rejected keys; on any error NOTHING is written. Missing folders that were
    saved are created (folders only, never files)."""
    errors = {}
    clean: dict = {}
    for key, val in values.items():
        meta = _BY_KEY.get(key)
        if not meta:
            errors[key] = "unknown location"
            continue
        if meta["kind"] == "sources":
            val = [{k: v for k, v in x.items() if k in ("kind", "path", "readonly", "slug", "name", "collapsed", "new_projects_here", "category")}
                   for x in (val or []) if isinstance(x, dict)]
        else:
            val = str(val or "").strip()
        r = validate(key, val)
        if r["level"] == "error":
            errors[key] = r["msg"]
        clean[key] = val
    if errors:
        return errors
    for key, val in clean.items():
        if _BY_KEY[key]["kind"] == "folder" and val:
            try:
                Path(val).mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                errors[key] = f"could not create: {exc}"
    if errors:
        return errors
    merged = dict(saved())
    merged.update(clean)
    FILE.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(FILE.parent), suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(merged, f, indent=2, ensure_ascii=False)
    os.replace(tmp, FILE)
    _CACHE["stamp"] = None
    return {}


def recent_downloads() -> list[str]:
    v = saved().get("recent_downloads")
    return [x for x in v if isinstance(x, str)] if isinstance(v, list) else []


def suggest_sources() -> list[dict]:
    """Folders under the usual places that already hold several git repos, with counts."""
    cands = [HOME, HOME / "Documents", HOME / "Documents" / "GitHub", HOME / "source" / "repos", HOME / "Projects", HOME / "dev", HOME / "code", HOME / "repos"]
    for d in "DEFGHN":
        cands += [Path(f"{d}:\\Code"), Path(f"{d}:\\Projects"), Path(f"{d}:\\dev")]
    seen, out = set(), []
    for c in cands:
        try:
            if str(c) in seen or not c.is_dir():
                continue
        except OSError:
            continue
        seen.add(str(c))
        dirs, repos = _count_git(c, 200)
        if repos:
            out.append({"path": str(c), "kind": "collection", "dirs": dirs, "repos": repos})
    return out


