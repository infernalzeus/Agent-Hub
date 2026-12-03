"""The screen protocol on a Mac: the same functions `window_mirror.py` offers on Windows, so the screen mirror panel, the picture kept
for each step of a routine, the routine recorder and PC control's "bring it to the front" work the same on both.

    list_windows()                 [{id, title, exe, w, h, minimised}]   (exe: the app's name on a Mac)
    window_rect(id)                (x, y, w, h) in screen points
    capture(id, max_w, quality)    (jpeg bytes, "image/jpeg")
    click(id, fx, fy)              a left click at a place given as fractions of the window
    type_into(id, text, key, ctrl) text, or one special key (Ctrl means Command here)
    wheel(id, fx, fy, delta)       scroll over a place in the window
    foreground()                   the window in front
    desktop_locked()               the screen is locked
    focus(id)                      bring a window's app to the front

It needs the macOS packages PC control installs (pyobjc), and two permissions macOS asks for once, both for Terminal (the app
the Hub was started from): Accessibility (to click and type) and Screen Recording (to see windows' titles and take pictures).
Without them each function returns nothing rather than half-working.
"""
from __future__ import annotations

import time

_SKIP_OWNERS = {"Window Server", "Dock", "Control Center", "Notification Center", "SystemUIServer", "Spotlight", "WindowManager",
                "TextInputMenuAgent", "Wallpaper"}


def _q():
    import Quartz                                   # installed with PC control (pyobjc)
    return Quartz


def available() -> bool:
    try:
        _q()
        return True
    except Exception:  # noqa: BLE001
        return False


def _infos(on_screen_only: bool = True) -> list:
    Q = _q()
    opts = (Q.kCGWindowListOptionOnScreenOnly if on_screen_only else Q.kCGWindowListOptionAll) | Q.kCGWindowListExcludeDesktopElements
    return list(Q.CGWindowListCopyWindowInfo(opts, Q.kCGNullWindowID) or [])


def _info(wid: int):
    for w in _infos(False):
        if int(w.get("kCGWindowNumber", 0)) == int(wid):
            return w
    return None


def list_windows() -> "list[dict]":
    """Ordinary app windows, front to back: layer 0, not tiny, not the Hub's own browser tab's helpers."""
    if not available():
        return []
    out = []
    for w in _infos(True):
        if int(w.get("kCGWindowLayer", 1)) != 0:
            continue
        owner = str(w.get("kCGWindowOwnerName") or "")
        if not owner or owner in _SKIP_OWNERS:
            continue
        b = w.get("kCGWindowBounds") or {}
        wd, ht = int(b.get("Width", 0)), int(b.get("Height", 0))
        if wd < 120 or ht < 80:
            continue
        title = str(w.get("kCGWindowName") or "").strip()          # empty until Screen Recording is allowed for Terminal
        out.append({"id": int(w["kCGWindowNumber"]), "title": (f"{owner} - {title}" if title and owner.casefold() not in title.casefold() else (title or owner))[:120],
                    "exe": owner, "w": wd, "h": ht, "minimised": False, "pid": int(w.get("kCGWindowOwnerPID", 0))})
    return out


def window_rect(wid: int) -> "tuple[int, int, int, int] | None":
    w = _info(wid) if available() else None
    if not w:
        return None
    b = w.get("kCGWindowBounds") or {}
    return int(b.get("X", 0)), int(b.get("Y", 0)), int(b.get("Width", 0)), int(b.get("Height", 0))


def capture(wid: int, max_w: int = 1000, quality: int = 80) -> "tuple[bytes, str] | None":
    """A picture of one window (even when another is in front of it), scaled to max_w and saved as JPEG."""
    if not available():
        return None
    Q = _q()
    img = Q.CGWindowListCreateImage(Q.CGRectNull, Q.kCGWindowListOptionIncludingWindow, int(wid),
                                    Q.kCGWindowImageBoundsIgnoreFraming | Q.kCGWindowImageNominalResolution)
    if img is None or Q.CGImageGetWidth(img) < 20:
        return None
    data = Q.CFDataCreateMutable(None, 0)
    dest = Q.CGImageDestinationCreateWithData(data, "public.jpeg", 1, None)
    if dest is None:
        return None
    props = {Q.kCGImageDestinationLossyCompressionQuality: max(0.3, min(0.97, quality / 100.0)),
             Q.kCGImageDestinationImageMaxPixelSize: int(max_w)}
    try:
        w, h = Q.CGImageGetWidth(img), Q.CGImageGetHeight(img)
        if w <= max_w:
            props.pop(Q.kCGImageDestinationImageMaxPixelSize)
        elif h > w:                                   # the max size is the longer side; keep the WIDTH at max_w
            props[Q.kCGImageDestinationImageMaxPixelSize] = int(max_w * h / w)
    except Exception:  # noqa: BLE001
        pass
    Q.CGImageDestinationAddImage(dest, img, props)
    if not Q.CGImageDestinationFinalize(dest):
        return None
    return bytes(data), "image/jpeg"


def _post(ev) -> None:
    Q = _q()
    Q.CGEventPost(Q.kCGHIDEventTap, ev)


def _activate_pid(pid: int) -> bool:
    try:
        import AppKit
        app = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(int(pid))
        if app is None:
            return False
        app.unhide()
        return bool(app.activateWithOptions_(AppKit.NSApplicationActivateIgnoringOtherApps))
    except Exception:  # noqa: BLE001
        return False


def focus(wid: int) -> bool:
    w = _info(wid) if available() else None
    if not w:
        return False
    ok = _activate_pid(int(w.get("kCGWindowOwnerPID", 0)))
    time.sleep(0.08)
    return ok


def _point(wid: int, fx: float, fy: float):
    r = window_rect(wid)
    if not r or not (0 <= fx <= 1 and 0 <= fy <= 1):
        return None
    return r[0] + fx * r[2], r[1] + fy * r[3]


def click(wid: int, fx: float, fy: float) -> bool:
    p = _point(wid, fx, fy)
    if not p:
        return False
    Q = _q()
    focus(wid)
    _post(Q.CGEventCreateMouseEvent(None, Q.kCGEventMouseMoved, p, Q.kCGMouseButtonLeft))
    for kind in (Q.kCGEventLeftMouseDown, Q.kCGEventLeftMouseUp):
        _post(Q.CGEventCreateMouseEvent(None, kind, p, Q.kCGMouseButtonLeft))
        time.sleep(0.02)
    return True


_KEYS = {"Enter": 36, "Backspace": 51, "Tab": 48, "Escape": 53, "ArrowLeft": 123, "ArrowUp": 126, "ArrowRight": 124, "ArrowDown": 125,
         "Delete": 117, "Home": 115, "End": 119, "PageUp": 116, "PageDown": 121}
_LETTER = {"a": 0, "c": 8, "v": 9, "x": 7, "z": 6, "s": 1, "f": 3, "l": 37, "t": 17, "w": 13, "r": 15, "n": 45}


def _press(code: int, flags: int = 0) -> None:
    Q = _q()
    for down in (True, False):
        ev = Q.CGEventCreateKeyboardEvent(None, code, down)
        Q.CGEventSetFlags(ev, flags)
        _post(ev)
        time.sleep(0.01)


def type_into(wid: int, text: str = "", key: str = "", ctrl: bool = False) -> bool:
    if not available() or not _info(wid):
        return False
    Q = _q()
    focus(wid)
    if ctrl and len(key) == 1 and key.casefold() in _LETTER:      # Ctrl+C, Ctrl+V ... are Command+C, Command+V here
        _press(_LETTER[key.casefold()], Q.kCGEventFlagMaskCommand)
    elif key in _KEYS:
        _press(_KEYS[key])
    elif not text:
        return False
    for line_no, line in enumerate(text[:8000].split("\n")):
        if line_no:
            _press(36, Q.kCGEventFlagMaskShift)                      # a line break inside a paragraph is Shift+Enter, as on Windows
        for i in range(0, len(line), 16):
            chunk = line[i:i + 16]
            for down in (True, False):
                ev = Q.CGEventCreateKeyboardEvent(None, 0, down)
                Q.CGEventKeyboardSetUnicodeString(ev, len(chunk), chunk)
                _post(ev)
    return True


def wheel(wid: int, fx: float, fy: float, delta: int) -> bool:
    p = _point(wid, fx, fy)
    if not p:
        return False
    Q = _q()
    focus(wid)
    _post(Q.CGEventCreateMouseEvent(None, Q.kCGEventMouseMoved, p, Q.kCGMouseButtonLeft))
    lines = max(-10, min(10, int(delta / 40) or (1 if delta > 0 else -1)))
    _post(Q.CGEventCreateScrollWheelEvent(None, Q.kCGScrollEventUnitLine, 1, lines))
    return True


def foreground() -> int:
    """The front window of the app in front (0 when unknown)."""
    try:
        import AppKit
        front = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
        pid = int(front.processIdentifier()) if front else 0
    except Exception:  # noqa: BLE001
        return 0
    for w in list_windows():
        if w.get("pid") == pid:
            return int(w["id"])
    return 0


def desktop_locked() -> bool:
    try:
        d = _q().CGSessionCopyCurrentDictionary() or {}
        return bool(d.get("CGSSessionScreenIsLocked"))
    except Exception:  # noqa: BLE001
        return False


def screen_points() -> "tuple[float, float]":
    """The main screen's size in points (what clicks use). A screen picture on a Retina Mac is twice that in pixels."""
    try:
        Q = _q()
        b = Q.CGDisplayBounds(Q.CGMainDisplayID())
        return float(b.size.width), float(b.size.height)
    except Exception:  # noqa: BLE001
        return 0.0, 0.0
