"""What this computer allows the Hub to do, said plainly for Settings: the learning and screen tools, and on a Mac the four
permissions macOS asks for (Accessibility, Screen Recording, Input Monitoring; Automation is asked app by app and cannot be
read in advance). Only looks; never asks macOS to show its prompt.

    GET /api/pc/permissions  ->  {"vision": bool, "mac": bool, "accessibility": bool|None, "screen": bool|None, "input": bool|None}
"""
from __future__ import annotations

import sys

from aiohttp import web

routes = web.RouteTableDef()


def _vision() -> bool:
    try:
        import numpy  # noqa: F401
        import PIL  # noqa: F401
        return True
    except Exception:  # noqa: BLE001
        return False


def status() -> dict:
    out = {"vision": _vision(), "mac": sys.platform == "darwin", "accessibility": None, "screen": None, "input": None}
    if sys.platform != "darwin":
        return out
    try:
        import ApplicationServices as AX
        out["accessibility"] = bool(AX.AXIsProcessTrusted())
    except Exception:  # noqa: BLE001 - PC control (pyobjc) not installed yet: unknown
        pass
    try:
        import Quartz as Q
        if hasattr(Q, "CGPreflightScreenCaptureAccess"):
            out["screen"] = bool(Q.CGPreflightScreenCaptureAccess())
        if hasattr(Q, "CGPreflightListenEventAccess"):
            out["input"] = bool(Q.CGPreflightListenEventAccess())
    except Exception:  # noqa: BLE001
        pass
    return out


@routes.get("/api/pc/permissions")
async def api_permissions(request: web.Request) -> web.Response:
    return web.json_response(status())
