"""PC control for a Mac: the macOS twin of the Windows MCP provider the Hub uses on Windows.

A small MCP server (stdio) with the SAME tool names, arguments and text formats as the Windows one (App, Snapshot, Click,
Type, Shortcut, Scroll, Move, Drag, Wait), so everything above it in the Hub (Talk's PC control, routines, the desktop
agent, step-by-step tasks, missions on OpenCode) works unchanged. It reads the screen through macOS's accessibility
interface and clicks and types with ordinary system events.

macOS only lets a program do this after you allow it once: System Settings > Privacy & Security > Accessibility, switch on
the app the Hub was started from (Terminal when you double-click `Agent Hub.command`). Until then every tool answers with
that instruction instead of doing anything. Nothing here can read files, run commands or change settings; it only sees
and presses what a person at the keyboard could.

Run by the Hub as:  <python with mcp + pyobjc> hub/mac_control/server.py
"""
from __future__ import annotations

import re
import subprocess
import time

from mcp.server.fastmcp import FastMCP

import AppKit
import ApplicationServices as AX
import Quartz

mcp = FastMCP("mac-control")

MAX_NODES = 1500
MAX_DEPTH = 30
TIME_BUDGET = 8.0                      # seconds for one snapshot: a huge window is cut short rather than hanging the Hub

_NEED_PERMISSION = ("macOS has not allowed PC control yet. Open System Settings > Privacy & Security > Accessibility and switch "
                    "on Terminal (the app Agent Hub was started from), then try again.")


def _trusted(prompt: bool = False) -> bool:
    try:
        return bool(AX.AXIsProcessTrustedWithOptions({AX.kAXTrustedCheckOptionPrompt: bool(prompt)}))
    except Exception:  # noqa: BLE001
        return bool(AX.AXIsProcessTrusted())


def _require() -> None:
    if not _trusted():
        _trusted(prompt=True)             # macOS shows its own "allow" sheet once
        raise RuntimeError(_NEED_PERMISSION)


# ── reading the accessibility tree ──────────────────────────────────────────────────────────────────────────────────
_ROLE = {
    "AXWindow": "window", "AXButton": "button", "AXTextField": "edit", "AXTextArea": "edit", "AXSearchField": "edit",
    "AXComboBox": "combo box", "AXPopUpButton": "combo box", "AXMenuButton": "button", "AXCheckBox": "check box",
    "AXRadioButton": "radio button", "AXLink": "hyperlink", "AXStaticText": "text", "AXImage": "image", "AXGroup": "group",
    "AXList": "list", "AXTable": "table", "AXOutline": "tree", "AXRow": "list item", "AXCell": "data item", "AXColumn": "group",
    "AXTabGroup": "tab", "AXToolbar": "tool bar", "AXScrollArea": "pane", "AXSplitGroup": "pane", "AXWebArea": "document",
    "AXSlider": "slider", "AXMenuBar": "menu bar", "AXMenuBarItem": "menu item", "AXMenu": "menu", "AXMenuItem": "menu item",
    "AXDisclosureTriangle": "button", "AXIncrementor": "spinner", "AXProgressIndicator": "progress bar", "AXSheet": "window",
    "AXDialog": "window", "AXHeading": "text", "AXLayoutArea": "pane", "AXBrowser": "pane", "AXSegmentedControl": "group",
    "AXRadioGroup": "group", "AXValueIndicator": "thumb", "AXSplitter": "separator", "AXDockItem": "button",
}
_PRESSABLE = {"button", "check box", "radio button", "hyperlink", "menu item", "combo box", "list item", "data item", "edit",
              "slider", "tab item"}
_POSITIONED = _PRESSABLE | {"text", "image", "tab"}


def _attr(el, name):
    try:
        err, val = AX.AXUIElementCopyAttributeValue(el, name, None)
        return val if err == 0 else None
    except Exception:  # noqa: BLE001
        return None


def _actions(el) -> "list[str]":
    try:
        err, names = AX.AXUIElementCopyActionNames(el, None)
        return list(names or []) if err == 0 else []
    except Exception:  # noqa: BLE001
        return []


def _point(v):
    try:
        ok, p = AX.AXValueGetValue(v, AX.kAXValueCGPointType, None)
        return (p.x, p.y) if ok else None
    except Exception:  # noqa: BLE001
        return None


def _size(v):
    try:
        ok, s = AX.AXValueGetValue(v, AX.kAXValueCGSizeType, None)
        return (s.width, s.height) if ok else None
    except Exception:  # noqa: BLE001
        return None


def _center(el):
    p, s = _point(_attr(el, "AXPosition")), _size(_attr(el, "AXSize"))
    if not p or not s or s[0] <= 0 or s[1] <= 0:
        return None
    return max(0, int(p[0] + s[0] / 2)), max(0, int(p[1] + s[1] / 2))


def _name(el, role: str) -> str:
    for key in ("AXTitle", "AXDescription"):
        v = _attr(el, key)
        if isinstance(v, str) and v.strip():
            return v
    if role in ("AXStaticText", "AXTextField", "AXTextArea", "AXSearchField", "AXHeading", "AXCell", "AXRow"):
        v = _attr(el, "AXValue")
        if isinstance(v, str) and v.strip():
            return v
    for key in ("AXHelp", "AXRoleDescription" if role in ("AXButton",) else ""):
        v = _attr(el, key) if key else None
        if isinstance(v, str) and v.strip():
            return v
    return ""


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip()[:120]


def _spin(seconds: float) -> None:
    """Wait while letting macOS deliver its notifications. A plain sleep left NSWorkspace's list of running apps stale in this
    process (it has no run loop of its own), so an app that had opened was never seen and every open waited the full 20 s."""
    AppKit.NSRunLoop.currentRunLoop().runUntilDate_(AppKit.NSDate.dateWithTimeIntervalSinceNow_(seconds))


def _app_by_name(name: str):
    want = re.sub(r"[^a-z0-9]", "", (name or "").casefold())
    best = None
    _spin(0.01)
    for app in AppKit.NSWorkspace.sharedWorkspace().runningApplications():
        if app.activationPolicy() != AppKit.NSApplicationActivationPolicyRegular:
            continue
        nm = re.sub(r"[^a-z0-9]", "", str(app.localizedName() or "").casefold())
        if nm == want:
            return app
        if want and (want in nm or nm in want) and best is None:
            best = app
    return best


def _windows_of(app) -> "list[tuple[object, str, bool]]":
    el = AX.AXUIElementCreateApplication(app.processIdentifier())
    try:
        AX.AXUIElementSetMessagingTimeout(el, 1.0)
    except Exception:  # noqa: BLE001
        pass
    out = []
    for w in _attr(el, "AXWindows") or []:
        title = _clean(_attr(w, "AXTitle") or "")
        app_name = str(app.localizedName() or "")
        label = title if app_name.casefold() in title.casefold() else (f"{app_name} - {title}" if title else app_name)
        out.append((w, label, bool(_attr(w, "AXMinimized"))))
    return out


def _walk(el, depth: int, lines: "list[str]", state: dict) -> None:
    if state["n"] >= MAX_NODES or depth > MAX_DEPTH or time.time() > state["deadline"]:
        return
    role_raw = str(_attr(el, "AXRole") or "")
    sub = str(_attr(el, "AXSubrole") or "")
    role = _ROLE.get(role_raw)
    if role_raw == "AXRadioButton" and sub == "AXTabButton":
        role = "tab item"
    children = _attr(el, "AXChildren") or []
    if role:
        name = _clean(_name(el, role_raw))
        acts = _actions(el)
        clickable = "AXPress" in acts or role in _PRESSABLE
        pos = _center(el) if role in _POSITIONED or clickable else None
        if name or pos or children:
            flags = " [action: click]" if clickable and pos else ""
            if _attr(el, "AXFocused") is True:
                flags += " [focused]"
            if role_raw == "AXCheckBox":
                v = _attr(el, "AXValue")
                flags += f" [toggle:{'on' if v in (1, True) else 'off'}]"
            coords = f"({pos[0]}, {pos[1]}) " if pos else ""
            lines.append("    " * depth + f'{coords}{role} "{name.replace(chr(34), chr(39))}"{flags}')
            state["n"] += 1
            depth += 1
    for c in children:
        _walk(c, depth, lines, state)


@mcp.tool(name="Snapshot")
def snapshot(use_vision: bool = False, use_ui_tree: bool = True) -> str:
    """The open windows and the controls of the window in front, each with its centre on screen."""
    _require()
    front = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
    head = ["Focused App: " + str(front.localizedName() if front else ""), "Opened Windows:",
            f"{'Name':<60}  Depth  Status"]
    front_windows = []
    for app in AppKit.NSWorkspace.sharedWorkspace().runningApplications():
        if app.activationPolicy() != AppKit.NSApplicationActivationPolicyRegular:
            continue
        for i, (w, label, mini) in enumerate(_windows_of(app)):
            head.append(f"{label:<60}  {i}  {'Minimized' if mini else 'Normal'}")
            if front is not None and app.processIdentifier() == front.processIdentifier() and not mini:
                front_windows.append((w, label))
    if not use_ui_tree:
        return "\n".join(head)
    lines = ["UI Tree:"]
    state = {"n": 0, "deadline": time.time() + TIME_BUDGET}
    for w, label in front_windows[:2]:
        lines.append(f'window "{label.replace(chr(34), chr(39))}"')
        for c in _attr(w, "AXChildren") or []:
            _walk(c, 1, lines, state)
    if state["n"] >= MAX_NODES or time.time() > state["deadline"]:
        lines.append("(the window has more controls than were read)")
    return "\n".join(head + lines)


# ── apps ─────────────────────────────────────────────────────────────────────────────────────────────────────────────
def _activate(app) -> None:
    app.activateWithOptions_(AppKit.NSApplicationActivateIgnoringOtherApps | AppKit.NSApplicationActivateAllWindows)
    app.unhide()


@mcp.tool(name="App")
def app(mode: str = "launch", name: str = "", window_loc: "list[int] | None" = None, window_size: "list[int] | None" = None) -> str:
    """Open an app by name (launch), bring it to the front (switch), or nothing for resize."""
    name = (name or "").strip()
    if not name:
        return "Tell me which app."
    if mode == "resize":
        return f"{name}: resizing is not supported on a Mac."
    running = _app_by_name(name)
    if running is not None:
        _activate(running)
        return f"{running.localizedName()} launched."
    if mode == "switch":
        return f"{name} is not open."
    r = subprocess.run(["open", "-a", name], capture_output=True, text=True, timeout=20)
    if r.returncode:
        return f"{name} not found in Applications."
    for _ in range(80):                                   # up to 20 s for a cold start
        _spin(0.25)
        running = _app_by_name(name)
        if running is not None and (running.isFinishedLaunching()):
            _activate(running)
            return f"{running.localizedName()} launched."
    return f"Launching {name} sent, but window not detected yet."


# ── mouse and keyboard ───────────────────────────────────────────────────────────────────────────────────────────────
_BUTTON = {"left": (Quartz.kCGEventLeftMouseDown, Quartz.kCGEventLeftMouseUp, Quartz.kCGMouseButtonLeft),
           "right": (Quartz.kCGEventRightMouseDown, Quartz.kCGEventRightMouseUp, Quartz.kCGMouseButtonRight),
           "middle": (Quartz.kCGEventOtherMouseDown, Quartz.kCGEventOtherMouseUp, Quartz.kCGMouseButtonCenter)}


def _post(ev) -> None:
    Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)


def _move_to(x: float, y: float) -> None:
    _post(Quartz.CGEventCreateMouseEvent(None, Quartz.kCGEventMouseMoved, (x, y), Quartz.kCGMouseButtonLeft))


def _click(x: float, y: float, button: str = "left", clicks: int = 1) -> None:
    down, up, btn = _BUTTON.get(button, _BUTTON["left"])
    _move_to(x, y)
    time.sleep(0.03)
    for n in range(1, max(1, int(clicks)) + 1):
        for kind in (down, up):
            ev = Quartz.CGEventCreateMouseEvent(None, kind, (x, y), btn)
            Quartz.CGEventSetIntegerValueField(ev, Quartz.kCGMouseEventClickState, n)
            _post(ev)
            time.sleep(0.02)


@mcp.tool(name="Click")
def click(loc: "list[int]", button: str = "left", clicks: int = 1) -> str:
    """Click at a point on the screen."""
    _require()
    x, y = int(loc[0]), int(loc[1])
    if int(clicks) == 0:
        _move_to(x, y)
        return f"Moved to ({x},{y})."
    _click(x, y, button, clicks)
    return f"{button.capitalize()} clicked at ({x},{y})."


@mcp.tool(name="Move")
def move(loc: "list[int]") -> str:
    """Move the mouse to a point."""
    _require()
    _move_to(int(loc[0]), int(loc[1]))
    return f"Moved to ({int(loc[0])},{int(loc[1])})."


@mcp.tool(name="Drag")
def drag(loc: "list[int]", from_loc: "list[int] | None" = None) -> str:
    """Drag from the current mouse position (or from_loc) to a point."""
    _require()
    start = from_loc or list(Quartz.CGEventGetLocation(Quartz.CGEventCreate(None)))
    x0, y0, x1, y1 = float(start[0]), float(start[1]), float(loc[0]), float(loc[1])
    _post(Quartz.CGEventCreateMouseEvent(None, Quartz.kCGEventLeftMouseDown, (x0, y0), Quartz.kCGMouseButtonLeft))
    for i in range(1, 11):
        _post(Quartz.CGEventCreateMouseEvent(None, Quartz.kCGEventLeftMouseDragged, (x0 + (x1 - x0) * i / 10, y0 + (y1 - y0) * i / 10), Quartz.kCGMouseButtonLeft))
        time.sleep(0.02)
    _post(Quartz.CGEventCreateMouseEvent(None, Quartz.kCGEventLeftMouseUp, (x1, y1), Quartz.kCGMouseButtonLeft))
    return f"Dragged to ({int(x1)},{int(y1)})."


# US-layout key codes (the physical keys; the system maps them to the active layout for shortcuts).
_KEY = {"a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9, "b": 11, "q": 12, "w": 13, "e": 14, "r": 15,
        "y": 16, "t": 17, "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23, "=": 24, "9": 25, "7": 26, "-": 27, "8": 28, "0": 29,
        "]": 30, "o": 31, "u": 32, "[": 33, "i": 34, "p": 35, "l": 37, "j": 38, "'": 39, "k": 40, ";": 41, "\\": 42, ",": 43,
        "/": 44, "n": 45, "m": 46, ".": 47, "`": 50,
        "enter": 36, "return": 36, "tab": 48, "space": 49, "backspace": 51, "delete": 117, "del": 117, "esc": 53, "escape": 53,
        "left": 123, "right": 124, "down": 125, "up": 126, "home": 115, "end": 119, "pageup": 116, "pagedown": 121,
        "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97, "f7": 98, "f8": 100, "f9": 101, "f10": 109, "f11": 103, "f12": 111}
# A shortcut written for Windows means the same thing here: Ctrl and the Windows key are Command on a Mac, Alt is Option.
_MOD = {"ctrl": Quartz.kCGEventFlagMaskCommand, "control": Quartz.kCGEventFlagMaskCommand, "cmd": Quartz.kCGEventFlagMaskCommand,
        "command": Quartz.kCGEventFlagMaskCommand, "win": Quartz.kCGEventFlagMaskCommand, "meta": Quartz.kCGEventFlagMaskCommand,
        "alt": Quartz.kCGEventFlagMaskAlternate, "option": Quartz.kCGEventFlagMaskAlternate,
        "shift": Quartz.kCGEventFlagMaskShift, "macctrl": Quartz.kCGEventFlagMaskControl}


def _press(code: int, flags: int = 0) -> None:
    for down in (True, False):
        ev = Quartz.CGEventCreateKeyboardEvent(None, code, down)
        Quartz.CGEventSetFlags(ev, flags)
        _post(ev)
        time.sleep(0.015)


def _type_text(text: str) -> None:
    for i in range(0, len(text), 16):                    # macOS takes at most about 20 characters per event
        chunk = text[i:i + 16]
        for down in (True, False):
            ev = Quartz.CGEventCreateKeyboardEvent(None, 0, down)
            Quartz.CGEventKeyboardSetUnicodeString(ev, len(chunk), chunk)
            _post(ev)
        time.sleep(0.01)


@mcp.tool(name="Shortcut")
def shortcut(shortcut: str = "", keys: "list[str] | None" = None, loc: "list[int] | None" = None) -> str:
    """Press a key or a key combination, e.g. "enter", "ctrl+l" (Ctrl means Command on a Mac), "alt+tab". A recorded step sends keys=[...]."""
    _require()
    shortcut = shortcut or "+".join(keys or [])
    parts = [p.strip().casefold() for p in re.split(r"\+", shortcut or "") if p.strip()]
    parts = [{"cmd": "cmd", "esc": "esc"}.get(p, p) for p in parts]
    if not parts:
        return "No key given."
    flags = 0
    for p in parts[:-1]:
        flags |= _MOD.get(p, 0)
    key = parts[-1]
    if key == "tab" and flags == Quartz.kCGEventFlagMaskAlternate:
        flags = Quartz.kCGEventFlagMaskCommand          # Alt+Tab (switch app) is Command+Tab here
    if key not in _KEY:
        raise RuntimeError(f"unknown key {key!r}")
    _press(_KEY[key], flags)
    return f"Pressed {shortcut}."


@mcp.tool(name="Type")
def type_(text: str, loc: "list[int] | None" = None, clear: bool = False, press_enter: bool = False, caret_position: str = "idle") -> str:
    """Type text, optionally clicking a field first and clearing it."""
    _require()
    if loc:
        _click(int(loc[0]), int(loc[1]))
        time.sleep(0.15)
    if clear:
        _press(_KEY["a"], Quartz.kCGEventFlagMaskCommand)
        _press(_KEY["backspace"])
    _type_text(str(text or ""))
    if press_enter:
        _press(_KEY["enter"])
    return f"Typed {str(text or '')[:60]!r}."


@mcp.tool(name="Scroll")
def scroll(loc: "list[int] | None" = None, type: str = "vertical", direction: str = "down", wheel_times: int = 1) -> str:
    """Scroll at a point (or where the mouse is)."""
    _require()
    if loc:
        _move_to(int(loc[0]), int(loc[1]))
    n = max(1, int(wheel_times)) * 3
    dy = -n if direction == "down" else n if direction == "up" else 0
    dx = -n if direction == "right" else n if direction == "left" else 0
    ev = Quartz.CGEventCreateScrollWheelEvent(None, Quartz.kCGScrollEventUnitLine, 2, dy, dx)
    _post(ev)
    return f"Scrolled {direction}."


@mcp.tool(name="Wait")
def wait(duration: float = 1.0) -> str:
    """Wait a moment."""
    time.sleep(max(0.0, min(float(duration), 30.0)))
    return f"Waited {duration} s."


if __name__ == "__main__":
    mcp.run()
