"""Installer-only first-run and deferred capability setup.

Status reads never install software. Explicit requests start one serialized job;
the job survives browser navigation and reports failures without marking ready.
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import threading
from urllib.parse import urlsplit

from aiohttp import web
from .. import locations as LOC, runtime as RT

routes = web.RouteTableDef()
FILE = RT.STATE / 'onboarding.json'
_task = None
_state_lock = threading.RLock()
_busy = asyncio.Lock()

CAPABILITIES = {
    'tailscale': ('Private device access', 'Install Tailscale, then sign in on this PC and every device using the same tailnet.'),
    'speech': ('TALK speech', 'Install isolated speech tools. Download only the model you select below.'),
    'mcp': ('PC control', 'Install CursorTouch Windows MCP and verify its tools. Control stays off until you enable it.'),
    'files': ('File Browser', 'Use the included read-only browser with a folder you choose.'),
    'media': ('Media Vault', 'Create media folders and install yt-dlp and ffmpeg in an isolated runtime.'),
    'smb': ('Shared drive', 'Connect through Windows so Agent Hub never receives or stores a password.'),
    'agents': ('Auto-LLM — agents and ingested apps', 'Install Node.js, Git and the OpenCode runtime, plus an isolated Python runtime for app ingestion. Claude Code, if you have it, is the second runtime and needs no key.'),
    'projects': ('Project discovery', 'Scan a folder you select, review the results, then add only the repositories you want.'),
    'vision': ('Screen recording', 'Install the imaging tools that let a recorded routine find what it clicked. Needed only for machine routines.'),
}


def state() -> dict:
    try:
        result = json.loads(FILE.read_text(encoding='utf-8'))
        return result if isinstance(result, dict) else {}
    except (OSError, ValueError):
        return {}


def update(**values):
    with _state_lock:
        data = state()
        data.update(values)
        RT.write_json(FILE, data)
        return data


def result(capability, status, detail):
    with _state_lock:
        data = state()
        statuses = data.get('capabilities', {})
        statuses[capability] = {'status': status, 'detail': str(detail)[-5000:], 'at': time.time()}
        update(capabilities=statuses)


def install_media() -> tuple[bool, str]:
    ok, log = RT.install('media', ['yt-dlp', 'mutagen', 'imageio-ffmpeg', 'google-api-python-client',
                                 'google-auth-oauthlib', 'google-auth-httplib2'])
    if not ok:
        return ok, log
    if not shutil.which('node'):
        from .setup_actions import _run_winget
        ok, log = _run_winget('OpenJS.NodeJS.LTS')
        node_dir = Path(os.environ.get('ProgramFiles', 'C:/Program Files')) / 'nodejs'
        os.environ['PATH'] = str(node_dir) + os.pathsep + os.environ.get('PATH', '')
        if not shutil.which('node'):
            return False, 'Node.js is needed for YouTube signature checks. ' + log
    check = RT.run([str(RT.python_for('media')), '-c',
                    'import imageio_ffmpeg;print(imageio_ffmpeg.get_ffmpeg_exe())'])
    if check.returncode:
        return False, check.stderr[-4000:]
    target = RT.STATE / 'runtimes/media/bin'
    target.mkdir(parents=True, exist_ok=True)
    shutil.copy2(check.stdout.strip(), target / 'ffmpeg.exe')
    probe = RT.run([str(target / 'ffmpeg.exe'), '-version'], 20)
    if probe.returncode or not RT.modules_ready('media', ['yt_dlp', 'mutagen', 'googleapiclient', 'google_auth_oauthlib']):
        return False, 'Media runtime verification failed. Retry setup.'
    errors = LOC.save({k: LOC.get(k) for k in ('inbox', 'dl_audio', 'dl_video', 'outputs')})
    return not errors, str(errors) if errors else 'Media folders, yt-dlp and ffmpeg are ready.'


def install_mcp() -> tuple[bool, str]:
    if sys.platform == 'darwin':                       # a Mac: the Hub's own macOS PC-control server, not Windows MCP
        from .setup_actions import _install_mac_control
        return _install_mac_control()
    from . import mcp
    ok, log = RT.install('mcp', ['windows-mcp'])
    if not ok:
        return ok, log
    cfg = mcp._read()
    # Preserve a deliberately configured provider on subsequent installer runs.
    cfg.setdefault('mcp', {}).setdefault('windows', {
        'type': 'local', 'enabled': False,
        'command': [str(RT.python_for('mcp').parent / 'windows-mcp.exe'), 'serve',
                    '--exclude-tools', 'PowerShell,Registry,FileSystem,Process'],
    })
    RT.write_json(mcp._cfg_path(), cfg)
    report = asyncio.run(mcp.probe('windows'))
    if not report.get('tools'):
        return False, 'Windows MCP started but returned no tools.'
    if set(report['tools']) & {'PowerShell', 'Registry', 'FileSystem', 'Process'}:
        return False, 'Provider did not respect the tool exclusions. PC control has not been enabled.'
    return True, 'Windows MCP answered: ' + ', '.join(report['tools']) + '. Enable control when needed in Locations.'


def _tailscale() -> str | None:
    path = LOC.get('tailscale_exe')
    return path if Path(path).is_file() else shutil.which('tailscale')


def connected() -> bool:
    exe = _tailscale()
    if not exe:
        return False
    try:
        status = json.loads(RT.run([exe, 'status', '--json'], 15).stdout)
        return status.get('BackendState') == 'Running'
    except (OSError, ValueError, subprocess.SubprocessError):
        return False


def install_one(capability: str, options: dict) -> tuple[str, str]:
    if capability == 'tailscale':
        if not _tailscale():
            from .setup_actions import _install_tailscale
            ok, log = _install_tailscale()
            if not ok and not _tailscale():
                return 'failed', log + '\nOfficial installer: https://tailscale.com/download/windows'
        return ('ready', 'Tailscale is connected. Use Enable private HTTPS for phone access.') if connected() else (
            'needs-input', 'Tailscale is installed. Open Tailscale from Start and sign in. Join the same tailnet on your phone, then Check connection.')
    if capability == 'speech':
        model = options.get('model', '')
        if model not in ('', 'tiny', 'base', 'small'):
            return 'failed', 'Choose tiny, base or small.'
        from .setup_actions import WHISPER_AV
        ok, log = RT.install('speech', ['faster-whisper', WHISPER_AV, 'edge-tts'])
        if not ok:
            return 'failed', log
        if model:
            run = RT.run([str(RT.python_for('speech')), str(RT.ASSETS / 'packaging/speech_worker.py'),
                          'download', model, str(RT.STATE / 'models')], 1800)
            if run.returncode:
                return 'failed', run.stderr[-4000:]
            update(speech_model=model)
            return 'ready', model + ' speech model downloaded and loaded successfully.'
        return 'needs-input', 'Speech runtime installed. Choose a model and press Set up to download it.'
    if capability == 'mcp':
        ok, log = install_mcp()
        return ('ready' if ok else 'failed'), log
    if capability == 'files':
        root = str(options.get('file_root') or LOC.get('file_root')).strip()
        errors = LOC.save({'file_root': root})
        if errors:
            return 'failed', str(errors)
        return 'ready', 'File Browser is ready at ' + root
    if capability == 'media':
        ok, log = install_media()
        return ('ready' if ok else 'failed'), log
    if capability == 'agents':
        from .setup_actions import _run_winget, _install_opencode
        for exe, package in (('git', 'Git.Git'), ('npm', 'OpenJS.NodeJS.LTS')):
            if not shutil.which(exe):
                ok, log = _run_winget(package)
                if not ok:
                    return 'failed', log
        # Installers may update the registry PATH, but not this process environment.
        for folder in (Path(os.environ.get('ProgramFiles', 'C:/Program Files')) / 'nodejs',
                       Path(os.environ.get('ProgramFiles', 'C:/Program Files')) / 'Git/cmd'):
            if folder.is_dir() and str(folder) not in os.environ.get('PATH', '').split(os.pathsep):
                os.environ['PATH'] += os.pathsep + str(folder)
        ok, log = _install_opencode()
        if not ok:
            return 'failed', log
        ok, log = RT.install('apps', ['aiohttp', 'pytest', 'pillow'])
        return ('ready' if ok else 'failed'), ('Auto-LLM is ready. Add a model provider key in LOCATIONS, or pick the Claude Code runtime on a mission to use a Claude subscription instead of a key.' if ok else log)
    if capability == 'vision':
        ok, log = RT.install('vision', ['numpy', 'pillow'])
        if not ok:
            return 'failed', log
        if not RT.modules_ready('vision', ['numpy', 'PIL']):
            return 'failed', 'The imaging runtime installed but did not import. Retry setup.'
        return 'ready', 'Screen recording is ready. Record a routine from Locations.'
    if capability == 'smb':
        return 'needs-input', 'Enter a share such as \\server\\share, connect through Windows, then test and save it.'
    return 'needs-input', 'Choose a folder to scan, then select the repositories to add.'


async def _run_job(ids, options):
    async with _busy:
        update(job={'running': True, 'current': '', 'queue': ids})
        try:
            for capability in ids:
                update(job={'running': True, 'current': capability, 'queue': ids})
                result(capability, 'running', 'Setting up… You can keep using the Hub.')
                try:
                    status, detail = await asyncio.to_thread(install_one, capability, options)
                    if capability == 'files' and status == 'ready':
                        from .. import config, supervisor
                        running = supervisor.APP_PROCS.get('file-browser')
                        if running and running.running:
                            await supervisor.stop_app(running)
                        config.reload_apps()
                        supervisor.rebuild_app_procs()
                except Exception as exc:
                    status, detail = 'failed', str(exc)
                result(capability, status, detail)
        finally:
            update(job={'running': False, 'current': '', 'queue': []})


def start_job(ids, options):
    global _task
    if _task and not _task.done():
        raise web.HTTPConflict(text='Setup is already running. Wait for the current step to finish.')
    _task = asyncio.create_task(_run_job(ids, options))


async def body(request):
    try:
        value = await request.json()
    except (ValueError, TypeError):
        raise web.HTTPBadRequest(text='Send a JSON object.')
    if not isinstance(value, dict):
        raise web.HTTPBadRequest(text='Send a JSON object.')
    return value


# Free tiers worth registering, in the order I would try them. Rate limits move
# constantly, so this lists what to run rather than promising what you will get.
# `auth login` PROMPTS for a key — it cannot go and get one. So each entry says
# where to create the key first, which is the step that was missing.
FREE_PROVIDERS = [
    ("google", "Google AI Studio", "Gemini Flash. The most generous free tier; no card.",
     "https://aistudio.google.com/apikey"),
    ("groq", "Groq", "Very fast on open-weight models.",
     "https://console.groq.com/keys"),
    ("openrouter", "OpenRouter", "One key across many providers, with its own failover.",
     "https://openrouter.ai/keys"),
    ("mistral", "Mistral", "Permanent free tier.",
     "https://console.mistral.ai/api-keys"),
]


def llm_access() -> dict:
    """What Auto-LLM can actually talk to right now.

    Two independent routes: OpenCode with a provider credential, or Claude Code
    with a subscription. Either is enough; neither means the first mission fails
    with a provider error and no explanation.
    """
    from . import opencode as OCM
    out = {"opencode_credentials": 0, "providers": [], "claude_code": False,
           "ollama": False, "free_providers": FREE_PROVIDERS}
    exe = Path(OCM.OPENCODE_EXE)
    # The hub runs opencode from its own folder and never puts it on PATH, so the
    # only command a user can actually run is one carrying this path.
    out["opencode_exe"] = str(exe) if exe.is_file() else ""
    if exe.is_file():
        # Count with the same credentials a mission gets, not with whatever
        # happens to be in the user's default data home.
        from . import llm_keys as LLMK
        run = RT.run([str(exe), "auth", "list"], 60, env=LLMK.inject(dict(os.environ)))
        text = (run.stdout or "") + (run.stderr or "")
        import re as _re
        found = _re.search(r"(\d+)\s+credential", text)
        out["opencode_credentials"] = int(found.group(1)) if found else 0
        out["providers"] = sorted({ln.strip().split()[0] for ln in text.splitlines()
                                   if ln.strip() and ln.strip()[0].isalpha()
                                   and "credential" not in ln.lower()})[:8]
    from .. import cli_tools as _CT
    out["claude_code"] = bool(_CT.find("claude"))
    # The same path missions.py starts on a cold boot, plus PATH.
    ollama_app = (Path("/Applications/Ollama.app") if sys.platform == "darwin"
                  else Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Ollama" / "ollama app.exe")
    out["ollama"] = ollama_app.exists() or bool(shutil.which("ollama"))
    out["ready"] = out["opencode_credentials"] > 0 or out["claude_code"] or out["ollama"]
    return out


@routes.get("/api/onboarding/llm")
async def api_llm_access(request: web.Request) -> web.Response:
    """Read-only. Never logs in — a credential is typed by you, into opencode."""
    return web.json_response(await asyncio.to_thread(llm_access))


@routes.get('/onboarding')
async def page(request):
    return web.Response(text=(RT.ASSETS / 'hub/static/onboarding.html').read_text(encoding='utf-8'), content_type='text/html')


@routes.get('/api/onboarding')
async def status(request):
    data = state()
    if data.get('job', {}).get('running') and (_task is None or _task.done()):
        data['job'] = {'running': False, 'interrupted': True}
        for item in data.get('capabilities', {}).values():
            if item.get('status') == 'running':
                item.update(status='failed', detail='Setup was interrupted. Retry this capability.')
    return web.json_response({**data, 'catalogue': CAPABILITIES, 'base': str(LOC.BASE), 'file_root': LOC.get('file_root'),
                              'smb_share': LOC.get('smb_share')})


@routes.post('/api/onboarding/choice')
async def choose(request):
    data = await body(request)
    mode = data.get('mode')
    if mode not in ('all', 'deferred'):
        raise web.HTTPBadRequest(text='Choose all or deferred.')
    if _task and not _task.done():
        raise web.HTTPConflict(text='Setup is already running.')
    update(mode=mode)
    if mode == 'all':
        start_job(list(CAPABILITIES), data)
    return web.json_response({'ok': True})


@routes.post('/api/onboarding/install/{capability}')
async def install_route(request):
    capability = request.match_info['capability']
    if capability not in CAPABILITIES:
        raise web.HTTPNotFound()
    data = await body(request)
    start_job([capability], data)
    return web.json_response({'ok': True}, status=202)


async def legacy_install(request):
    aliases = {'install-whisper': 'speech', 'install-mcp': 'mcp', 'install-tailscale': 'tailscale',
               'install-yt-deps': 'media', 'prepare-media': 'media'}
    capability = aliases.get(request.match_info['action_id'])
    if not capability:
        raise web.HTTPBadRequest(text='Open Setup tools to prepare this capability.')
    start_job([capability], {})
    return web.json_response({'ok': True, 'log': 'Setup started. Follow progress in Setup tools.'}, status=202)


@routes.post('/api/onboarding/tailscale/check')
async def check_tailscale(request):
    ok = await asyncio.to_thread(connected)
    result('tailscale', 'ready' if ok else 'needs-input', 'Connected.' if ok else 'Open Tailscale from Start and sign in.')
    return web.json_response({'ok': ok})


@routes.post('/api/onboarding/tailscale/https')
async def enable_https(request):
    if not await asyncio.to_thread(connected):
        raise web.HTTPBadRequest(text='Sign in to Tailscale first.')
    from ..config import PORT
    run = await asyncio.to_thread(RT.run, [_tailscale(), 'serve', '--bg', str(PORT)], 45)
    return web.json_response({'ok': run.returncode == 0, 'detail': (run.stdout + run.stderr)[-3000:]})


def scan(root: str) -> dict:
    path = Path(root)
    if not path.is_absolute() or not path.is_dir() or LOC._forbidden(path):
        raise ValueError('Choose an existing folder inside a drive.')
    found, visited, truncated = [], 0, False
    started = time.monotonic()
    for current, dirs, files in os.walk(path, followlinks=False):
        visited += 1
        if visited > 5000 or time.monotonic() - started > 20:
            truncated = True
            break
        here = Path(current)
        dirs[:] = [d for d in dirs if not d.startswith('.') and d not in ('node_modules', 'venv', '__pycache__')
                   and not (here / d).is_symlink() and not (hasattr(os.path, 'isjunction') and os.path.isjunction(here / d))]
        if (here / '.git').exists():
            found.append(str(here.resolve()))
            dirs[:] = []
        elif len(here.relative_to(path).parts) >= 6:
            dirs[:] = []
    return {'paths': sorted(found, key=str.casefold), 'truncated': truncated}


@routes.post('/api/onboarding/projects/scan')
async def scan_projects(request):
    data = await body(request)
    try:
        found = await asyncio.to_thread(scan, str(data.get('root', '')))
    except ValueError as exc:
        raise web.HTTPBadRequest(text=str(exc))
    return web.json_response(found)


@routes.post('/api/onboarding/projects/save')
async def save_projects(request):
    data = await body(request)
    selected = data.get('paths')
    if not isinstance(selected, list) or not selected or len(selected) > 500:
        raise web.HTTPBadRequest(text='Select 1–500 repositories.')
    existing = LOC.sources()
    seen = {os.path.normcase(str(Path(item['path']).resolve())) for item in existing}
    for value in selected:
        if not isinstance(value, str):
            raise web.HTTPBadRequest(text='Invalid project path.')
        path = Path(value)
        if not path.is_absolute() or not (path / '.git').exists():
            raise web.HTTPBadRequest(text='A selected folder is no longer a Git repository.')
        key = os.path.normcase(str(path.resolve()))
        if key not in seen:
            existing.append({'kind': 'project', 'path': str(path.resolve())})
            seen.add(key)
    errors = await asyncio.to_thread(LOC.save, {'project_sources': existing})
    if errors:
        raise web.HTTPBadRequest(text=str(errors))
    result('projects', 'ready', f'{len(existing)} project sources saved.')
    return web.json_response({'ok': True})


def share_path(value):
    value = str(value or '').strip()
    if not LOC.share_href(value):
        raise ValueError('Enter a shared drive such as \\\\server\\share (Windows) or smb://server/share (Mac).')
    return value


def _mounted(path):
    """Where a shared drive can be read on this computer: the UNC path itself on Windows; on a Mac, the /Volumes folder Finder made."""
    if os.name == 'nt':
        return path if path.startswith('\\\\') else '\\\\' + LOC.share_href(path)[6:].replace('/', '\\')
    share = LOC.share_href(path)[6:].split('/')[1]
    return os.path.join('/Volumes', share)


@routes.post('/api/onboarding/smb/{action}')
async def smb(request):
    data = await body(request)
    try:
        path = share_path(data.get('path'))
    except ValueError as exc:
        raise web.HTTPBadRequest(text=str(exc))
    action = request.match_info['action']
    if action == 'connect':
        # The system's own connect window handles credentials (Explorer on Windows, Finder and the Keychain on a Mac). Nothing secret traverses this API.
        if os.name == 'nt':
            subprocess.Popen(['explorer.exe', _mounted(path)])
            return web.json_response({'ok': True, 'detail': 'Complete the connection in Windows, then Test and save.'})
        subprocess.Popen(['open', LOC.share_href(path)])
        return web.json_response({'ok': True, 'detail': 'Complete the connection in Finder, then Test and save.'})
    if action != 'save':
        raise web.HTTPNotFound()
    def test():
        with os.scandir(_mounted(path)) as entries:
            next(entries, None)
    try:
        await asyncio.wait_for(asyncio.to_thread(test), 12)
    except (OSError, asyncio.TimeoutError, IndexError):
        raise web.HTTPBadRequest(text='Cannot read that share yet. Press CONNECT, sign in in the window that opens ('
                                 + ('Windows' if os.name == 'nt' else 'Finder') + '), then retry.')
    errors = await asyncio.to_thread(LOC.save, {'smb_share': path})
    if errors:
        raise web.HTTPBadRequest(text=str(errors))
    result('smb', 'ready', 'Shared drive is readable. Only its path was saved.')
    return web.json_response({'ok': True})


def setup(app):
    """Register the first-run gate — installed builds only.

    From source there is no first-run setup, so `state()` is empty and this
    middleware would redirect every page load to the wizard and 428 every tool.
    A git clone is a developer's machine: nothing to gate.
    """
    if RT.PACKAGED:
        app.middlewares.append(middleware)


@web.middleware
async def middleware(request, handler):
    # Installer-only same-origin check for setup writes (including Explorer launches).
    if request.path.startswith('/api/onboarding') and request.method != 'GET':
        origin = request.headers.get('Origin')
        if origin and urlsplit(origin).netloc != request.host:
            raise web.HTTPForbidden(text='Open setup from Agent Hub itself.')
    if request.path == '/' and not state().get('mode'):
        raise web.HTTPFound('/onboarding')
    gates = {'/api/start/file-browser': 'files', '/api/voice/transcribe': 'speech',
             '/api/youtube-dl/download': 'media', '/api/youtube/upload': 'media', '/api/apps/ingest': 'agents', '/api/opencode/sessions': 'agents', '/api/missions': 'agents'}
    if request.path.startswith('/app/file-browser/') and state().get('capabilities', {}).get('files', {}).get('status') != 'ready':
        raise web.HTTPFound('/onboarding#files')
    capability = gates.get(request.path) if request.method == 'POST' else None
    if capability and state().get('capabilities', {}).get(capability, {}).get('status') != 'ready':
        return web.json_response({'error': 'Set up this tool first.', 'setup_url': '/onboarding#' + capability}, status=428)
    response = await handler(request)
    if isinstance(response, web.Response) and response.content_type == 'text/html' and request.path != '/onboarding':
        snippet = """<script>(()=>{const f=window.fetch;window.fetch=async(...a)=>{const r=await f(...a);if(r.status===428){try{const d=await r.clone().json();if(d.setup_url)location.href=d.setup_url}catch(e){}}return r}})();</script>"""
        response.text = response.text.replace('<head>', '<head>'+snippet, 1)
    return response
