"""Where the agent command-line tools are on this computer: claude (Claude Code), codex (Codex), opencode.

`shutil.which` only searches PATH, and on a real machine these tools are often not there:

* Claude Code that came with the Claude desktop app lives inside the app's support folder
  (macOS: ~/Library/Application Support/Claude/claude-code/<version>/<build>/claude.app/Contents/MacOS/claude;
  Windows: %APPDATA%\\Claude\\claude-code\\<version>\\...\\claude.exe).
* Codex that came with the ChatGPT desktop app lives inside the app
  (macOS: /Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex).
* A program started from Finder (Agent Hub.command) does not read the shell profile, so ~/.local/bin, Homebrew's bin and
  npm's global bin are often missing from PATH even when the tool works in a terminal.

`find(name)` checks PATH first, then these places, newest version first. Nothing is installed or copied; the Hub only runs
the program where it already is, with your own sign-in.
"""
from __future__ import annotations

import glob
import os
import shutil
import sys
import time
from pathlib import Path

_CACHE: dict = {}
_TTL = 30.0                       # seconds: a tool installed while the Hub runs is found within half a minute


def _newest(pattern: str) -> "str | None":
    hits = [p for p in glob.glob(pattern) if os.path.isfile(p) and os.access(p, os.X_OK)]
    if not hits:
        return None
    return max(hits, key=lambda p: os.path.getmtime(p))


def _candidates(name: str) -> "list[str]":
    home = Path.home()
    exe = name + (".exe" if os.name == "nt" else "")
    common = [home / ".local" / "bin" / exe, home / ".npm-global" / "bin" / exe, home / ".bun" / "bin" / exe,
              Path("/opt/homebrew/bin") / exe, Path("/usr/local/bin") / exe]
    out = [str(p) for p in common]
    if os.name == "nt":
        appdata, local = os.environ.get("APPDATA", ""), os.environ.get("LOCALAPPDATA", "")
        out += [os.path.join(appdata, "npm", name + ".cmd"), os.path.join(local, "Programs", name, exe)]
    if name == "claude":
        if sys.platform == "darwin":
            out.append(_newest(str(home / "Library/Application Support/Claude/claude-code/*/*/claude.app/Contents/MacOS/claude")) or "")
        elif os.name == "nt":
            out.append(_newest(os.path.join(os.environ.get("APPDATA", ""), "Claude", "claude-code", "*", "**", "claude.exe")) or "")
        out.append(str(home / ".claude" / "local" / "claude"))
    if name == "codex":
        if sys.platform == "darwin":
            for app in ("/Applications/ChatGPT.app", str(home / "Applications/ChatGPT.app"), "/Applications/Codex.app"):
                out.append(os.path.join(app, "Contents/Resources/codex-cli/bin/codex"))
        elif os.name == "nt":
            out.append(_newest(os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "*", "resources", "codex-cli", "bin", "codex.exe")) or "")
    return [p for p in out if p]


def find(name: str) -> "str | None":
    """The full path of a tool (claude, codex, opencode), or None. Cached for half a minute."""
    hit = _CACHE.get(name)
    if hit and time.time() - hit[1] < _TTL:
        return hit[0]
    path = shutil.which(name)
    if not path:
        path = next((p for p in _candidates(name) if os.path.isfile(p) and os.access(p, os.X_OK)), None)
    _CACHE[name] = (path, time.time())
    return path


def where(name: str) -> str:
    """Said plainly for a settings page: where it was found, or that it was not."""
    p = find(name)
    if not p:
        return "not found"
    if "Claude/claude-code" in p or "Claude\\claude-code" in p:
        return "inside the Claude desktop app"
    if "ChatGPT.app" in p or "Codex.app" in p:
        return "inside the ChatGPT desktop app"
    return p
