"""Teach a machine routine by doing it once.

`machine_routines.py` can already replay a surface sequence: match an anchor
image, click where it was found, judge its own confidence, refuse when the screen
changed. What it never had was a way to *get* that sequence. This is that half.

How it captures, and why this way:

* **Explicit RECORD only.** Hooks are installed when you press record and removed
  when you stop or the session times out. A hub that silently learns what you do
  on your own PC is a different and much worse product, so there is no
  always-on watcher and no way to start one by accident.

* **Keys are recorded as keys, never as text.** A routine for a game is mostly
  key presses, so they have to be captured — but each one is stored as its own
  step ("press A"), and nothing ever concatenates them into a string. That is a
  deliberate limit: this records *input*, and must not become something that
  assembles a typed password. Text you want typed is entered in the Hub, in the
  review screen, where you can see it.

* **Anchors, not coordinates.** Every click stores a small crop of the screen
  around the point, plus the point as a fraction of the window. Replay finds the
  crop again; the fraction is only the starting guess. That is what lets a
  routine survive the window moving.

* **Nothing is saved until you look at it.** A session lives in memory and is
  handed back as a list of steps in plain words. You name it, delete the steps
  you did not mean, and only then does it become a candidate routine.

Windows-only, like the rest of PC control: the hooks are `SetWindowsHookEx`.
Everywhere else this reports unavailable rather than half-working.
"""
from __future__ import annotations

import base64
import ctypes
import io
import json
import sys
import threading
import time
from ctypes import wintypes

from aiohttp import web

from ..config import logger
from ..runtime import STATE
from . import machine_routines as MR

routes = web.RouteTableDef()

# A session that outlives its purpose is a session nobody meant to leave running.
MAX_SESSION_S = 15 * 60
ANCHOR_PX = 96              # the crop stored around a click, in screen pixels
MAX_STEPS = 200
DRAFT = STATE / "recording_draft.json"     # written at STOP, so nothing a person did is held only in memory

WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14
WM_LBUTTONDOWN = 0x0201
WM_RBUTTONDOWN = 0x0204
WM_KEYDOWN = 0x0100
WM_SYSKEYDOWN = 0x0104
VK_ESCAPE = 0x1B

# Only the names worth showing a human. Anything else is reported by code.
_VK_NAMES = {
    0x08: "Backspace", 0x09: "Tab", 0x0D: "Enter", 0x10: "Shift", 0x11: "Ctrl",
    0x12: "Alt", 0x14: "CapsLock", 0x1B: "Esc", 0x20: "Space", 0x21: "PageUp",
    0x22: "PageDown", 0x23: "End", 0x24: "Home", 0x25: "Left", 0x26: "Up",
    0x27: "Right", 0x28: "Down", 0x2E: "Delete",
    **{0x70 + i: f"F{i + 1}" for i in range(24)},   # F1-F24, 0x70-0x87
}


MAC = sys.platform == "darwin"


def available() -> bool:
    """Can this machine record at all? Windows (input hooks) or a Mac (a listen-only event tap), plus the imaging tools."""
    if MAC:
        from . import screen_mac as SM
        return SM.available() and MR.inproc_ready()
    return hasattr(ctypes, "windll") and MR.inproc_ready()


# macOS key codes worth naming; letters and digits come from the same physical-key table PC control uses.
_MAC_KEY_NAMES = {36: "Enter", 48: "Tab", 49: "Space", 51: "Backspace", 53: "Esc", 117: "Delete", 123: "Left", 124: "Right",
                  125: "Down", 126: "Up", 115: "Home", 119: "End", 116: "PageUp", 121: "PageDown", 56: "Shift", 59: "Ctrl", 58: "Alt", 55: "Cmd",
                  **{c: ch.upper() for ch, c in {"a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9, "b": 11, "q": 12,
                     "w": 13, "e": 14, "r": 15, "y": 16, "t": 17, "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23, "9": 25, "7": 26,
                     "8": 28, "0": 29, "o": 31, "u": 32, "i": 34, "p": 35, "l": 37, "j": 38, "k": 40, "n": 45, "m": 46}.items()},
                  **{code: f"F{i + 1}" for i, code in enumerate([122, 120, 99, 118, 96, 97, 98, 100, 101, 109, 103, 111])}}


def _vk_name(vk: int) -> str:
    if vk in _VK_NAMES:
        return _VK_NAMES[vk]
    if 0x30 <= vk <= 0x5A:            # 0-9 and A-Z
        return chr(vk)
    return f"VK_{vk:02X}"


def _foreground() -> tuple[str, tuple[int, int, int, int]]:
    """The window in front, and its rectangle. ('', (0,0,0,0)) if unknown."""
    if MAC:
        try:
            from . import screen_mac as SM
            wid = SM.foreground()
            r = SM.window_rect(wid) if wid else None
            title = next((w["title"] for w in SM.list_windows() if w["id"] == wid), "")
            return (title, (r[0], r[1], r[0] + r[2], r[1] + r[3])) if r else ("", (0, 0, 0, 0))
        except Exception:
            return "", (0, 0, 0, 0)
    try:
        u = ctypes.windll.user32
        hwnd = u.GetForegroundWindow()
        if not hwnd:
            return "", (0, 0, 0, 0)
        length = u.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(length + 1)
        u.GetWindowTextW(hwnd, buf, length + 1)
        rect = wintypes.RECT()
        u.GetWindowRect(hwnd, ctypes.byref(rect))
        return buf.value, (rect.left, rect.top, rect.right, rect.bottom)
    except Exception:
        return "", (0, 0, 0, 0)


def _anchor_and_frac(x: int, y: int) -> tuple[bytes | None, list[float], str]:
    """A crop around the click, and where the click was inside its window.

    The crop is the thing replay actually matches on. The fraction is stored
    alongside as the first place to look, and as the fallback for a window with
    no distinguishing art at the click point.
    """
    title, (left, top, right, bottom) = _foreground()
    width, height = max(1, right - left), max(1, bottom - top)
    frac = [round((x - left) / width, 4), round((y - top) / height, 4)]
    try:
        frame = MR._grab()
        half = ANCHOR_PX // 2
        box = (max(0, x - half), max(0, y - half),
               min(frame.width, x + half), min(frame.height, y + half))
        out = io.BytesIO()
        frame.crop(box).save(out, format="PNG")
        return out.getvalue(), frac, title
    except Exception as exc:
        logger.warning("recorder: could not capture an anchor: %s", exc)
        return None, frac, title


class Session:
    """One recording. Holds its steps in memory and nowhere else until saved."""

    def __init__(self) -> None:
        self.steps: list[dict] = []
        self.started = time.time()
        self.last_event = time.time()
        self.window = ""
        self.stopped_by = ""
        self.title = ""          # a name given by voice while it ran or after
        self.app = ""            # what the person asked for, when TALK started this recording
        self.then = ""
        self._lock = threading.Lock()
        self._run = True
        self._thread: threading.Thread | None = None
        self._hooks: list = []

    # ── capture ───────────────────────────────────────────────────────────────
    def _add(self, step: dict) -> None:
        with self._lock:
            if len(self.steps) >= MAX_STEPS:
                self.stop("too many steps")
                return
            now = time.time()
            step["delay_ms"] = int((now - self.last_event) * 1000)
            step["ordinal"] = len(self.steps)
            self.last_event = now
            self.steps.append(step)

    def _on_click(self, x: int, y: int, button: str) -> None:
        png, frac, title = _anchor_and_frac(x, y)
        if png is None:                                   # a failed grab is retried once, not silently kept
            time.sleep(0.05)
            png, frac, title = _anchor_and_frac(x, y)
        # The click that presses STOP is a click in the hub's own page. It is not part of what
        # was being demonstrated, and a recording that ends by clicking the hub cannot replay.
        if "agent hub" in (title or "").casefold():
            return
        self.window = self.window or title
        self._add({
            "tool": "Click",
            "args": {"button": button},
            "frac": frac,
            "anchor_png": png,
            "note": f"{button}-click in “{title or 'the screen'}”",
        })

    def _on_key(self, vk: int) -> None:
        if vk == VK_ESCAPE:
            self.stop("Esc")
            return
        name = _vk_name(vk)
        self._add({
            "tool": "Shortcut",
            "args": {"keys": [name]},
            "frac": None,
            "anchor_png": None,
            "note": f"press {name}",
        })

    # ── the Mac: a listen-only event tap ───────────────────────────────────────
    def _pump_mac(self) -> None:
        """Watch clicks and key presses with a listen-only event tap: it can see input but never change or block it. The tap only
        queues what happened; the work (a picture around each click) is done outside it, so a slow picture cannot stall your mouse."""
        import Quartz as Q
        queue: list = []

        def tap_cb(proxy, kind, event, refcon):
            try:
                if kind in (Q.kCGEventTapDisabledByTimeout, Q.kCGEventTapDisabledByUserInput):
                    Q.CGEventTapEnable(self._tap, True)
                elif kind in (Q.kCGEventLeftMouseDown, Q.kCGEventRightMouseDown):
                    p = Q.CGEventGetLocation(event)
                    queue.append(("click", int(p.x), int(p.y), "left" if kind == Q.kCGEventLeftMouseDown else "right"))
                elif kind == Q.kCGEventKeyDown:
                    queue.append(("key", int(Q.CGEventGetIntegerValueField(event, Q.kCGKeyboardEventKeycode))))
            except Exception as exc:  # noqa: BLE001
                logger.warning("recorder: event tap: %s", exc)
            return event

        mask = (Q.CGEventMaskBit(Q.kCGEventLeftMouseDown) | Q.CGEventMaskBit(Q.kCGEventRightMouseDown) | Q.CGEventMaskBit(Q.kCGEventKeyDown))
        self._tap = Q.CGEventTapCreate(Q.kCGSessionEventTap, Q.kCGHeadInsertEventTap, Q.kCGEventTapOptionListenOnly, mask, tap_cb, None)
        if not self._tap:
            logger.error("recorder: macOS refused the event tap (allow Terminal under Privacy & Security > Input Monitoring and Accessibility)")
            self.stopped_by = "macOS has not allowed watching input yet: System Settings > Privacy & Security > Input Monitoring, switch on Terminal"
            self._run = False
            return
        src = Q.CFMachPortCreateRunLoopSource(None, self._tap, 0)
        loop = Q.CFRunLoopGetCurrent()
        Q.CFRunLoopAddSource(loop, src, Q.kCFRunLoopCommonModes)
        Q.CGEventTapEnable(self._tap, True)
        while self._run:
            if time.time() - self.started > MAX_SESSION_S:
                self.stopped_by = self.stopped_by or "timed out"
                break
            Q.CFRunLoopRunInMode(Q.kCFRunLoopDefaultMode, 0.05, False)
            while queue:
                ev = queue.pop(0)
                if ev[0] == "click":
                    self._on_click(ev[1], ev[2], ev[3])
                elif ev[1] == 53:                                  # Esc stops, as on Windows
                    self.stop("Esc", wait=0)
                else:
                    self._on_key_name(_MAC_KEY_NAMES.get(ev[1], f"KEY_{ev[1]}"))
        Q.CGEventTapEnable(self._tap, False)
        Q.CFRunLoopRemoveSource(loop, src, Q.kCFRunLoopCommonModes)
        Q.CFMachPortInvalidate(self._tap)
        self._tap = None
        if self.steps:
            self.save_draft()

    def _on_key_name(self, name: str) -> None:
        self._add({"tool": "Shortcut", "args": {"keys": [name]}, "frac": None, "anchor_png": None, "note": f"press {name}"})

    # ── the hook thread ───────────────────────────────────────────────────────
    def _pump(self) -> None:
        """Hooks must be installed on the thread that pumps their messages."""
        if MAC:
            return self._pump_mac()
        u = ctypes.windll.user32
        # Without these, ctypes guesses: it narrowed the 64-bit lparam to an int
        # and raised OverflowError on every event, so the rest of the hook chain
        # was never called. Declaring the signatures is not optional here.
        u.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int,
                                     wintypes.WPARAM, wintypes.LPARAM]
        u.CallNextHookEx.restype = ctypes.c_long
        u.SetWindowsHookExW.argtypes = [ctypes.c_int, ctypes.c_void_p,
                                        wintypes.HINSTANCE, wintypes.DWORD]
        u.SetWindowsHookExW.restype = wintypes.HHOOK
        u.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
        u.UnhookWindowsHookEx.restype = wintypes.BOOL
        proc_type = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_int,
                                       wintypes.WPARAM, wintypes.LPARAM)

        class MSLLHOOKSTRUCT(ctypes.Structure):
            _fields_ = [("pt", wintypes.POINT), ("mouseData", wintypes.DWORD),
                        ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong))]

        class KBDLLHOOKSTRUCT(ctypes.Structure):
            _fields_ = [("vkCode", wintypes.DWORD), ("scanCode", wintypes.DWORD),
                        ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong))]

        def mouse(code, wparam, lparam):
            # Always pass the event on: a recorder that swallows clicks would make
            # the machine unusable the moment it hung.
            try:
                if code >= 0 and wparam in (WM_LBUTTONDOWN, WM_RBUTTONDOWN):
                    data = ctypes.cast(lparam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                    self._on_click(data.pt.x, data.pt.y,
                                   "left" if wparam == WM_LBUTTONDOWN else "right")
            except Exception as exc:
                logger.warning("recorder: mouse hook: %s", exc)
            return u.CallNextHookEx(None, code, wparam, lparam)

        def keyboard(code, wparam, lparam):
            try:
                if code >= 0 and wparam in (WM_KEYDOWN, WM_SYSKEYDOWN):
                    data = ctypes.cast(lparam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                    self._on_key(int(data.vkCode))
            except Exception as exc:
                logger.warning("recorder: keyboard hook: %s", exc)
            return u.CallNextHookEx(None, code, wparam, lparam)

        # Keep references alive; a garbage-collected callback crashes the process.
        self._cbs = [proc_type(mouse), proc_type(keyboard)]
        self._hooks = [u.SetWindowsHookExW(WH_MOUSE_LL, self._cbs[0], None, 0),
                       u.SetWindowsHookExW(WH_KEYBOARD_LL, self._cbs[1], None, 0)]
        if not all(self._hooks):
            logger.error("recorder: could not install hooks")
            self._run = False

        msg = wintypes.MSG()
        while self._run:
            if time.time() - self.started > MAX_SESSION_S:
                self.stopped_by = self.stopped_by or "timed out"
                break
            # PeekMessage rather than GetMessage: GetMessage blocks forever and
            # would leave the hooks installed when the session is stopped from
            # the web UI instead of from the keyboard.
            while u.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                u.TranslateMessage(ctypes.byref(msg))
                u.DispatchMessageW(ctypes.byref(msg))
            time.sleep(0.01)

        for hook in self._hooks:
            if hook:
                u.UnhookWindowsHookEx(hook)
        self._hooks = []
        if self.steps:
            self.save_draft()          # Esc and the timeout end here too

    def start(self) -> None:
        self._thread = threading.Thread(target=self._pump, name="machine-recorder",
                                        daemon=True)
        self._thread.start()

    def stop(self, why: str = "stopped", wait: float = 2.0) -> None:
        """Ask the hook thread to finish, and wait for it to actually do so.

        Returning early here meant the hooks were still installed for a moment
        after the session said it was over. For an input hook that window is the
        whole safety property, so stop() blocks until the thread has unhooked.
        """
        self.stopped_by = self.stopped_by or why
        self._run = False
        thread = self._thread
        # Never join from inside the hook thread itself (Esc arrives there).
        if wait and thread and thread.is_alive() and thread is not threading.current_thread():
            thread.join(wait)
            if thread.is_alive():
                logger.warning("recorder: hook thread did not stop within %.1fs", wait)

    # -- a stopped recording is kept, not lost ---------------------------------
    def to_draft(self) -> dict:
        with self._lock:
            steps = [{**st, "anchor_png": (base64.b64encode(st["anchor_png"]).decode()
                                           if st.get("anchor_png") else None)} for st in self.steps]
        return {"window": self.window, "started": self.started, "stopped_by": self.stopped_by, "steps": steps}

    def save_draft(self) -> None:
        try:
            DRAFT.parent.mkdir(parents=True, exist_ok=True)
            DRAFT.write_text(json.dumps(self.to_draft()), encoding="utf-8")
        except Exception as exc:
            logger.warning("recorder: could not keep the draft: %s", exc)

    @classmethod
    def from_draft(cls, d: dict) -> "Session":
        s = cls()
        s.window, s.started, s.stopped_by = d.get("window", ""), d.get("started", time.time()), d.get("stopped_by", "")
        s.steps = [{**st, "anchor_png": (base64.b64decode(st["anchor_png"]) if st.get("anchor_png") else None)}
                   for st in d.get("steps", [])]
        s._run = False
        return s

    def label(self) -> str:
        """A name worth keeping, from what was asked: "Apple Music: open the ADHD playlist"."""
        if self.title:
            return self.title
        if not self.then:
            return ""
        from .pc_control import display_app_name
        return (f"{display_app_name(self.app)}: " if self.app else "") + self.then.strip()

    @property
    def running(self) -> bool:
        """Answered by the thread, not by the flag: while it is alive the hooks
        may still be installed, and that is what 'running' has to mean."""
        return bool(self._thread and self._thread.is_alive())

    def view(self) -> dict:
        """What the panel shows. Anchors are reported by size, never inlined."""
        with self._lock:
            steps = [{
                "ordinal": s["ordinal"], "tool": s["tool"], "note": s["note"],
                "delay_ms": s["delay_ms"], "frac": s["frac"],
                "has_anchor": bool(s.get("anchor_png")),
            } for s in self.steps]
        return {"running": self.running, "window": self.window, "label": self.label(), "named": bool(self.then),
                
                "seconds": int(time.time() - self.started),
                "stopped_by": self.stopped_by, "steps": steps,
                "max_seconds": MAX_SESSION_S}


_session: Session | None = None
_guard = threading.Lock()


def current() -> Session | None:
    """The live session, else the draft left by one that was stopped.

    A stopped recording used to live only in this variable, so a restart, a
    DISCARD or a hidden panel lost what the person had just demonstrated.
    """
    global _session
    if _session is None and DRAFT.exists():
        try:
            _session = Session.from_draft(json.loads(DRAFT.read_text(encoding="utf-8")))
        except Exception as exc:
            logger.warning("recorder: unreadable draft ignored: %s", exc)
    return _session


def _forget_draft() -> None:
    try:
        DRAFT.unlink()
    except OSError:
        pass


# ── api ───────────────────────────────────────────────────────────────────────
@routes.get("/api/pc/record")
async def api_state(request: web.Request) -> web.Response:
    if not available():
        return web.json_response({"available": False, "running": False, "steps": [],
                                  "why": "Recording needs PC control and the learning and screen tools: "
                                         "Settings > PC control & learning installs both."})
    s = current()
    return web.json_response({"available": True, "exists": bool(s), **(s.view() if s else
                              {"running": False, "steps": [], "seconds": 0})})


LAST_SAVED: dict = {}          # the routine saved most recently, so "call it ..." has something to rename


def begin(app: str = "", then: str = "") -> dict:
    """Start a recording, and say what is now being recorded.

    Shared by the page and by TALK: being asked to learn something in the middle
    of a conversation is the moment recording is most wanted, and two ways of
    starting it would be two sets of bugs.
    """
    global _session
    if not available():
        raise RuntimeError("recording is not available on this machine")
    with _guard:
        if _session and _session.running:
            raise RuntimeError("a recording is already running")
        _forget_draft()
        _session = Session()
        _session.app, _session.then = str(app or ""), str(then or "")
        _session.start()
    logger.info("recorder: started")
    return _session.view()


@routes.post("/api/pc/record/start")
async def api_start(request: web.Request) -> web.Response:
    try:
        return web.json_response(begin())
    except RuntimeError as exc:
        if "already running" in str(exc):
            raise web.HTTPConflict(text=str(exc))
        raise web.HTTPPreconditionRequired(text=str(exc))


@routes.post("/api/pc/record/stop")
async def api_stop(request: web.Request) -> web.Response:
    s = current()
    if not s:
        raise web.HTTPNotFound(text="nothing is being recorded")
    await __import__("asyncio").to_thread(s.stop, "you")
    s.save_draft()
    logger.info("recorder: stopped after %d step(s)", len(s.steps))
    return web.json_response(s.view())


@routes.post("/api/pc/record/save")
async def api_save(request: web.Request) -> web.Response:
    """Turn the captured steps into a candidate routine."""
    s = current()
    if not s:
        raise web.HTTPNotFound(text="nothing to save")
    if s.running:
        raise web.HTTPConflict(text="stop the recording first")
    body = await request.json()
    from .pc_control import do_intent
    keyed = do_intent(s.app, s.then) if (s.app and s.then) else ""
    intent = str(body.get("intent") or "").strip() or keyed
    title = str(body.get("title") or "").strip() or s.label() or intent
    profile = str(body.get("profile") or "balanced")
    drop = {int(i) for i in (body.get("drop") or [])}
    if not intent:
        raise web.HTTPBadRequest(text="give the routine something to be called by")
    steps = [st for st in s.steps if st["ordinal"] not in drop]
    if not steps:
        raise web.HTTPBadRequest(text="every step was dropped — nothing to save")
    # A recording asked for in words is keyed the way the words are looked up later, so
    # "open the ADHD playlist" finds it. A name typed in the box keeps the typed name.
    if keyed and (not body.get("intent") or str(body.get("intent")).strip() == title):
        intent = keyed
    routine = MR.save_machine_routine(intent, title, s.window, profile, steps)
    LAST_SAVED.clear()
    LAST_SAVED.update(id=routine["id"], title=title, at=time.time())
    logger.info("recorder: saved %s (%d step(s))", intent, len(steps))
    _forget_draft()
    global _session
    with _guard:                       # saved: nothing is left waiting to be saved
        _session = None
    # Recording teaches the hub something; it does not put a square on your home
    # screen. So the whole wiring for a tile that presses this routine is worked
    # out now and left in the proposals list, ready to install on one click.
    # Nothing in the hub produced a proposal before this, which is why that list
    # was permanently empty and said nothing was waiting to be wired in.
    proposal = None
    try:
        from . import proposals as P
        proposal = P.propose({
            "kind": "action_app",
            "name": title or intent,
            "why": f"recorded in {s.window or 'a window'}, {len(steps)} step(s)",
            "from": "recorder",
            "confidence": None,
            "wiring": {"name": title or intent, "server": "",
                       "tools": [{"name": title or intent, "routine": routine["id"]}]},
        })
    except Exception as exc:
        logger.info("recorder: could not offer %s as a tile: %s", intent, exc)
    return web.json_response({"ok": True, "routine": routine, "proposal": proposal, "title": title})


@routes.post("/api/pc/record/discard")
async def api_discard(request: web.Request) -> web.Response:
    global _session
    s = current()
    if s:
        s.stop("discarded")
    with _guard:
        _session = None
    _forget_draft()
    return web.json_response({"ok": True})
