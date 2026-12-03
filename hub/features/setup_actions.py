"""Safely-local, reversible install actions for the fresh-install setup banner.

Companion to setup_check.py's detection: a small, deliberately short list of
issues the hub is willing to fix *itself* on a click — a local 
pm install`
under OPENCODE_ROOT, a `pip install` into an interpreter already on this
machine. Nothing here touches system state (no services, no elevated
installers, no writing outside this repo / an existing interpreter's
site-packages) — Node.js and Tailscale stay show-command-only issues in
setup_check.py, never auto-run.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .opencode import OPENCODE_EXE, OPENCODE_ROOT

HERE = Path(__file__).resolve().parent.parent.parent  # Agent Hub/
_YT_REQ_FILE = HERE / "requirements-youtube.txt"


def _read_yt_deps() -> list[str]:
    """requirements-youtube.txt is the single source of truth for what
    install-yt-deps runs — read it fresh rather than hand-duplicating the
    list here, so the two can never drift apart."""
    try:
        return [ln.strip() for ln in _YT_REQ_FILE.read_text(encoding="utf-8").splitlines()
                if ln.strip() and not ln.strip().startswith("#")]
    except OSError:
        return ["yt-dlp", "mutagen", "google-api-python-client",
                 "google-auth-oauthlib", "google-auth-httplib2"]


def _run(cmd: list[str], cwd: str | Path | None = None, timeout: float = 180) -> tuple[bool, str]:
    try:
        r = subprocess.run(cmd, cwd=str(cwd) if cwd else None, capture_output=True,
                            text=True, timeout=timeout)
        log = (r.stdout or "") + (r.stderr or "")
        return r.returncode == 0, log[-4000:]
    except Exception as exc:
        return False, str(exc)


def yt_python_target() -> str:
    """Which interpreter YT deps should install into: the configured
    YT_DL_PYTHON if it actually resolves to something on this machine,
    else the Hub's own interpreter (the common case on a fresh install,
    where the default "python3.11" name resolves to nothing)."""
    from ..runtime import PACKAGED, python_for
    if PACKAGED:
        return str(python_for("media"))
    from ..config import YT_DL_PYTHON
    if Path(YT_DL_PYTHON).is_file():
        return YT_DL_PYTHON
    return shutil.which(YT_DL_PYTHON) or sys.executable


def _download_opencode() -> tuple[bool, str]:
    """No Node.js: fetch OpenCode's own single-file build for this computer from its GitHub release, into OPENCODE_ROOT/bin
    (inside the Hub's folder). Nothing is installed system-wide."""
    import io, json as _json, platform, tarfile, urllib.request, zipfile
    osname = {"win32": "windows", "darwin": "darwin"}.get(sys.platform, "linux")
    m = platform.machine().lower()
    arch = "arm64" if m in ("arm64", "aarch64") else "x64"
    try:
        req = urllib.request.Request("https://api.github.com/repos/sst/opencode/releases/latest",
                                     headers={"Accept": "application/vnd.github+json", "User-Agent": "agent-hub"})
        rel = _json.loads(urllib.request.urlopen(req, timeout=30).read())
        assets = [a for a in rel.get("assets", []) if osname in a["name"] and arch in a["name"]
                  and a["name"].endswith((".zip", ".tar.gz"))]
        assets.sort(key=lambda a: ("baseline" in a["name"], "musl" in a["name"]))      # the plain build first
        if not assets:
            return False, f"OpenCode's latest release has no build for {osname}-{arch}. Install Node.js and retry, or install OpenCode yourself."
        a = assets[0]
        blob = urllib.request.urlopen(urllib.request.Request(a["browser_download_url"], headers={"User-Agent": "agent-hub"}), timeout=300).read()
        want = "opencode.exe" if osname == "windows" else "opencode"
        bindir = OPENCODE_ROOT / "bin"
        bindir.mkdir(parents=True, exist_ok=True)
        target = bindir / want
        if a["name"].endswith(".zip"):
            with zipfile.ZipFile(io.BytesIO(blob)) as z:
                name = next(n for n in z.namelist() if n.rsplit("/", 1)[-1] == want)
                target.write_bytes(z.read(name))
        else:
            with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as t:
                member = next(x for x in t.getmembers() if x.isfile() and x.name.rsplit("/", 1)[-1] == want)
                target.write_bytes(t.extractfile(member).read())
        if osname != "windows":
            target.chmod(0o755)
        return True, f"OpenCode {rel.get('tag_name', '')} ({a['name']}) saved to {target}. Restart the Hub (the restart button) to use it."
    except StopIteration:
        return False, "The OpenCode download did not contain the program file."
    except Exception as exc:  # noqa: BLE001 - shown in the banner
        return False, f"Could not download OpenCode: {exc}"


def _install_opencode() -> tuple[bool, str]:
    """OpenCode inside the Hub's own folder (OPENCODE_ROOT): through npm when Node.js is here, otherwise its single-file build."""
    npm = shutil.which("npm")
    if not npm:
        return _download_opencode()
    OPENCODE_ROOT.mkdir(parents=True, exist_ok=True)
    pkg = OPENCODE_ROOT / "package.json"
    if not pkg.is_file():
        pkg.write_text('{"name": "opencode-root", "private": true}\n', encoding="utf-8")
    ok, log = _run([npm, "install", "opencode-ai"], cwd=OPENCODE_ROOT)
    if ok and sys.platform != "win32":
        link = OPENCODE_ROOT / "node_modules" / ".bin" / "opencode"
        if link.exists():
            (OPENCODE_ROOT / "bin").mkdir(exist_ok=True)
            target = OPENCODE_ROOT / "bin" / "opencode"
            if not target.exists():
                target.symlink_to(link.resolve())
    if ok and not Path(OPENCODE_EXE).is_file():
        log += "\n\nInstalled. Restart the Hub (the restart button) so it picks OpenCode up."
    return ok, log


def _update_opencode() -> tuple[bool, str]:
    """OpenCode Zen's free tier now returns 426 to clients older than 1.18.0 — a server-side
    change that silently broke every free-model mission on 1.17.x."""
    npm = shutil.which("npm")
    if not npm or not (OPENCODE_ROOT / "node_modules").is_dir():
        return _download_opencode()                  # the single-file build is updated by fetching the latest again
    ok, log = _run([npm, "install", "opencode-ai@latest"], cwd=OPENCODE_ROOT, timeout=300)
    return ok, log


def _install_yt_deps() -> tuple[bool, str]:
    target = yt_python_target()
    ok, log = _run([target, "-m", "pip", "install", *_read_yt_deps()], timeout=300)
    return ok, f"installed into: {target}\n\n{log}"



def _run_winget(package: str) -> tuple[bool, str]:
    winget = shutil.which("winget")
    if not winget:
        return False, "Windows App Installer (winget) is not available. Install it from Microsoft Store, then retry."
    return _run([winget, "install", "--id", package, "--exact", "--accept-package-agreements", "--accept-source-agreements"], timeout=600)


def _install_tailscale() -> tuple[bool, str]:
    return _run_winget("Tailscale.Tailscale")


def _install_python() -> tuple[bool, str]:
    if sys.platform == "win32":
        return _run_winget("Python.Python.3.13")
    # macOS / Linux: no winget. Homebrew installs without a password prompt; without it, point at python.org.
    brew = shutil.which("brew") or next((p for p in ("/opt/homebrew/bin/brew", "/usr/local/bin/brew") if Path(p).is_file()), None)
    if brew:
        return _run([brew, "install", "python@3.13"], timeout=900)
    return False, ("Homebrew is not installed, so the Hub cannot install Python by itself here. "
                   "Download the macOS installer from https://www.python.org/downloads/macos/ , run it, then retry. "
                   f"(The Hub itself is running on {sys.executable}.)")


# faster-whisper 1.2 passes av.open(metadata_errors=...), which PyAV 17 and later removed: without this pin speech recognition fails on the first sentence
WHISPER_AV = "av>=11,<17"


def _pip_optional(packages: list[str]) -> tuple[bool, str]:
    """Install into the Python the Hub is running on, so the Hub can import what it installs.
    `py` / `python` on PATH can be a different interpreter, and on macOS neither name exists by default."""
    py = sys.executable or shutil.which("py") or shutil.which("python3") or shutil.which("python")
    if not py:
        return False, "Python is required first. Use Install Python, then retry."
    ok, log = _run([py, "-m", "pip", "install", *packages], timeout=900)
    return ok, f"installed into: {py}\n\n{log}"


def _install_whisper() -> tuple[bool, str]:
    from ..runtime import PACKAGED, install
    if PACKAGED:
        return install("speech", ["faster-whisper", WHISPER_AV, "edge-tts"])
    return _pip_optional(["faster-whisper", WHISPER_AV, "edge-tts"])


def _install_vision() -> tuple[bool, str]:
    """The learning and screen tools: numpy (the R panel's learners, picture matching) and Pillow (screen pictures, recording).
    Into the Hub's own Python, inside its folder."""
    from ..runtime import PACKAGED
    if PACKAGED:
        from ..runtime import install
        return install("vision", ["numpy", "pillow"])
    return _run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "numpy", "pillow"], timeout=600)


MAC_CONTROL_PACKAGES = ["mcp>=1.10,<2", "pyobjc-core", "pyobjc-framework-Cocoa", "pyobjc-framework-Quartz", "pyobjc-framework-ApplicationServices"]


def _install_mac_control() -> tuple[bool, str]:
    """PC control for a Mac: the Hub's own server (hub/mac_control/server.py) and what it needs (mcp, pyobjc), installed into
    the Hub's own Python (inside its folder), then registered off. Nothing is clicked or pressed by installing it."""
    import json as _json
    from ..runtime import PACKAGED, python_for, write_json, ASSETS
    from . import mcp as MCP
    if PACKAGED:
        from ..runtime import install
        ok, log = install("mcp", MAC_CONTROL_PACKAGES)
        py = str(python_for("mcp"))
    else:
        py = sys.executable
        ok, log = _run([py, "-m", "pip", "install", "--disable-pip-version-check", *MAC_CONTROL_PACKAGES], timeout=600)
    if not ok:
        return False, log
    server = ASSETS / "hub" / "mac_control" / "server.py"
    cfg = MCP._read()
    entry = cfg.setdefault("mcp", {}).setdefault("mac", {"type": "local", "enabled": False})
    entry["command"] = [py, str(server)]                       # kept up to date if the Hub's Python moved; the on/off choice is kept
    MCP._cfg_path().parent.mkdir(parents=True, exist_ok=True)
    write_json(MCP._cfg_path(), cfg)
    check = _run([py, "-c", "import mcp, AppKit, Quartz, ApplicationServices; print('ok')"], timeout=60)
    if not check[0]:
        return False, "Installed, but the Mac control packages do not load: " + check[1][-300:]
    return True, ("PC control for this Mac is installed (off). Switch it on with the PC button. The first time it is used, macOS asks "
                  "you to allow Terminal under System Settings > Privacy & Security > Accessibility.\n\n" + log[-600:])


def _install_mcp() -> tuple[bool, str]:
    from ..runtime import PACKAGED
    if sys.platform == "darwin":
        return _install_mac_control()
    if PACKAGED:
        from .onboarding import install_mcp
        return install_mcp()
    return _pip_optional(["mcp"])


def _prepare_media() -> tuple[bool, str]:
    from ..runtime import PACKAGED
    if PACKAGED:
        from .onboarding import install_media
        return install_media()
    return _install_media_source()

# ── more optional parts, so every one of them can be added from Settings > Everything optional (nothing is ever added unasked) ──
def _hub_python_install(capability: str, packages: list[str], timeout: float = 1800) -> tuple[bool, str]:
    """Into the Hub's own Python (from source: the .venv inside the Hub folder; installed build: its managed runtime for that part)."""
    from ..runtime import PACKAGED
    if PACKAGED:
        from ..runtime import install
        return install(capability, packages)
    return _run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check", *packages], timeout=timeout)


def _install_voice() -> tuple[bool, str]:
    """Microsoft's neural voices for Talk (edge-tts). Small. Speaking with them needs the internet; only the reply text is sent."""
    return _hub_python_install("speech", ["edge-tts"], 600)


def _speech_model(name: str) -> Callable[[], tuple[bool, str]]:
    def run() -> tuple[bool, str]:
        """Download one Whisper model (tiny 75 MB, base 145 MB, small 480 MB) into the Hub's own folder (data: models/)."""
        from ..runtime import STATE, python_for
        ok, log = _hub_python_install("speech", ["faster-whisper", WHISPER_AV], 900)
        if not ok:
            return False, log
        root = STATE / "models"
        root.mkdir(parents=True, exist_ok=True)
        ok, out = _run([str(python_for("speech")), "-c",
                        "import sys; from faster_whisper import WhisperModel; WhisperModel(sys.argv[1], device='cpu', compute_type='int8', download_root=sys.argv[2]); print('ok')",
                        name, str(root)], timeout=1800)
        if ok:
            (root / (name + ".ready")).write_text("ok", encoding="utf-8")
            return True, f"The {name} speech model is in {root}. Talk hears you with it from the next sentence."
        return False, out
    return run


def kokoro_home():
    """Where the Kokoro model lives: inside the Hub's folder, never in a shared cache."""
    from ..runtime import STATE
    return STATE / "models" / "huggingface"


def _install_kokoro() -> tuple[bool, str]:
    """Kokoro, the voice that runs on this computer (no internet once installed). Large: it brings PyTorch (about 300 MB to 1 GB) and the
    82M-parameter model (about 330 MB with every voice). Everything goes into the Hub's own Python and folder."""
    from ..runtime import python_for
    ok, log = _hub_python_install("kokoro", ["kokoro>=0.9.4", "soundfile", "misaki[en]"], 3600)
    if not ok:
        return False, log
    home = kokoro_home()
    home.mkdir(parents=True, exist_ok=True)
    script = ("import os,sys; os.environ['HF_HOME']=sys.argv[1]\n"
              "from huggingface_hub import snapshot_download; snapshot_download('hexgrad/Kokoro-82M')\n"
              "from kokoro import KPipeline\n"
              "for lang in ('a','b'):\n"
              "    p=KPipeline(lang_code=lang, repo_id='hexgrad/Kokoro-82M'); list(p('Ready.', voice=('am_onyx' if lang=='a' else 'bm_george')))\n"
              "print('ok')")
    ok, out = _run([str(python_for("kokoro")), "-c", script, str(home)], timeout=3600)
    if not ok:
        return False, "Kokoro installed, but the model could not be fetched or loaded:\n" + out[-1500:]
    return True, f"Kokoro is ready (model in {home}). Pick a k: voice for an agent in the Talk window's VOICES panel."


def _install_media_source() -> tuple[bool, str]:
    """YouTube download and upload, and ffmpeg (as the imageio-ffmpeg package, so it lives inside the Hub's Python, not system-wide)."""
    ok, log = _install_yt_deps()
    if not ok:
        return False, log
    ok2, log2 = _hub_python_install("media", ["imageio-ffmpeg", "mutagen"], 900)
    return ok2, log + "\n" + log2


@dataclass
class InstallAction:
    id: str
    label: str
    run: Callable[[], tuple[bool, str]]


ACTIONS: dict[str, InstallAction] = {
    a.id: a for a in [
        InstallAction("install-opencode", "Install OpenCode now", _install_opencode),
        InstallAction("install-yt-deps", "Install YouTube dependencies now", _install_yt_deps),
        InstallAction("update-opencode", "Update OpenCode now", _update_opencode),
        InstallAction("install-tailscale", "Install Tailscale", _install_tailscale),
        InstallAction("install-python", "Install Python", _install_python),
        InstallAction("install-whisper", "Install Whisper and neural speech", _install_whisper),
        InstallAction("install-mcp", "Install PC-control provider", _install_mcp),
        InstallAction("prepare-media", "Install Media Vault dependencies", _prepare_media),
        InstallAction("install-vision", "Install learning and screen tools", _install_vision),
        InstallAction("install-voice", "Install neural voices", _install_voice),
        InstallAction("speech-model-tiny", "Download the tiny speech model", _speech_model("tiny")),
        InstallAction("speech-model-base", "Download the base speech model", _speech_model("base")),
        InstallAction("speech-model-small", "Download the small speech model", _speech_model("small")),
        InstallAction("install-kokoro", "Install Kokoro, the on-computer voice", _install_kokoro),
    ]
}


