"""Frontend: menu page, offline page, service worker, favicons + routing."""
from __future__ import annotations

import base64
import hashlib
import json
import re
from pathlib import Path

from aiohttp import web

from .config import APPS, SHORTCUTS, HERE
from . import runtime as RT
from .voice_widget import TALK_BUTTON, widget as _widget

_WIDGET = _widget(True)      # conversation popover + orbs, built once
_PICKER = (Path(__file__).parent / "static" / "picker.js").read_text(encoding="utf-8")
_MARK_JS = (Path(__file__).parent / "static" / "agent-hub-mark.min.js").read_text(encoding="utf-8")
_HOME_PANELS_JS = (Path(__file__).parent / "static" / "home-panels.js").read_text(encoding="utf-8")
_PHONE_CSS = (Path(__file__).parent / 'static' / 'phone-ui.css').read_text(encoding='utf-8')
_BLOCK_CSS = (Path(__file__).parent / "static" / "hub-blocks.css").read_text(encoding="utf-8")
# Include the shared local stylesheet in both existing script payloads, so the existing content hash covers it too.
_BLOCKS_JS = ("(function(){if(document.getElementById('hub-blocks-css'))return;var s=document.createElement('style');"
              "s.id='hub-blocks-css';s.textContent=" + json.dumps(_BLOCK_CSS) + ";document.head.appendChild(s);})();\n"
              + (Path(__file__).parent / "static" / "hub-blocks.js").read_text(encoding="utf-8"))
_HAND_JS = "\n".join((Path(__file__).parent / "static" / n).read_text(encoding="utf-8") for n in ("hand-gestures.js", "hand-tracker.js", "hand-board.js"))
_HOME_BOARD_JS = (_BLOCKS_JS + "\n" + _HAND_JS + "\n" + (Path(__file__).parent / "static" / "home-board-motion.js").read_text(encoding="utf-8") + "\n"
                  + (Path(__file__).parent / "static" / "home-board-controls.js").read_text(encoding="utf-8") + "\n"
                  + (Path(__file__).parent / "static" / "home-board-nav.js").read_text(encoding="utf-8") + "\n"
                  + (Path(__file__).parent / "static" / "home-board-view.js").read_text(encoding="utf-8") + "\n"
                  + (Path(__file__).parent / "static" / "home-board.js").read_text(encoding="utf-8"))
def _agent_names_json() -> str:
    """id -> [name, designation] for the landing page, from the one place that holds them."""
    import json as _json
    from .agent_knowledge import AGENT_NAMES
    return _json.dumps(AGENT_NAMES)


def _png_uri(name: str) -> str:
    import base64 as _b64
    return "data:image/png;base64," + _b64.b64encode((Path(__file__).parent / "static" / "agent-art" / name).read_bytes()).decode("ascii")


def _smith_still_uri() -> str:
    """The plain outline, small: what the landing page swaps in at ENTER. No animated vector anywhere."""
    return _png_uri("smith-portrait.png")


def _smith_lit_uri() -> str:
    """The same picture at the peak of his pulse (digits and tie lit): faded over the outline while he listens or answers."""
    return _png_uri("smith-portrait-lit.png")


def _smith_data_uri() -> str:
    """Smith for the landing page, inside the page itself: the plain outline as a small PNG (cheap to draw, no request, nothing to fail while the Hub is down)."""
    return _png_uri("smith-portrait.png")


_WAKE_JS = (_BLOCKS_JS + "\n" + (Path(__file__).parent / "static" / "voice-fx.js").read_text(encoding="utf-8") + "\n"
            + (Path(__file__).parent / "static" / "wake.js").read_text(encoding="utf-8").replace("__SMITH_PNG__", _smith_data_uri()).replace("__SMITH_STILL__", _smith_still_uri()).replace("__SMITH_LIT__", _smith_lit_uri()).replace("__AGENT_NAMES__", _agent_names_json()))
_DEPTH_LIFT_SOURCE = (Path(__file__).parent / "static" / "depth-lift.js").read_text(encoding="utf-8")
# The build id decides when a long-lived host page must be replaced. It covers everything a retained view can have
def _own_source() -> str:
    """This file's own text, for the build id. A frozen installer carries it compiled, not as a file, so reading it crashed the installed Hub at start (the 0.2.0 installer test found it);
    there the id is built from the pages' other parts, which change with every release."""
    try:
        return Path(__file__).read_text(encoding="utf-8")
    except OSError:
        return ""


# cached - this file (both pages), the mark and the controller - not just the controller, so a mark- or page-only
# update can no longer leave an old landing/Home alive inside a host that still thinks it is current.
_DEPTH_LIFT_BUILD = hashlib.sha256(
    (_PHONE_CSS + "\0" + _DEPTH_LIFT_SOURCE + "\0" + _MARK_JS + "\0" + _WAKE_JS + "\0" + _HOME_PANELS_JS + "\0" + _HOME_BOARD_JS + "\0" + _own_source()).encode()).hexdigest()[:16]
_DEPTH_LIFT_JS = _DEPTH_LIFT_SOURCE.replace("__DL_BUILD__", _DEPTH_LIFT_BUILD)
# Retire old midpoint-resume tickets. The whole turn now finishes before navigation.
_DL_ARRIVE = """<script>
window.__hubViewStatus=null;window.__hubViewSuspended=false;window.__hubSawUp=false;
window.__hubTiming=[];
window.__hubTrace=function(name,data){try{if(window.frameElement&&parent.__hubTrace){parent.__hubTrace(name,data);return;}}catch(e){}var copy=data?JSON.parse(JSON.stringify(data)):{};window.__hubTiming.push({at:performance.timeOrigin+performance.now(),name:name,data:copy});if(window.__hubTiming.length>128)window.__hubTiming.shift();};
try{if(!window.frameElement){var upgrade=JSON.parse(sessionStorage.getItem('agenthub:dl-upgrade')||'null');sessionStorage.removeItem('agenthub:dl-upgrade');if(upgrade&&Date.now()-upgrade.at<30000){window.__hubLastBuildFallback=true;window.__hubTrace('build-mismatch-fallback',upgrade);}}}catch(e){}
try{if(!window.frameElement){var previousExit=JSON.parse(sessionStorage.getItem('agenthub:transition-exit')||'null');sessionStorage.removeItem('agenthub:transition-exit');if(previousExit&&Date.now()-previousExit.at<60000){window.__hubPreviousTransitionExit=previousExit;window.__hubTrace('previous-transition-exit',previousExit);}}}catch(e){}
window.__hubPhone=function(){try{return matchMedia('(pointer:coarse)').matches&&Math.min(screen.width,screen.height)<=500;}catch(e){return false;}};
try{document.documentElement.classList.toggle('hub-phone',window.__hubPhone());}catch(e){}      // one class for every phone rule, either way up: a touch screen whose short side is 500 px or less
window.__hubDebugLine=function(){try{var d=window.frameElement&&parent.DepthLift?parent.DepthLift:window.DepthLift;return d&&d.debugLine?d.debugLine():'transition controller loading';}catch(e){return 'transition controller unavailable';}};
document.addEventListener('DOMContentLoaded',function(){if(!/debug/.test(location.hash)||document.getElementById('wake-btn'))return;var p=document.createElement('pre');p.id='hub-transition-debug';p.style.cssText='position:fixed;left:6px;right:6px;bottom:6px;z-index:9999;padding:6px;background:rgba(0,0,0,.85);color:#9fffd0;font:10px monospace;white-space:pre-wrap;pointer-events:none';document.body.appendChild(p);setInterval(function(){p.textContent=window.__hubDebugLine()},1000);});
// Page-owned tasks have stable handles and can suspend without destroying a view.
(function(){
 var raw={timeout:window.setTimeout,interval:window.setInterval,clearT:window.clearTimeout,clearI:window.clearInterval,raf:window.requestAnimationFrame,cancel:window.cancelAnimationFrame};window.__hubNativeTasks=raw;
 var jobs=new Map(),next=1,paused=false,stopped=false,animations=[];
 function disarm(j){if(j.native==null)return;(j.kind==='raf'?raw.cancel:j.kind==='interval'?raw.clearI:raw.clearT).call(window,j.native);j.native=null;}
 function arm(j){if(paused||stopped)return;var run=function(t){j.native=null;if(j.kind!=='interval')jobs.delete(j.id);else j.due=Date.now()+j.delay;if(typeof j.fn==='function')j.fn.apply(window,j.kind==='raf'?[t]:j.args);else window.eval(j.fn);};j.due=Date.now()+j.remaining;
  if(j.kind==='raf')j.native=raw.raf.call(window,run);
  else if(j.kind==='interval')j.native=raw.interval.call(window,function(){j.due=Date.now()+j.delay;if(typeof j.fn==='function')j.fn.apply(window,j.args);else window.eval(j.fn);},j.delay);
  else j.native=raw.timeout.call(window,run,j.remaining);
 }
 function add(kind,fn,ms,args){var j={id:next++,kind:kind,fn:fn,args:args||[],delay:Math.max(0,Number(ms)||0),remaining:Math.max(0,Number(ms)||0),native:null};jobs.set(j.id,j);arm(j);return j.id;}
 function clear(id){var j=jobs.get(id);if(j){disarm(j);jobs.delete(id);}}
 window.setTimeout=function(fn,ms){return add('timeout',fn,ms,Array.prototype.slice.call(arguments,2));};
 window.setInterval=function(fn,ms){return add('interval',fn,ms,Array.prototype.slice.call(arguments,2));};
 window.requestAnimationFrame=function(fn){return add('raf',fn,0);};window.clearTimeout=window.clearInterval=window.cancelAnimationFrame=clear;
 window.__hubPageTasks={pause:function(){if(paused||stopped)return;paused=true;window.__hubViewGeneration=(window.__hubViewGeneration||0)+1;window.__hubViewSuspended=true;jobs.forEach(function(j){j.remaining=Math.max(0,j.due-Date.now());disarm(j);});animations=document.getAnimations().filter(function(a){return a.playState==='running'});animations.forEach(function(a){a.pause();});},
 resume:function(){if(stopped)return;paused=false;window.__hubViewSuspended=false;jobs.forEach(arm);animations.forEach(function(a){try{a.play()}catch(e){}});animations=[];},
 stop:function(){if(stopped)return;stopped=true;window.__hubViewGeneration=(window.__hubViewGeneration||0)+1;jobs.forEach(disarm);jobs.clear();animations=[];window.setTimeout=raw.timeout;window.setInterval=raw.interval;window.clearTimeout=raw.clearT;window.clearInterval=raw.clearI;window.requestAnimationFrame=raw.raf;window.cancelAnimationFrame=raw.cancel;},
 stats:function(){var kinds={timeout:0,interval:0,raf:0};jobs.forEach(function(j){kinds[j.kind]++});return {paused:paused,stopped:stopped,jobs:kinds};}};
 window.__hubSuspendView=function(permanent){if(window.__hubWake&&__hubWake.stop)__hubWake.stop();if(window.__hubReleaseMic)__hubReleaseMic();if(permanent)window.__hubPageTasks.stop();else window.__hubPageTasks.pause();};
 window.__hubResumeView=function(){window.__hubPageTasks.resume();if(window.__hubRefreshView)window.__hubRefreshView();};
})();
// Secondary page work must not compete with the two live pages and cube turn.
window.__hubWaitForTransition=async function(){
 var until=performance.now()+3500;
 while(window.DepthLift&&DepthLift.isBusy&&DepthLift.isBusy()&&performance.now()<until){await new Promise(function(resolve){setTimeout(resolve,60);});}
};
window.__hubSetViewStatus=function(value){if(window.__hubViewSuspended)return;window.__hubViewStatus=value;try{if(window.frameElement&&parent.DepthLift&&parent.DepthLift.viewStatus)parent.DepthLift.viewStatus(window,value);}catch(e){}};
try{sessionStorage.removeItem('agenthub:depth-lift:v2');}catch(e){}
</script>"""

routes = web.RouteTableDef()


def _build_favicon_svg() -> str:
    """Self-contained circular favicon.

    The raster is inlined as a data: URI rather than referenced via
    `<image href="/favicon.png">`: browsers render SVG favicons in a sandbox
    that does NOT fetch external resources, so an external href silently fails
    and the tab shows no icon at all. A small 64x64 embedded PNG keeps the SVG
    tiny (the source favicon.png is multi-MB).
    """
    small = HERE / "favicon-64.png"
    full = HERE / "favicon.png"
    data = (small.read_bytes() if small.exists()
            else full.read_bytes() if full.exists() else b"")
    b64 = base64.b64encode(data).decode("ascii")
    return (
        '<svg viewBox="0 0 64 64" xmlns="http://www.w3.org/2000/svg">'
        '<defs><clipPath id="c"><circle cx="32" cy="32" r="32"/></clipPath></defs>'
        f'<image href="data:image/png;base64,{b64}" x="0" y="0" width="64" height="64" '
        'clip-path="url(#c)" preserveAspectRatio="xMidYMid meet"/>'
        '</svg>'
    )


_FAVICON_SVG = _build_favicon_svg()

# ── Offline fallback (served by the service worker when Hub is unreachable) ───

_OFFLINE_HTML = """\
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover">
<meta name="color-scheme" content="dark">
__DL_ARRIVE__
<meta name="theme-color" content="#080c28">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<title>AGENT HUB — Dormant</title>
<script>
// Choose the device layout before first paint, not after the mark has loaded.
(function(){var p=navigator.userAgentData&&navigator.userAgentData.platform;
if(p?p!=='Windows':!/Windows/i.test(navigator.userAgent))document.documentElement.classList.add('external-device');
if(/iPad|iPhone|iPod/.test(navigator.userAgent)||(navigator.platform==='MacIntel'&&navigator.maxTouchPoints>1))document.documentElement.classList.add('safari-starting');})();
</script>
<style>
*{box-sizing:border-box;margin:0;padding:0}
:root{
  --accent:#00e676;
  --text:rgba(0,230,118,0.90);--text-muted:rgba(0,230,118,0.52);--text-faint:rgba(0,230,118,0.30);
}
html{height:100%;min-height:100dvh;background:linear-gradient(150deg,#080c28 0%,#0d1050 45%,#18095c 100%) fixed}
html,body{min-height:100%;min-height:100dvh;font-family:'Outfit',system-ui,sans-serif;color:var(--text);
  display:flex;align-items:center;justify-content:center;
  padding:env(safe-area-inset-top) env(safe-area-inset-right) env(safe-area-inset-bottom) env(safe-area-inset-left)}
/* One viewport frame: html must not flex-center a fixed body or add safe-area padding twice. */
html{display:block;padding:0;min-height:0;overflow:hidden}
body{min-height:0;height:100%;}
@supports(height:100svh){body{height:100svh}}
.wrap{text-align:center;padding:12px 8px;flex:none}
.safari-starting .wrap{visibility:hidden;animation:safari-failsafe 0s 2.5s forwards}
@keyframes safari-failsafe{to{visibility:visible}}
/* clip-path forces a true circle (radius < half-width) so NO square edge — top,
   bottom, or corners — can ever show. The soft mask feathers the rim within it. */
.hero-icon{width:220px;height:220px;object-fit:cover;mix-blend-mode:screen;opacity:.97;margin:0 auto 26px;display:block;
  clip-path:circle(47% at 50% 50%);
  -webkit-mask-image:radial-gradient(circle at 50% 50%,#000 86px,transparent 103px);
  mask-image:radial-gradient(circle at 50% 50%,#000 86px,transparent 103px)}
/* Nothing on this page scrolls, so a finger on the globe must turn it, never move the page (Safari included). */
html{overscroll-behavior:none}
body{position:fixed;top:0;left:0;right:0;bottom:0;width:100%;overflow:hidden;overscroll-behavior:none;touch-action:none;
  -webkit-user-select:none;user-select:none;-webkit-touch-callout:none}
/* the mark takes nearly all the room: the screen width less a small margin, or the height left after the
   name, the START button and the message below it; capped so a tablet does not get a giant canvas */
.globe-wrap{--g:min(calc(100vw - 28px),720px,calc(100vh - 375px));position:relative;width:var(--g);height:var(--g);margin:0 auto 22px}
@supports (height:100svh){.globe-wrap{--g:min(calc(100vw - 28px),720px,calc(100svh - 375px))}}
.hero-globe{position:relative;width:100%;height:100%;margin:0}
.hero-globe .hero-icon{width:100%;height:100%;margin:0;visibility:hidden}
.hero-globe.mark-fallback .hero-icon{visibility:visible}
.hero-globe canvas:focus-visible{outline:2px solid #3ba7ff;outline-offset:4px}
.hero-globe{border-radius:50%}
/* Keyboard and screen-reader route to the same switch the background tap uses. */
.shell-key{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}
.shell-key:focus{position:fixed;left:50%;bottom:18px;transform:translateX(-50%);width:auto;height:auto;clip:auto;
  padding:8px 14px;border-radius:8px;border:1px solid #00e676;background:#080c28;color:#00e676;font:12px 'Orbitron',monospace;letter-spacing:1px}
.brand{font-family:'Orbitron',monospace;font-size:22px;font-weight:900;color:var(--accent);
  letter-spacing:6px;text-shadow:0 0 20px rgba(0,230,118,.4)}
.status{font-family:'Orbitron',monospace;font-size:12px;letter-spacing:3px;color:var(--text-faint);margin-top:12px}
.hint{font-size:12.5px;color:var(--text-muted);margin-top:22px;max-width:280px;margin-left:auto;margin-right:auto;line-height:1.55}
.wake-btn{margin-top:26px;font-family:'Orbitron',monospace;font-size:14px;font-weight:700;letter-spacing:2px;
  position:relative;width:210px;height:52px;padding:0;overflow:hidden;border-radius:12px;cursor:pointer;color:#04140b;
  background:linear-gradient(180deg,#00ff8f 0%,#00c766 100%);
  border:1px solid rgba(255,255,255,.35);
  box-shadow:inset 0 1px 0 rgba(255,255,255,.55),0 4px 18px rgba(0,230,118,.45);
  transition:transform .15s,box-shadow .35s,opacity .2s,background .35s,color .35s,border-color .35s}
.wake-btn:hover{box-shadow:inset 0 1px 0 rgba(255,255,255,.65),0 6px 24px rgba(0,230,118,.6)}
.wake-btn:active{transform:scale(.97)}
/* START / STARTING / ENTER are three stacked labels in a fixed-size button that only cross-fade: nothing moves. */
.wake-btn .lab{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;opacity:0;transition:opacity .4s ease}
.wake-btn[data-s="start"] .s-start,.wake-btn[data-s="starting"] .s-starting,.wake-btn[data-s="enter"] .s-enter{opacity:1}
.wake-btn:disabled{opacity:.6;cursor:default}
/* External (non-PC) devices can't start a stopped hub — greyed button, green
   text, no glow, not actionable. Placed after :disabled so it wins on opacity. */
.wake-btn.external{opacity:1;cursor:default;transform:none;color:var(--accent);
  background:linear-gradient(180deg,#3a3f4b 0%,#2a2e39 100%);
  border:1px solid rgba(0,230,118,.28);box-shadow:none}
.wake-btn.external:hover{transform:none;box-shadow:none}
.wake-sub{display:block;min-height:36px;opacity:0;transition:opacity .3s;margin-top:14px;font-family:'Orbitron',monospace;font-size:11px;letter-spacing:1.5px;
  color:var(--text-muted);line-height:1.6;max-width:280px;margin-left:auto;margin-right:auto}
.wake-sub.on{opacity:1}
.globe-wrap .wake-sub{position:absolute;left:50%;bottom:calc(100% + 8px);transform:translateX(-50%);width:max-content;max-width:94vw;min-height:0;margin:0;text-align:center;pointer-events:none;z-index:4;font-size:10.5px;line-height:1.5}
/* 0-100 meter while the Hub starts: it fills, completes, then ENTER fades in in the same place. */
.boot{width:210px;margin:8px auto 0;height:18px;opacity:0;transition:opacity .35s;pointer-events:none}
.boot.on{opacity:1}
.boot .trk{height:4px;border-radius:4px;background:rgba(255,255,255,.1);overflow:hidden}
.boot .trk i{display:block;height:100%;width:0;background:linear-gradient(90deg,#00e676,#3ba7ff);border-radius:4px;transition:width .25s linear;box-shadow:0 0 10px rgba(0,230,118,.6)}
.boot .pc{font:700 10px 'Orbitron',monospace;letter-spacing:2px;color:var(--text-muted);text-align:center;margin-top:5px}
@keyframes lpIn{from{opacity:0;transform:translateY(8px)}to{opacity:1;transform:none}}
.wrap>.brand,.wrap>.status,.wrap>.wake-btn,.wrap>.wake-toggle,.wrap>.wake-sub{animation:lpIn .6s ease both}
.wrap>.status{animation-delay:.08s}.wrap>.wake-btn{animation-delay:.16s}.wrap>.wake-toggle{animation-delay:.24s}.wrap>.wake-sub{animation-delay:.3s}
@media (prefers-reduced-motion:reduce){.wrap>*{animation:none!important}.boot,.boot .trk i{transition:none}}
/* Wake word: off until switched on, shown only while the Hub is live. The panels it raises sit over the page. */
.wake-toggle{display:none;margin:10px auto 0;align-items:center;gap:8px;font-family:'Orbitron',monospace;font-size:9.5px;letter-spacing:1.4px;color:var(--text-muted);
  background:none;border:1px solid rgba(0,230,118,.22);border-radius:99px;padding:8px 14px;min-height:36px;cursor:pointer;transition:border-color .3s,color .3s,background .3s}
.hub-up .wake-toggle{display:inline-flex}
.wake-toggle .dot{width:7px;height:7px;border-radius:50%;background:var(--text-faint);transition:background .3s,box-shadow .3s}
.wake-toggle.on{color:var(--accent);border-color:var(--accent);background:rgba(0,230,118,.08)}
.wake-toggle.on .dot{background:var(--accent);box-shadow:0 0 10px var(--accent);animation:wk-dot 2.4s ease-in-out infinite}
@keyframes wk-dot{50%{opacity:.45}}
@media (prefers-reduced-motion:reduce){.wake-toggle.on .dot{animation:none}}
.status{min-height:16px;transition:opacity .15s}
.status.swap{opacity:0}
.proposal-card{display:flex;align-items:center;gap:9px;border-style:dashed}
.proposal-card .btn{flex:0 0 auto;padding:6px 11px;font-size:10.5px}
.ing-row{display:flex;align-items:center;gap:8px;padding:8px 0;flex-wrap:wrap}
/* Matched to .btn: 40px min-height and a 6px radius, or the INGEST button
   stands ~5px taller than the field beside it with a different corner. */
.ing-row input{flex:1 1 180px;background:var(--bg-deep,#0a0c3e);border:1px solid var(--border-dim,rgba(0,230,118,.22));
  color:var(--ink,#d9ffe9);border-radius:6px;padding:10px 12px;min-height:40px;box-sizing:border-box;
  font:14px Outfit,sans-serif}
.ing-row input:focus{outline:none;border-color:var(--border-bright,rgba(0,230,118,.6))}
</style>
<link rel="stylesheet" href="/theme.css" media="print" onload="this.media='all'">
<!-- Orbitron like every other page, but non-blocking: a render-blocking font link once left a phone on a blank page. -->
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Orbitron:wght@400;700;900&display=swap" media="print" onload="this.media='all'">
</head>
<body>
__SETUP_LINK__
<div class="wrap">
  <div class="globe-wrap">
    <div class="hero-globe" id="dormant-globe"><img class="hero-icon" src="/favicon-256.png" alt="Agent Hub"></div>
  </div>
  <div class="brand">AGENT HUB</div>
  <div class="status">DORMANT</div>
  <button type="button" id="wake-btn" class="wake-btn" data-s="start"><span class="lab s-start">▶ START</span><span class="lab s-starting">STARTING…</span><span class="lab s-enter">▶ ENTER</span></button>
  <button type="button" id="shell-key" class="shell-key" aria-pressed="true">Globe on. Press to switch it off.</button>
  <div class="boot" id="boot" aria-hidden="true"><div class="trk"><i></i></div><div class="pc">0%</div></div>
  <div class="wake-sub" id="wake-sub"></div>
  <button type="button" id="wake-toggle" class="wake-toggle" aria-pressed="false"><span class="dot"></span><span class="t">WAKE WORD · OFF</span></button>
</div>
<div id="wake-stage" aria-live="polite"></div>
<script src="/static/agent-hub-mark.js?v=__MARK_VERSION__"></script>
<script>
(function () {
  // Touch anywhere that is not a control or the globe itself and the shell links up or lets go, with a
  // turquoise ripple from the point touched. The globe and the START button keep their own behaviour.
  var host = document.getElementById('dormant-globe'), key = document.getElementById('shell-key'), on = true, mark = null;
  try { if (localStorage.getItem('agenthub:shell') === 'off') on = false; } catch (e) {}
  try { if (window.AgentHubMark) mark = AgentHubMark.mount(host, {state: 'dormant', touchLock: true, shell: on}); }
  catch (e) { mark = null; }
  if (!mark) host.classList.add('mark-fallback');
  window.dormantGlobe = mark;
  // A globe that has been destroyed, or restored from the page cache, has no pointer listeners: it draws but ignores the pointer (the hover that stopped working after the Hub
  // was closed in the installed app window). Whenever the page comes back to the dormant state, or is shown again from the cache, it is built afresh.
  window.__remountDormant = function () {
    try { if (mark && mark.destroy) mark.destroy(); } catch (e) {}
    try { if (window.AgentHubMark) { host.classList.remove('mark-fallback'); mark = AgentHubMark.mount(host, {state: 'dormant', touchLock: true, shell: on}); } } catch (e) { mark = null; }
    if (!mark) host.classList.add('mark-fallback');
    window.dormantGlobe = mark;
  };
  window.addEventListener('pageshow', function (ev) { if (ev.persisted && window.__remountDormant && !window.__hubViewSuspended) window.__remountDormant(); });
  // Hover readout. The installed app has no address bar, so: triple-click the word under the globe (DORMANT / ONLINE), or add #hover-debug to the address.
  // It shows what the globe really receives: pointer type, events on the globe itself and on the page above it, and WHAT ELSE is under the pointer.
  var dbgOn = false;
  function showHoverDebug() {
    if (dbgOn) return; dbgOn = true;
    var dbg = document.createElement('pre'); dbg.style.cssText = 'position:fixed;left:8px;bottom:8px;z-index:99999;margin:0;padding:8px 10px;background:#000c;color:#0f0;font:11px/1.4 monospace;max-width:92vw;white-space:pre-wrap;pointer-events:none';
    document.body.appendChild(dbg); var ent = 0, mov = 0, ptype = '-', docIn = 0, under = '-';
    host.addEventListener('pointerenter', function (e) { ent++; ptype = e.pointerType; }, true);
    host.addEventListener('pointermove', function (e) { mov++; ptype = e.pointerType; }, true);
    document.addEventListener('pointermove', function (e) { var r = host.getBoundingClientRect(); if (Math.hypot(e.clientX - r.left - r.width / 2, e.clientY - r.top - r.height / 2) < r.width / 2) { docIn++; var t = document.elementFromPoint(e.clientX, e.clientY); under = t ? (t.tagName + (t.id ? '#' + t.id : '') + (t.className && t.className.baseVal === undefined ? '.' + t.className : '')) : 'none'; } }, true);
    var paintDbg = function () { caches.keys().then(function (k) { dbg.textContent = 'mark: ' + (window.AgentHubMark ? 'loaded' : 'MISSING') + ' mounted: ' + !!mark + ' error: ' + (window.__markError || 'none') + NL +
      'canvases in globe: ' + host.querySelectorAll('canvas').length + '  size: ' + host.clientWidth + 'x' + host.clientHeight + NL +
      'pointer type: ' + ptype + '  enter on globe: ' + ent + '  moves on globe: ' + mov + '  moves over globe (page): ' + docIn + NL +
      'under the pointer: ' + under + NL +
      'suspended: ' + window.__hubViewSuspended + '  hidden: ' + document.hidden + '  focus: ' + document.hasFocus() + NL +
      'reduced motion: ' + matchMedia('(prefers-reduced-motion: reduce)').matches + '  hover capable: ' + matchMedia('(hover: hover)').matches + '  coarse: ' + matchMedia('(pointer: coarse)').matches + NL +
      'service worker: ' + (navigator.serviceWorker && navigator.serviceWorker.controller ? 'controlling' : 'none') + '  caches: ' + k.join(', '); }); };
    paintDbg(); setInterval(paintDbg, 700);
  }
  var NL = String.fromCharCode(10);
  if (/hover-debug/.test(location.hash)) showHoverDebug();
  (function () { var tl = document.querySelector('.status'), n = 0, t0 = 0;
    if (tl) tl.addEventListener('click', function () { var now = Date.now(); n = now - t0 < 1500 ? n + 1 : 1; t0 = now; if (n >= 3) showHoverDebug(); }); })();
  // Safari bookmark launch can change its visual viewport after DOM layout.
  // Keep the startup geometry out of view; reveal only after a quiet sizing window.
  if(/iPad|iPhone|iPod/.test(navigator.userAgent)||(navigator.platform==='MacIntel'&&navigator.maxTouchPoints>1)) {
    var started=performance.now(), changed=started, previous='', frame=0;
    function settle(now) {
      var r=host.getBoundingClientRect(),v=window.visualViewport;
      var geometry=[r.x,r.y,r.width,r.height,innerWidth,innerHeight,v&&v.width,v&&v.height,v&&v.offsetLeft,v&&v.offsetTop].join(',');
      if(geometry!==previous){previous=geometry;changed=now;}
      if((now-started>=200&&now-changed>=120)||now-started>=1200)reveal();
      else frame=requestAnimationFrame(settle);
    }
    // The controls are hidden while the viewport settles. Whatever goes wrong while settling (a mark that throws in
    // resize(), a frame callback that never arrives) must never leave START/ENTER hidden: reveal() runs in finally,
    // and a timer that does not depend on animation frames calls it as well.
    var revealTimer=0;
    function reveal() {
      if(revealTimer){clearTimeout(revealTimer);revealTimer=0;}
      frame=0;
      try{if(mark&&mark.resize)mark.resize();}catch(e){window.__markError=window.__markError||('resize: '+(e&&e.message||e));}
      finally{document.documentElement.classList.remove('safari-starting');}
    }
    function resumeMark(){
      if(window.__hubViewSuspended)return;
      if(frame)cancelAnimationFrame(frame);
      document.documentElement.classList.add('safari-starting');
      started=changed=performance.now();previous='';frame=requestAnimationFrame(settle);
      if(revealTimer)clearTimeout(revealTimer);
      revealTimer=setTimeout(reveal,1600);
    }
    function suspendMark(){
      if(frame)cancelAnimationFrame(frame);frame=0;
      if(revealTimer){clearTimeout(revealTimer);revealTimer=0;}
      // A suspended Home Screen app must not retain a wrongly sized visible canvas snapshot.
      document.documentElement.classList.add('safari-starting');
    }
    resumeMark();
    window.addEventListener('pagehide',suspendMark);
    window.addEventListener('pageshow',resumeMark);
    document.addEventListener('visibilitychange',function(){
      if(document.hidden)suspendMark();else resumeMark();
    });
  }

  // #debug on the address shows what this phone is actually doing
  // A page that is killed cannot say why. Leave a note before each touch and clear it on a clean exit; the next
  // load can then tell whether the last one ended badly, and on what.
  var crashed = '', lastNote = '';
  try {
    var was = localStorage.getItem('agenthub:session');
    if (was && was.indexOf('open') === 0) crashed = 'previous page did not close cleanly; last: ' + (localStorage.getItem('agenthub:last') || 'nothing');
    localStorage.setItem('agenthub:session', 'open ' + Date.now());
  } catch (e) {}
  function note(what) { lastNote = what; try { localStorage.setItem('agenthub:last', what + ' @' + new Date().toTimeString().slice(0, 8)); } catch (e) {} }
  function closed() { try { localStorage.setItem('agenthub:session', 'closed ' + Date.now()); } catch (e) {} }
  window.addEventListener('pagehide', closed);
  document.addEventListener('pointerdown', function (e) { note('touch ' + Math.round(e.clientX) + ',' + Math.round(e.clientY)); }, true);
  document.addEventListener('click', function (e) { note('click on ' + ((e.target && (e.target.id || e.target.tagName)) || '?')); }, true);
  window.addEventListener('error', function (e) { window.__markError = window.__markError || ('js: ' + e.message); });
  if (/debug/.test(location.hash)) {
    var box = document.createElement('pre'), t0 = Date.now(), f0 = 0, q0 = null;
    box.style.cssText = 'position:fixed;left:6px;right:6px;bottom:6px;margin:0;padding:6px 8px;z-index:99;border-radius:6px;'
      + 'background:rgba(0,0,0,.75);color:#9fffd0;font:10px/1.4 monospace;white-space:pre-wrap;pointer-events:none';
    document.body.appendChild(box);
    // checked once, and the context handed straight back: one per second exhausted the GPU and killed the page
    var gl = false;
    try { var probe = document.createElement('canvas').getContext('webgl'); gl = !!probe;
      var lose = probe && probe.getExtension('WEBGL_lose_context'); if (lose) lose.loseContext(); } catch (e) {}
    setInterval(function () {
      var st = mark && mark.stats ? mark.stats : {frames: 0, frameMs: 0}, secs = (Date.now() - t0) / 1000;
      var q = mark && mark.globe && mark.globe.getQuaternion ? mark.globe.getQuaternion() : null;
      var angular = q && q0 && secs > 0 ? 2*Math.acos(Math.min(1,Math.abs(q.reduce(function(s,v,i){return s+v*q0[i];},0))))*180/Math.PI/secs : 0; q0=q;
      var fps = secs > 0 ? ((st.frames - f0) / secs).toFixed(1) : '0'; f0 = st.frames; t0 = Date.now();
      box.textContent = [
        'mark: ' + (mark ? mark.getMode() + (mark.isShell() ? ' shell on' : ' shell off') : 'NOT MOUNTED'),
        'globe deg/s ' + angular.toFixed(2) + '  q ' + (q ? q.map(function(v){return v.toFixed(3)}).join(',') : 'unavailable'),
        'draws/s ' + fps + '  ms/frame ' + st.frameMs.toFixed(1) + '  dpr ' + devicePixelRatio + '  ' + innerWidth + 'x' + innerHeight,
        'reduced-motion ' + matchMedia('(prefers-reduced-motion: reduce)').matches + '  webgl ' + !!gl + '  hidden ' + document.hidden,
        'sw ' + !!(navigator.serviceWorker && navigator.serviceWorker.controller) + '  last error: ' + (window.__markError || 'none') + '  poll: ' + (window.__poll || 'none'),
        window.__hubDebugLine(),
        'transition: ' + (window.DepthLift ? 'snapshot-free webgl2=' + !!window.WebGL2RenderingContext + ' last=' + JSON.stringify(DepthLift.last) : 'script missing'),
        'lite (no flip): ' + matchMedia('(pointer: coarse)').matches + '  last touch: ' + (lastNote || 'none'),
        crashed ? 'WARNING ' + crashed : 'previous page closed cleanly',
      ].join('\\n');
    }, 1000);
  }
  function remember(now) {
    on = now;
    try { localStorage.setItem('agenthub:shell', on ? 'on' : 'off'); } catch (e) {}
    key.setAttribute('aria-pressed', String(on));
    key.textContent = on ? 'Globe on. Press to switch it off.' : 'Globe off. Press to switch it on.';
  }
  if (mark) {
    remember(on);
    AgentHubMark.tapToToggle(document, mark, host, {rippleIn: document.body, onToggle: remember, ignore: '#shell-key,#wake-stage,#wake-toggle,#smith-slot',
      onTap: function () { note('toggle'); }});
    key.addEventListener('click', function () { mark.setShell(!mark.isShell()); remember(mark.isShell()); });
  } else key.hidden = true;
})();
</script>
<script>
// Wrapped in a function: the live page writes this page over itself when the hub drops, and its own
// top-level names (statusEl, ...) must not collide with these.
(function () {
// 'up' = the hub answered. 'down' = something answered but not the hub (Tailscale Serve gives 502/503/504 while
// the hub is stopped), so the PC is reachable and the hub is asleep. 'unreachable' = nothing answered at all:
// the phone is off the tailnet, or the PC is off or asleep.
async function probe() {
  try {
    const ctl = new AbortController(), t = setTimeout(() => ctl.abort(), 3000);
    const res = await fetch('/api/status', {cache: 'no-store', signal: ctl.signal});
    clearTimeout(t);
    window.__poll = res.ok ? 'up' : 'http ' + res.status;
    if(!res.ok)window.__hubSawUp=false;
    if(res.ok&&!window.__hubSawUp){window.__hubSawUp=true;window.__hubTrace('first-up-probe');}
    // the service worker answers a dead connection with its own 504 so a page never hangs: that is 'unreachable'
    if (res.status === 504 && res.statusText === 'Agent Hub unreachable') return 'unreachable';
    return res.ok ? 'up' : 'down';
  } catch (err) { window.__hubSawUp=false;window.__poll = 'error: ' + (err && err.message || err); return 'unreachable'; }
}
async function isUp() { return (await probe()) === 'up'; }

// Trigger a custom URL protocol via a hidden iframe: if a handler is registered (on the PC) Windows runs it;
// if not (e.g. on the phone) it fails SILENTLY with no "cannot open page" error.
function triggerProtocol(url) {
  window.__hubTrace('protocol-dispatch',{url:url});
  try {
    const f = document.createElement('iframe');
    f.style.display = 'none';
    f.src = url;
    document.body.appendChild(f);
    setTimeout(() => f.remove(), 1500);
  } catch (e) {}
}

const wakeBtn = document.getElementById('wake-btn');
const wakeSub = document.getElementById('wake-sub');
{ const gw = document.querySelector('.globe-wrap'); if (gw && wakeSub) gw.appendChild(wakeSub); }      // over the orb
const statusLine = document.querySelector('.status');
const setLabel = (state) => wakeBtn.setAttribute('data-s', state);   // start | starting | enter, cross-faded by CSS

// Only the PC can start a stopped hub (the agenthub:// protocol is registered there). The address can't tell us
// the device: PC and phone both load the same tailnet URL, so detect the platform.
function isWindows() {
  const uad = navigator.userAgentData;
  if (uad && uad.platform) return uad.platform === 'Windows';
  return /Windows/i.test(navigator.userAgent);
}
const onPc = isWindows();
let shown = null, starting = false, misses = 0, startTimer = null;

// The landing page is the same on every device: START while the hub is asleep (the PC can start it, a phone
// only sees it greyed), ENTER once it is live. Starting and entering are separate actions.
function enterHub() {
  try { sessionStorage.setItem('agenthub:entered', '1'); } catch (e) {}
  if (window.__hubPhone && window.__hubPhone()) {           // a phone (either way up): no cube show, a short fade, then the dashboard
    document.body.style.transition = 'opacity .18s ease'; document.body.style.opacity = '0';
    setTimeout(() => location.replace('/?enter=1'), 190); return;
  }
  location.replace('/?enter=1');
}

// The meter is an estimate, not a measurement: it climbs toward 92 while the Hub starts, jumps to 100 the moment the Hub
// answers, holds there for a beat, and fades out as ENTER fades in. If the Hub never answers it is withdrawn.
const bootEl = document.getElementById('boot'), bootFill = bootEl.querySelector('i'), bootPc = bootEl.querySelector('.pc');
let bootP = 0, bootT = null;
function bootSet(p) { bootP = p; bootFill.style.width = p + '%'; bootPc.textContent = Math.round(p) + '%'; }
function bootStart() {
  clearInterval(bootT); bootSet(0); bootEl.classList.add('on'); const t0 = Date.now();
  bootT = setInterval(() => { const t = (Date.now() - t0) / 1000; bootSet(Math.max(bootP, 92 * (1 - Math.exp(-t / 9)))); }, 120);
}
function bootDone() {
  if (!bootEl.classList.contains('on')) return;
  clearInterval(bootT); bootSet(100);
  setTimeout(() => bootEl.classList.remove('on'), 700);
}
function bootStop() { clearInterval(bootT); bootEl.classList.remove('on'); }

function startHub() {
  window.__hubTrace('start-tap',{ignored:starting});window.__hubTrace(starting?'ignored':'accepted',{action:'start'});
  if (starting) return;
  starting = true;
  setLabel('starting');
  bootStart();
  wakeBtn.disabled = true;
  // Hand Windows the agenthub:// link: it runs the launcher (.vbs), which starts ONE server (it self-guards
  // via the heartbeat lock, so asking twice is harmless). There is no time-based debounce: the button is
  // disabled while starting, and an earlier 20 s debounce silently swallowed a START pressed soon after a
  // shutdown - it said STARTING and did nothing. A hub that was still stopping can make the first request
  // a no-op, so it is asked again at about 12 s and 32 s.
  triggerProtocol('agenthub://start');
  let n = 0;
  const t = startTimer = setInterval(async () => {
    n += 1;
    if (await isUp()) { clearInterval(t); starting = false; showState('up'); return; }
    if (n === 6 || n === 16) triggerProtocol('agenthub://start');
    if (n > 30) { clearInterval(t); starting = false; setLabel('start'); wakeBtn.disabled = false; bootStop(); }
  }, 2000);
}

const WORDS = {up: 'ONLINE', down: 'DORMANT', unreachable: 'NO SIGNAL'};
function showState(st) {
  if (st === 'unreachable' && onPc) st = 'down';     // the PC itself: nothing to explain, START is the action
  const up = st === 'up';
  if (up) bootDone();
  if (st === shown && wakeBtn.getAttribute('data-s') === (up ? 'enter' : 'start') && wakeBtn.disabled === (!up && !onPc)) return;
  const wasUp = shown === 'up';
  shown = st;
  document.documentElement.classList.toggle('hub-up', up);
  if (wasUp && !up && window.__remountDormant) window.__remountDormant();      // the Hub went away under an open page: a fresh globe that listens to the pointer
  if (window.dormantGlobe && window.dormantGlobe.setState) {
    try { window.dormantGlobe.setState(up ? 'live' : 'dormant'); } catch (e) {}
  }
  statusLine.classList.add('swap');
  setTimeout(() => { statusLine.textContent = WORDS[st]; statusLine.classList.remove('swap'); }, 150);
  setLabel(up ? 'enter' : 'start');
  wakeBtn.classList.toggle('external', !up && !onPc);
  wakeBtn.disabled = !up && !onPc;
  if (up) {
    // ENTER turns the screen over with the Depth Lift, then makes the same change as before; without it, just the change
    wakeBtn.onclick = () => (window.DepthLift ? DepthLift.go('home', enterHub, wakeBtn) : enterHub());
    wakeSub.innerHTML = 'Agent Hub is live. Press ENTER to open your apps.<br>Tap Smith to wake him.';
  } else {
    wakeBtn.onclick = onPc ? startHub : null;
    wakeSub.innerHTML = onPc ? '' : (st === 'unreachable'
      ? "Can't reach your PC.<br>Check Tailscale is on and the PC is awake."
      : 'Agent Hub is dormant.<br>Initiate from PC.');
  }
  wakeSub.classList.toggle('on', up || !onPc);
}

// A tiny request every 3 s, and only while the page is on screen: nothing to poll for a hidden page. A phone
// that was asleep asks again the moment the page comes back. "Unreachable" needs two misses in a row, so one
// slow reply never flashes the warning.
async function pollHub() {
  if (document.hidden || window.__hubViewSuspended) return;
  const generation=window.__hubViewGeneration||0;
  const st = await probe();
  if(window.__hubViewSuspended||generation!==(window.__hubViewGeneration||0))return;
  if (starting) {
    if (st !== 'up') return;
    starting = false;
    if (startTimer) clearInterval(startTimer);
    startTimer = null;
  }
  if (st === 'unreachable') { if (++misses < 2) return; } else misses = 0;
  showState(st);
  window.__hubSetViewStatus({page:'landing',state:shown,at:Date.now()});
}
window.__hubRefreshView=pollHub;
// Wire the visible button immediately; unreachable-probe debounce must not leave START inert.
showState('down');
pollHub();
setInterval(pollHub, 3000);
document.addEventListener('visibilitychange', pollHub);
window.addEventListener('pageshow', pollHub);
})();
</script>
<script>
if(window.__hubDropFade&&!document.hidden&&!matchMedia('(prefers-reduced-motion: reduce)').matches){
 try{document.body.animate([{opacity:0},{opacity:1}],{duration:400});}catch(e){}
}
</script>
<script>__WAKE_JS__</script>
<script>__DEPTH_LIFT__</script>
</body>
</html>
"""

import hashlib as _hashlib
_MARK_VERSION = _hashlib.sha256(_MARK_JS.encode("utf-8")).hexdigest()[:12]
_MARK_URL = "/static/agent-hub-mark.js?v=" + _MARK_VERSION
_OFFLINE_HTML = (_OFFLINE_HTML.replace("__MARK_VERSION__", _MARK_VERSION).replace("__DL_ARRIVE__", _DL_ARRIVE)
                 .replace("__WAKE_JS__", _WAKE_JS).replace("__DEPTH_LIFT__", _DEPTH_LIFT_JS))
_OFFLINE_HTML = _OFFLINE_HTML.replace('</head>', '<style>' + _PHONE_CSS + '</style></head>', 1)
_OFFLINE_HTML = _OFFLINE_HTML.replace('</head>', '<style>.hands-log,.hb-tray,.hb-batch-controls,.hb-right-panel,.hb-map,.hb-log-toggle,.hb-panel-show,.hb-panel-hide,.hb-gizmo,.hb-bar,.hb-viewbar{display:none!important}</style></head>', 1)
_OFFLINE_CACHE = "agent-hub-offline-" + _hashlib.sha1((_OFFLINE_HTML + _MARK_JS).encode("utf-8")).hexdigest()[:10]

_SW_JS = """\
const CACHE_NAME = '__CACHE__';
const OFFLINE_URL = '/offline.html';
const MARK_URL = '__MARK_URL__';
const ESSENTIAL = [OFFLINE_URL];
const OPTIONAL = ['/favicon-256.png', '/favicon.svg', '/theme.css', '/smith-icon.png', MARK_URL];
// Last resort: if the phone has evicted its cache, a navigation still gets a page, never a browser error.
const MINIMAL = `<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1"><title>AGENT HUB - Dormant</title><body style="margin:0;min-height:100vh;display:grid;place-items:center;text-align:center;background:linear-gradient(150deg,#080c28,#0d1050 45%,#18095c);color:#00e676;font:700 14px/1.8 system-ui"><div><div style="font-size:22px;letter-spacing:6px">AGENT HUB</div><div style="opacity:.5;letter-spacing:3px">DORMANT</div><div style="opacity:.6;font-size:11px;letter-spacing:1.5px;margin-top:14px">Agent Hub is dormant.<br>Initiate from PC.</div></div><script>setInterval(function(){fetch('/api/status',{cache:'no-store'}).then(function(r){if(r.ok)location.reload()}).catch(function(){})},5000)<\\/script>`;
function dormantPage() {
  return caches.open(CACHE_NAME).then((c) => c.match(OFFLINE_URL)).then((r) => r || new Response(MINIMAL, {status: 200, headers: {'Content-Type': 'text/html; charset=utf-8'}}));
}

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME)
      .then((cache) => cache.addAll(ESSENTIAL).then(() => Promise.all(OPTIONAL.map((u) => cache.add(u).catch(() => {})))))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

// When the PC is off or asleep nothing answers at all - not even tailscale serve's 502 - and iOS
// can wait a minute or more on an unreachable address. A page waiting on that is a black screen.
const NAV_WAIT_MS = 3000;
function within(promise, ms) {
  return Promise.race([promise, new Promise((resolve, reject) => setTimeout(() => reject(new Error('timeout')), ms))]);
}
function remember(request, response) {
  if (response.ok) { const copy = response.clone(); caches.open(CACHE_NAME).then((c) => c.put(request, copy)).catch(() => {}); }
  return response;
}

self.addEventListener('fetch', (event) => {
  const request = event.request, path = new URL(request.url).pathname;
  const dormantFile = path === OFFLINE_URL || OPTIONAL.some((u) => new URL(u, self.location.origin).pathname === path);

  // Never serve an older script key to a legacy cached page.
  if (path === '/static/agent-hub-mark.js' && new URL(request.url).search !== new URL(MARK_URL, self.location.origin).search) {
    event.respondWith(within(fetch(MARK_URL, {cache: 'no-store'}), NAV_WAIT_MS)
      .then((r) => r.ok ? remember(MARK_URL, r) : Promise.reject(new Error('unreachable')))
      .catch(() => caches.open(CACHE_NAME).then((c) => c.match(MARK_URL)).then((r) => r || new Response('', {status: 504}))));
    return;
  }

  // Opening the app: give the PC NAV_WAIT_MS to answer, then show the dormant page. It keeps
  // checking and switches to the live hub by itself as soon as the PC is back.
  if (request.mode === 'navigate') {
    event.respondWith(
      within(fetch(request), new URL(request.url).searchParams.has('enter') ? 20000 : NAV_WAIT_MS).then((response) => {
        // tailscale serve stays up while Agent Hub itself is down: a dead backend is a 502/503/504
        if (response.ok) return dormantFile ? remember(request, response) : response;
        return caches.open(CACHE_NAME).then((c) => c.match(request)).then((cached) => cached || dormantPage());
      }).catch(() => caches.open(CACHE_NAME).then((c) => c.match(request)).then((cached) => cached || dormantPage()))
    );
    return;
  }

  // The dormant page's own files (its script, stylesheet, icons): from this device's cache at once,
  // refreshed in the background, so they can never hang either. A request that asks for a fresh copy
  // (the live page preparing the dormant page) still goes to the network first.
  if (dormantFile && request.method === 'GET' && request.cache !== 'no-store') {
    event.respondWith(
      caches.open(CACHE_NAME).then((c) => c.match(request)).then((cached) => {
        const fresh = fetch(request).then((response) => remember(request, response));
        if (cached) { fresh.catch(() => {}); return cached; }
        return within(fresh, NAV_WAIT_MS).catch(() => new Response('', {status: 504, statusText: 'Agent Hub unreachable'}));
      })
    );
    return;
  }

  event.respondWith(
    fetch(request).then((response) => {
      if (response.ok) return dormantFile ? remember(request, response) : response;
      return caches.open(CACHE_NAME).then((c) => c.match(request)).then((cached) => cached || response);
    }).catch(() =>
      caches.open(CACHE_NAME).then((c) => c.match(request)).then((cached) => cached || new Response('', {status: 504, statusText: 'Agent Hub unreachable'}))
    )
  );
});
""".replace("__CACHE__", _OFFLINE_CACHE).replace("__MARK_URL__", _MARK_URL)

_HTML = """\
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover">
<meta name="color-scheme" content="dark">
__DL_ARRIVE__
<script>
// A phone opening the live hub lands on the landing page first (ENTER), once per app launch.
(function(){var p=navigator.userAgentData&&navigator.userAgentData.platform;
var pc=p?p==='Windows':/Windows/i.test(navigator.userAgent),done=false;
try{done=sessionStorage.getItem('agenthub:entered')==='1';}catch(e){}
if(!pc&&!done&&!/[?&]enter=1/.test(location.search)&&!/nogate/.test(location.hash))location.replace('/offline.html');})();
</script>
<script src="__MARK_URL__" defer></script>
<meta name="theme-color" content="#080c28">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<title>AGENT HUB</title>
<link rel="icon" type="image/svg+xml" href="/favicon.svg">
<link rel="icon" type="image/png" sizes="64x64" href="/favicon-64.png">
<link rel="icon" type="image/png" sizes="256x256" href="/favicon-256.png">
<link rel="apple-touch-icon" href="/favicon-256.png">
<link rel="manifest" href="/manifest.webmanifest">
<link href="https://fonts.googleapis.com/css2?family=Outfit:wght@300;400;500;600&family=Orbitron:wght@400;700;900&display=swap" rel="stylesheet">
<style>
*{box-sizing:border-box;margin:0;padding:0}
:root{
  --bg:#080c28;--bg-mid:#0d1050;--bg-deep:#18095c;
  --panel:rgba(8,12,40,0.88);
  --border-dim:rgba(0,230,118,0.22);--border-bright:rgba(0,230,118,0.55);
  --accent:#00e676;
  --text:rgba(0,230,118,0.90);--text-muted:rgba(0,230,118,0.52);--text-faint:rgba(0,230,118,0.22);
}
/* Gradient lives on <html> as a viewport-fixed fill so it covers the WHOLE
   screen on tablet/desktop. The 520px content column (body) is transparent, so
   there's no visible panel edge/seam around it. */
html{min-height:100dvh;background:linear-gradient(150deg,#080c28 0%,#0d1050 45%,#18095c 100%) fixed}
html,body{min-height:100%;min-height:100dvh;font-family:'Outfit',system-ui,sans-serif;color:var(--text)}
body{max-width:520px;margin:0 auto;background:transparent;
  padding:0 env(safe-area-inset-right) calc(104px + env(safe-area-inset-bottom)) env(safe-area-inset-left)}
header{display:flex;align-items:center;flex-wrap:nowrap;gap:7px;width:100%;padding:calc(18px + env(safe-area-inset-top)) 16px 14px}
.conn-indicator{margin-left:auto;display:flex;align-items:center;gap:4px;flex:0 1 auto;min-width:0}.header-controls{display:flex;align-items:center;gap:6px;flex:0 0 auto}
.conn-label{font-family:'Orbitron',monospace;font-size:8px;letter-spacing:.8px;color:var(--text-faint);transition:color .3s}
.conn-label.live{color:var(--accent)}
.conn-label.down{color:#ff5c5c}
#conn-dot{width:7px;height:7px;border-radius:50%;background:#c0392b;transition:background .3s,box-shadow .3s;flex-shrink:0}
#conn-dot.live{background:var(--accent);box-shadow:0 0 8px var(--accent)}
.header-shortcuts{display:flex;gap:8px}
#setup-banner:empty,#setup-banner{display:none!important}      /* the board is the only home; these notices live under SETUP on it. They used to flash on the page before the board took over */
.setup-issue{margin:14px 20px 0;padding:12px 14px;border-radius:10px;font-size:12.5px;line-height:1.5;
  border:1px solid;cursor:default}
.setup-issue.info{background:rgba(0,230,118,.06);border-color:var(--border-dim);color:var(--text-muted)}
.setup-issue.warn{background:rgba(245,200,66,.08);border-color:rgba(245,200,66,.4);color:#f5c842}
.setup-issue b{color:var(--text);font-weight:600}
.setup-issue .detail{display:block;margin-top:3px;color:var(--text-muted);font-size:11.5px}
.shortcut-btn{width:38px;height:38px;border-radius:8px;border:1px solid var(--border-bright);
  background:transparent;display:flex;align-items:center;justify-content:center;font-size:18px;
  cursor:pointer;text-decoration:none;transition:all .15s;flex-shrink:0}
.shortcut-btn:hover{background:rgba(0,230,118,.1);box-shadow:0 0 10px rgba(0,230,118,.18)}
/* Header buttons (⟳ restart / ✕ shutdown): ELECTRIC-BLUE metal with a soft CONIC
   spun sheen (rotational lustre, no lines). Coloured glow ONLY while active
   (hover / press / .working); resting = plain spun-blue metal. Icons are SVG
   (centred, crisp). */
.restart-btn,.shutdown-btn{width:36px;height:36px;border-radius:11px;
  display:flex;align-items:center;justify-content:center;flex-shrink:0;cursor:pointer;
  background:
    conic-gradient(from 218deg at 50% 50%,rgba(150,175,255,.12),rgba(0,0,0,.10) 25%,rgba(140,165,255,.09) 50%,rgba(0,0,0,.10) 75%,rgba(150,175,255,.12) 100%),
    linear-gradient(180deg,#1a2170 0%,#0d1050 46%,#0a0c3e 54%,#160b54 100%);
  border:1px solid rgba(110,140,235,.32);
  box-shadow:inset 0 1px 0 rgba(140,165,255,.40),inset 0 -1px 2px rgba(0,0,0,.42),0 2px 6px rgba(0,0,0,.5);
  transition:transform .15s ease,box-shadow .2s ease}
.restart-btn svg,.shutdown-btn svg{width:20px;height:20px;display:block;fill:none;
  stroke-width:2.2;stroke-linecap:round;stroke-linejoin:round;transition:filter .2s ease}
.restart-btn{--g:rgba(0,230,118,.85)}
.restart-btn svg{stroke:var(--accent)}
.shutdown-btn{--g:rgba(255,92,92,.85)}
.shutdown-btn svg{stroke:#ff6b6b}
.restart-btn:hover,.shutdown-btn:hover,.restart-btn:active,.shutdown-btn:active,
.restart-btn.working,.shutdown-btn.working{
  box-shadow:inset 0 1px 0 rgba(210,225,255,.5),inset 0 -1px 2px rgba(0,0,0,.4),
    0 2px 6px rgba(0,0,0,.5),0 0 16px var(--g)}
.restart-btn:hover svg,.shutdown-btn:hover svg,.restart-btn:active svg,.shutdown-btn:active svg,
.restart-btn.working svg,.shutdown-btn.working svg{filter:drop-shadow(0 0 5px var(--g))}
.restart-btn:active,.shutdown-btn:active{transform:scale(.95)}
.restart-btn.working,.shutdown-btn.working{animation:btnPulse 1s ease-in-out infinite}
@keyframes btnPulse{
  0%,100%{box-shadow:inset 0 1px 0 rgba(210,225,255,.5),inset 0 -1px 2px rgba(0,0,0,.4),0 2px 6px rgba(0,0,0,.5),0 0 8px var(--g)}
  50%{box-shadow:inset 0 1px 0 rgba(210,225,255,.5),inset 0 -1px 2px rgba(0,0,0,.4),0 2px 6px rgba(0,0,0,.5),0 0 24px var(--g)}}
.restart-btn:disabled,.shutdown-btn:disabled{cursor:default}
.card-emoji svg{display:block}

/* ── PC power control (center-bottom) ────────────────────────────────────── */
.power-wrap{position:fixed;left:50%;bottom:calc(16px + env(safe-area-inset-bottom));
  transform:translateX(-50%);z-index:60;display:flex;flex-direction:column;align-items:center;gap:12px;
  pointer-events:none}
/* .power-wrap itself is click-through: .power-menu is `display:flex` even
   while closed (only opacity/pointer-events toggle on .open), so its full
   ~200px-tall layout footprint sits invisibly above everything at z-index
   60 the whole time. Without this, that dead space silently swallows clicks
   meant for whatever's actually rendered underneath it (e.g. a card's
   button on a short viewport) instead of passing them through. Both actual
   interactive pieces opt back in explicitly below. */
.power-btn{pointer-events:auto;width:66px;height:66px;border-radius:50%;display:flex;align-items:center;justify-content:center;cursor:pointer;
  background:
    conic-gradient(from 218deg at 50% 50%,rgba(150,175,255,.12),rgba(0,0,0,.10) 25%,rgba(140,165,255,.09) 50%,rgba(0,0,0,.10) 75%,rgba(150,175,255,.12) 100%),
    linear-gradient(180deg,#1a2170 0%,#0d1050 46%,#0a0c3e 54%,#160b54 100%);
  border:1px solid rgba(110,140,235,.32);
  box-shadow:inset 0 1px 0 rgba(140,165,255,.40),inset 0 -1px 2px rgba(0,0,0,.42),0 4px 20px rgba(0,0,0,.5);
  transition:transform .15s,box-shadow .2s}
.power-btn svg{width:44px;height:44px;filter:drop-shadow(0 0 6px rgba(0,208,192,.55))}
.power-btn:hover{transform:scale(1.06);
  box-shadow:inset 0 1px 0 rgba(140,165,255,.40),inset 0 -1px 2px rgba(0,0,0,.42),0 6px 26px rgba(0,0,0,.5),0 0 20px rgba(0,208,192,.35)}
.power-btn:active{transform:scale(.95)}
.power-menu{display:flex;flex-direction:column;gap:8px;width:196px;opacity:0;pointer-events:none;
  transform:translateY(10px);transition:opacity .18s,transform .18s}
.power-menu.open{opacity:1;pointer-events:auto;transform:translateY(0)}
.power-scrim{position:fixed;inset:0;z-index:55;background:rgba(4,6,20,.5);
  -webkit-backdrop-filter:blur(2px);backdrop-filter:blur(2px);
  opacity:0;pointer-events:none;transition:opacity .2s}
.power-scrim.show{opacity:1;pointer-events:auto}
.power-item{font-family:'Orbitron',monospace;font-size:11px;letter-spacing:1.5px;padding:12px 14px;border-radius:10px;
  border:1.5px solid #00e676;background:rgba(8,12,40,.92);color:#00e676;cursor:pointer;
  text-align:center;transition:all .15s;box-shadow:0 0 12px rgba(0,230,118,.35)}
.power-item:hover{background:rgba(0,230,118,.14);box-shadow:0 0 18px rgba(0,230,118,.6)}
.power-item.sleep{border-color:#22d3ee;color:#22d3ee;box-shadow:0 0 12px rgba(34,211,238,.4)}
.power-item.sleep:hover{background:rgba(34,211,238,.14);box-shadow:0 0 18px rgba(34,211,238,.65)}
.power-item.warn{border-color:#ffc147;color:#ffc147;box-shadow:0 0 12px rgba(255,193,71,.4)}
.power-item.warn:hover{background:rgba(255,193,71,.14);box-shadow:0 0 18px rgba(255,193,71,.65)}
.power-item.danger{border-color:#ff5c5c;color:#ff5c5c;box-shadow:0 0 12px rgba(255,92,92,.42)}
.power-item.danger:hover{background:rgba(255,92,92,.14);box-shadow:0 0 18px rgba(255,92,92,.65)}
.power-overlay{position:fixed;inset:0;z-index:100;display:none;align-items:center;justify-content:center;
  background:rgba(4,6,20,.82);-webkit-backdrop-filter:blur(6px);backdrop-filter:blur(6px);padding:24px}
.power-overlay.show{display:flex}
.power-card{max-width:340px;width:100%;text-align:center;background:var(--panel);border:1px solid var(--border-bright);
  border-radius:16px;padding:28px 24px;box-shadow:0 10px 40px rgba(0,0,0,.5)}
.power-card h2{font-family:'Orbitron',monospace;font-size:14px;letter-spacing:2px;color:#ff8a8a;margin-bottom:4px}
.power-count{font-family:'Orbitron',monospace;font-size:60px;font-weight:900;color:var(--text);line-height:1;margin:10px 0 4px}
.power-sub{font-size:12.5px;color:var(--text-muted);margin-bottom:22px}
.power-abort{width:100%;font-family:'Orbitron',monospace;font-size:13px;letter-spacing:2px;padding:14px;
  border-radius:10px;border:1px solid var(--accent);background:rgba(0,230,118,.12);color:var(--accent);
  cursor:pointer;transition:all .15s}
.power-abort:hover{background:rgba(0,230,118,.2);box-shadow:0 0 16px rgba(0,230,118,.3)}
.orb-home{position:relative;width:40px;height:40px;flex-shrink:0;padding:0;border:0;border-radius:50%;background:none;
  cursor:pointer;-webkit-tap-highlight-color:transparent;transition:transform .12s,filter .4s}
.orb-home:active{transform:scale(.9)}
.orb-home:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
/* The real Agent Hub mark, mounted small. pointer-events:none so a touch or hover reaches the button, not the mark. */
.orb-home .orb-host{position:absolute;inset:0;display:block;border-radius:50%;pointer-events:none}
.orb-home .orb-host img{width:100%;height:100%;object-fit:cover;border-radius:50%}
.orb-home.down{filter:grayscale(1) brightness(.62)}
.brand{font-family:'Orbitron',monospace;font-size:15px;font-weight:900;color:var(--accent);
  letter-spacing:4px;text-shadow:0 0 20px rgba(0,230,118,.4)}
.sub{font-size:11px;color:var(--text-faint);letter-spacing:.5px;margin-top:2px}
#apps{padding:18px 16px}
.card{position:relative;display:flex;align-items:center;gap:14px;background:var(--panel);border:1px solid var(--border-dim);
  border-radius:10px;padding:16px;margin-bottom:12px;transition:border-color .15s}
.card:hover{border-color:var(--border-bright)}
/* ── edit / "jiggle" mode: reorder + wire-out ─────────────────────────────── */
body.edit-mode .card.app-card{animation:jiggle .32s ease-in-out infinite alternate}
body.edit-mode .card.app-card:nth-child(even){animation-delay:-.16s}
@keyframes jiggle{from{transform:rotate(-.5deg)}to{transform:rotate(.5deg)}}
.card.app-card.dragging{opacity:.85;animation:none !important;box-shadow:0 10px 28px rgba(0,0,0,.5);
  border-color:var(--accent);touch-action:none}
.wire-out{position:absolute;top:-9px;right:-9px;width:26px;height:26px;border-radius:50%;display:none;
  align-items:center;justify-content:center;background:#ff5c5c;color:#0a0a0a;font-size:15px;font-weight:700;
  border:2px solid var(--bg);cursor:pointer;z-index:2;line-height:1;touch-action:none}
body.edit-mode .wire-out{display:flex}
.drag-handle{display:none;color:var(--text-faint);font-size:20px;cursor:grab;padding:4px 6px;margin:-4px 0;
  touch-action:none;-webkit-user-select:none;user-select:none}
body.edit-mode .drag-handle{display:block}
.drag-handle:active{cursor:grabbing;color:var(--accent)}
.ingest-card{border-style:dashed;justify-content:center;cursor:pointer;color:var(--text-muted);
  font-family:'Orbitron',monospace;font-size:11px;letter-spacing:2px}
.ingest-card:hover{border-color:var(--accent);color:var(--accent)}
#edit-toggle.on,.restart-btn#edit-toggle.on{box-shadow:inset 0 1px 0 rgba(210,225,255,.5),inset 0 -1px 2px rgba(0,0,0,.4),0 2px 6px rgba(0,0,0,.5),0 0 16px var(--g);border-color:var(--accent)}
#edit-toggle.on svg{filter:drop-shadow(0 0 5px var(--g))}
.restart-btn{text-decoration:none}
/* A newer release exists. Slow and soft: this is an invitation, not an alarm. */
@keyframes hub-update-pulse{0%,100%{filter:none}50%{filter:drop-shadow(0 0 7px rgba(0,230,118,.9))}}
#loc-btn.update-ready{animation:hub-update-pulse 2.4s ease-in-out infinite}
#loc-btn.update-ready .loc-marker{fill:#00e676;stroke:#00e676}
@media(prefers-reduced-motion:reduce){#loc-btn.update-ready{animation:none;filter:drop-shadow(0 0 6px rgba(0,230,118,.85))}}
#edit-toggle{--g:rgba(255,154,31,.85)}#edit-toggle svg{stroke:#ff9a1f;filter:drop-shadow(0 0 3px rgba(255,154,31,.8))}
#edit-toggle svg .ul{stroke:#fff}
#loc-btn{--g:rgba(56,182,255,.85)}#loc-btn svg{width:20px;height:20px;stroke:#38b6ff;filter:drop-shadow(0 0 3px rgba(56,182,255,.85))}
#loc-btn svg .loc-marker{fill:#070b25;stroke:#304a9d;stroke-width:2;filter:drop-shadow(0 0 2px rgba(48,74,157,.72))}
@media (max-width:720px){#loc-btn svg{width:18px;height:18px}}
/* On a phone the power button sits in the bottom-right corner, smaller, and the page keeps room under its last card, so it never
   floats over a list or a card's buttons (it did, centred, over the Sessions rows and Auto-LLM's buttons). */
@media (max-width:720px){.power-wrap{left:auto;right:calc(12px + env(safe-area-inset-right));bottom:calc(12px + env(safe-area-inset-bottom));transform:none;align-items:flex-end}.power-btn{width:52px;height:52px}.power-btn svg{width:34px;height:34px}body{padding-bottom:calc(84px + env(safe-area-inset-bottom))}}
@media (max-width:720px){header{gap:5px;padding:calc(10px + env(safe-area-inset-top)) 10px 10px}.brand{font-size:13px;letter-spacing:2px}.orb-home{width:30px;height:30px}
  .conn-label{display:none}.restart-btn,.shutdown-btn{width:36px;height:36px;border-radius:11px}.restart-btn svg,.shutdown-btn svg{width:18px;height:18px}}
@media (max-width:360px){.brand{font-size:11px;letter-spacing:1px}.header-controls{gap:3px}.header-controls>*{width:32px;height:32px;min-width:0}}
.ico{width:14px;height:14px;vertical-align:-2px;margin-right:6px;fill:none;stroke:currentColor;stroke-width:2.2;stroke-linecap:round;stroke-linejoin:round}
.wire-out .ico,.yt-queue-del .ico{margin:0;width:13px;height:13px}
header{column-gap:10px}.brand{white-space:nowrap}.header-shortcuts:empty{display:none}.conn-label{white-space:nowrap}
#trash-zone{position:fixed;left:50%;bottom:calc(96px + env(safe-area-inset-bottom));transform:translateX(-50%) translateY(30px);
  z-index:90;padding:12px 22px;border-radius:14px;border:2px dashed rgba(255,92,92,.6);background:rgba(20,6,10,.92);
  color:#ff8a8a;font-family:'Orbitron',monospace;font-size:11px;letter-spacing:2px;display:flex;align-items:center;gap:8px;
  opacity:0;pointer-events:none;transition:opacity .2s,transform .2s}
body.edit-mode #trash-zone{opacity:1;transform:translateX(-50%) translateY(0)}
#trash-zone.hot{background:rgba(255,92,92,.22);border-style:solid}
.card-emoji{font-size:26px;flex-shrink:0}
.card-body{flex:1;min-width:0}
.card-name{font-size:14.5px;font-weight:600;color:var(--text)}
.card-status{font-family:'Orbitron',monospace;font-size:8.5px;letter-spacing:1px;margin-top:3px;
  display:flex;align-items:center;gap:5px}
.status-dot{width:6px;height:6px;border-radius:50%;background:var(--text-faint)}
.status-dot.running{background:var(--accent);box-shadow:0 0 6px var(--accent)}
.card-actions{display:flex;gap:8px;flex-shrink:0}
/* The INGEST APP dialog. Its markup is built in JS further down, and the menu
   page had no styles for it at all - only the offline page did - so the URL
   field rendered as a browser default beside a themed button, which is what
   made that row look wrong. Matched to .btn: 40px tall, 6px radius. */
.ing-row{display:flex;align-items:center;gap:8px;padding:8px 0;flex-wrap:wrap}
.ing-row input{flex:1 1 180px;min-height:40px;box-sizing:border-box;padding:10px 12px;border-radius:6px;
  background:var(--bg);border:1px solid var(--border-dim);color:var(--text);
  font:14px 'Outfit',sans-serif;outline:none}
.ing-row input:focus{border-color:var(--accent)}
.btn{font-family:'Orbitron',monospace;font-size:9.5px;letter-spacing:1px;padding:10px 14px;min-height:40px;border-radius:6px;
  display:inline-flex;align-items:center;justify-content:center;
  border:1px solid var(--border-bright);background:transparent;color:var(--accent);cursor:pointer;
  transition:all .15s;white-space:nowrap;-webkit-tap-highlight-color:transparent}
/* OpenCode card: give its four links a full row of comfortable 2×2 tap targets
   instead of tiny wrapped chips crammed next to the title on a phone. */
#oc-header{flex-wrap:wrap}
#oc-header .card-body{min-width:140px}
.mcp-wire{width:46px;height:46px;flex:none;padding:0;border-radius:12px;display:inline-flex;align-items:center;justify-content:center;cursor:pointer;color:rgba(0,230,118,.45);border:1px solid rgba(0,230,118,.28);background:linear-gradient(180deg,#1a2170 0%,#0d1050 48%,#0a0c3e 100%);box-shadow:inset 0 1px 0 rgba(140,165,255,.28),0 2px 6px rgba(0,0,0,.5);transition:all .18s}.mcp-wire svg{width:25px;height:25px}.mcp-wire.on{color:var(--accent);border-color:rgba(0,230,118,.72);box-shadow:inset 0 1px 0 rgba(210,225,255,.5),0 0 16px rgba(0,230,118,.48)}.mcp-wire.off:hover{color:var(--accent);border-color:rgba(0,230,118,.55)}.mcp-wire:disabled{opacity:.42;cursor:default}
#opencode-app-area .card-actions{flex-basis:100%;display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-top:12px;justify-content:stretch}
#opencode-app-area .card-actions .btn{width:100%;min-height:46px;font-size:10px}
#setup-card{border:1px solid var(--amber);border-radius:14px;padding:14px 16px;margin:0 auto 14px;max-width:520px;background:rgba(224,165,60,.08);display:grid;gap:8px}
#setup-card[hidden]{display:none}
#setup-card .sc-title{font:700 10px 'Orbitron',monospace;letter-spacing:1.6px;color:var(--amber)}
#setup-card .sc-text{font-size:13px;line-height:1.5;color:#d9ffe9}
#setup-card .btn{justify-self:start;text-decoration:none}

.btn:hover:not(:disabled){background:rgba(0,230,118,.1);box-shadow:0 0 10px rgba(0,230,118,.18)}
.btn:disabled{opacity:.4;cursor:not-allowed}
.btn.stop{border-color:rgba(255,92,92,.4);color:#ff5c5c}
.btn.stop:hover:not(:disabled){background:rgba(255,92,92,.08)}
.oc-btn{font-family:'Orbitron',monospace;font-size:8.5px;letter-spacing:1px;padding:6px 11px;border-radius:6px;
  border:1px solid var(--border-bright);background:transparent;color:var(--accent);cursor:pointer;transition:all .15s;
  white-space:nowrap;text-decoration:none;display:inline-flex;align-items:center;line-height:1}
.oc-btn:hover:not(.disabled){background:rgba(0,230,118,.1);box-shadow:0 0 10px rgba(0,230,118,.18)}
.oc-btn.stop{border-color:rgba(255,92,92,.5);color:#ff5c5c}
.oc-btn.stop:hover{background:rgba(255,92,92,.1);box-shadow:0 0 10px rgba(255,92,92,.2)}
.oc-btn.disabled{opacity:.35;cursor:not-allowed;pointer-events:none}
#empty{padding:40px 20px;text-align:center;color:var(--text-faint);font-size:12.5px}

.yt-card{background:var(--panel);border:1px solid var(--border-dim);border-radius:10px;
  margin-bottom:12px;overflow:hidden;transition:border-color .15s}
.yt-card:hover{border-color:var(--border-bright)}
.yt-header{display:flex;align-items:center;gap:14px;padding:16px;cursor:pointer}
.yt-expanded{display:none;padding:0 16px 16px;border-top:1px solid var(--border-dim)}
.yt-expanded.open{display:block}
.yt-section{margin-top:14px}
.yt-section label{display:block;font-family:'Orbitron',monospace;font-size:8.5px;letter-spacing:1px;
  color:var(--text-faint);margin-bottom:6px}
.yt-section select,.yt-section input[type=text],.yt-section textarea{
  width:100%;background:var(--bg);border:1px solid var(--border-dim);border-radius:6px;
  color:var(--text);padding:9px 10px;font-size:13px;font-family:'Outfit',inherit;outline:none}
.yt-section select:focus,.yt-section input:focus,.yt-section textarea:focus{border-color:var(--accent)}
.yt-section textarea{min-height:70px;resize:vertical}
.yt-sources{max-height:220px;overflow-y:auto;border:1px solid var(--border-dim);border-radius:6px}
.yt-source-row{display:flex;align-items:center;gap:10px;padding:10px;cursor:pointer;
  border-bottom:1px solid var(--border-dim);transition:background .1s}
.yt-source-row:last-child{border-bottom:none}
.yt-source-row:hover{background:rgba(0,230,118,.05)}
.yt-source-row.selected{background:rgba(0,230,118,.1)}
.yt-source-thumb{width:44px;height:44px;border-radius:5px;object-fit:cover;flex-shrink:0;background:#000}
.yt-source-thumb.yt-no-thumb{display:flex;align-items:center;justify-content:center;font-size:18px}
.yt-source-info{flex:1;min-width:0}
.yt-source-title{font-size:12.5px;color:var(--text);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.yt-source-meta{font-size:10.5px;color:var(--text-faint);margin-top:2px}
.yt-thumb-preview{width:100%;max-width:200px;border-radius:8px;display:block;margin:0 auto 8px}
.yt-progress-bar{height:6px;border-radius:3px;background:var(--border-dim);overflow:hidden;margin-top:8px}
.yt-progress-fill{height:100%;background:var(--accent);width:0%;transition:width .3s}
/* Post-download ffmpeg work (thumbnail crop + embed) has no percentage to
   show — a pulsing full-width fill signals "still working" instead of the
   bar looking frozen at 100% while nothing visibly happens. */
.yt-progress-fill.processing{width:100%!important;animation:ytdlProcessingPulse 1.2s ease-in-out infinite}
@keyframes ytdlProcessingPulse{0%,100%{opacity:.35}50%{opacity:1}}
.yt-progress-text{font-family:'Orbitron',monospace;font-size:10px;color:var(--text-muted);margin-top:6px;text-align:center}
.yt-active-title{font-size:12.5px;color:var(--text);text-align:center;margin-top:10px;
  overflow:hidden;text-overflow:ellipsis;white-space:nowrap}

/* Format picker: a two-position slider (Video / Audio) instead of a select —
   sliding thumb behind whichever is active, same metal-panel look as the
   power button, not a generic switch. */
.fmt-slider{position:relative;display:flex;background:var(--border-dim);border-radius:10px;padding:4px;gap:4px}
.fmt-slider-thumb{position:absolute;top:4px;left:4px;width:calc(50% - 4px);height:calc(100% - 8px);
  border-radius:7px;
  background:linear-gradient(180deg,#1a2170 0%,#0d1050 46%,#0a0c3e 54%,#160b54 100%);
  border:1px solid rgba(110,140,235,.32);
  box-shadow:inset 0 1px 0 rgba(140,165,255,.40),0 2px 8px rgba(0,0,0,.35);
  transition:transform .2s ease;pointer-events:none}
.fmt-slider[data-value="audio"] .fmt-slider-thumb{transform:translateX(100%)}
.fmt-slider-opt{position:relative;z-index:1;flex:1;display:flex;align-items:center;justify-content:center;gap:6px;
  padding:9px 0;background:transparent;border:none;cursor:pointer;color:var(--text-muted);
  font-family:'Orbitron',monospace;font-size:10px;letter-spacing:1px;transition:color .2s}
.fmt-slider-opt svg{width:15px;height:15px;flex-shrink:0}
.fmt-slider[data-value="video"] .fmt-slider-opt[data-fmt="video"],
.fmt-slider[data-value="audio"] .fmt-slider-opt[data-fmt="audio"]{color:var(--accent)}

/* Waiting queue — one row per item, each independently swappable/deletable
   until it's actually started (the active download is shown separately
   above, via .yt-active-title, and isn't part of this list). */
.yt-queue-list{margin-top:10px}
.yt-queue-label{font-family:'Orbitron',monospace;font-size:9px;letter-spacing:1px;color:var(--text-faint);margin-bottom:6px}
.yt-queue-row{display:flex;align-items:center;gap:8px;padding:7px 8px;border-radius:7px;
  background:rgba(0,230,118,.04);margin-bottom:5px}
.yt-queue-fmt-toggle{flex-shrink:0;width:26px;height:26px;border-radius:6px;display:flex;align-items:center;justify-content:center;
  background:transparent;border:1px solid var(--border-bright);color:var(--accent);cursor:pointer}
.yt-queue-fmt-toggle svg{width:13px;height:13px}
.yt-queue-url{flex:1;min-width:0;font-size:11.5px;color:var(--text-muted);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.yt-queue-del{flex-shrink:0;width:22px;height:22px;border-radius:5px;background:transparent;border:none;
  color:#ff5c5c;cursor:pointer;font-size:13px;line-height:1}
.yt-queue-del:hover{background:rgba(255,92,92,.12)}
.yt-result{margin-top:12px;font-size:12.5px;text-align:center}
.yt-result a{color:var(--accent)}
.yt-manual-btn{margin-top:8px}
#oc-header{cursor:default}
#hub-toast{position:fixed;left:50%;bottom:calc(96px + env(safe-area-inset-bottom));transform:translateX(-50%) translateY(12px);
  z-index:120;max-width:min(440px,90vw);padding:12px 16px;border-radius:10px;font-size:12.5px;line-height:1.5;
  background:var(--panel);border:1px solid var(--border-bright);color:var(--text);box-shadow:0 8px 30px rgba(0,0,0,.5);
  opacity:0;pointer-events:none;transition:opacity .2s,transform .2s}
#hub-toast.show{opacity:1;transform:translateX(-50%) translateY(0)}
#hub-boot{position:fixed;inset:0;z-index:2000;display:grid;place-items:center;background:rgba(4,6,26,.94);opacity:0;transition:opacity .35s}
#hub-boot[hidden]{display:none}
#hub-boot.on{opacity:1}
#hub-boot .hbt{width:min(320px,80vw);text-align:center}
#hub-boot .hbl{font:700 11px 'Orbitron',monospace;letter-spacing:4px;color:var(--text-muted)}
#hub-boot .hbp{font:900 54px 'Orbitron',monospace;color:var(--accent);margin:8px 0 12px;text-shadow:0 0 24px rgba(0,230,118,.45)}
#hub-boot .hbk{height:4px;border-radius:4px;background:rgba(255,255,255,.1);overflow:hidden}
#hub-boot .hbk i{display:block;height:100%;width:0;background:linear-gradient(90deg,#00e676,#3ba7ff);transition:width .25s linear;box-shadow:0 0 10px rgba(0,230,118,.6)}
@keyframes hdIn{from{opacity:0;transform:translateY(-6px)}to{opacity:1;transform:none}}
header>*{animation:hdIn .5s ease both}header>*:nth-child(2){animation-delay:.05s}header>*:nth-child(3){animation-delay:.1s}header>*:nth-child(4){animation-delay:.15s}header>*:nth-child(5){animation-delay:.2s}
@media (prefers-reduced-motion:reduce){header>*{animation:none}#hub-boot,#hub-boot .hbk i{transition:none}}
#hub-toast.err{border-color:rgba(255,92,92,.6);color:#ffb3b3}
/* Legacy cards are control hosts, not a first-paint Home view. */
body>#apps-before,body>#opencode-app-area,body>#ytdl-app-area,body>#yt-app-area,body>#filebrowser-area,body>#apps-after{display:none!important}
html:not(.hub-board-on) #setup-card{visibility:hidden}
</style>
</head>
<body>
__SETUP_LINK__

<div id="hub-toast"></div>
<div id="hub-boot" hidden><div class="hbt"><div class="hbl" id="hbl">RESTARTING</div><div class="hbp" id="hbp">0%</div><div class="hbk"><i id="hbf"></i></div></div></div>
<div id="trash-zone">🗑 DRAG HERE TO WIRE OUT</div>

<header>
  <button type="button" class="orb-home" id="orb-home" title="Landing page" aria-label="Back to the Agent Hub landing page"><span class="orb-host" id="orb-host"><img src="/favicon-64.png" alt=""></span></button>
  <div>
    <div class="brand">AGENT HUB</div>
  </div>
  <div class="conn-indicator">
    <span class="conn-label" id="conn-label">CONNECTING</span>
    <div id="conn-dot"></div>
  </div>
  <div class="header-shortcuts" id="header-shortcuts"></div>
  <div class="header-controls">
  <button type="button" class="restart-btn" id="edit-toggle" title="Tidy board; drag a block here to hide it in the tray" aria-label="Tidy board / block bin">
    <svg viewBox="0 0 24 24"><path d="M16.5 2.8a2.1 2.1 0 0 1 3 3L7.2 18 3.2 19l1-4Z"/><path class="ul" d="M3 22.2h18"/></svg>
  </button>
  <a class="restart-btn" id="loc-btn" href="/setup" title="Settings" aria-label="Settings">
    <svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="3.4"/><path d="M19.4 13.5a7.7 7.7 0 0 0 0-3l2-1.5-2-3.4-2.3.9a7.7 7.7 0 0 0-2.6-1.5L14 2.5h-4l-.5 2.5a7.7 7.7 0 0 0-2.6 1.5l-2.3-.9-2 3.4 2 1.5a7.7 7.7 0 0 0 0 3l-2 1.5 2 3.4 2.3-.9a7.7 7.7 0 0 0 2.6 1.5l.5 2.5h4l.5-2.5a7.7 7.7 0 0 0 2.6-1.5l2.3.9 2-3.4Z"/></svg>
  </a>
  <button type="button" class="restart-btn" id="restart-btn" title="Restart Agent Hub" aria-label="Restart Agent Hub">
    <svg viewBox="0 0 24 24"><path d="M21 12a9 9 0 1 1-2.6-6.36"/><path d="M21 4v5h-5"/></svg>
  </button>
  <button type="button" class="shutdown-btn" id="shutdown-btn" title="Turn off Agent Hub" aria-label="Turn off Agent Hub">
    <svg viewBox="0 0 24 24"><path d="M18 6 6 18M6 6l12 12"/></svg>
  </button>
</header>

<div id="setup-banner"></div>

<div id="setup-card" hidden>
  <div class="sc-title">FIRST-TIME SETUP</div>
  <div class="sc-text">Check where Agent Hub reads and writes: your project folders, the missions work folder, downloads and the phone inbox. Everything is prefilled with what was found. Look it over, then save.</div>
  <a class="btn go" href="/setup">CHECK &amp; SAVE</a>
  <button type="button" class="sc-dismiss" aria-label="Dismiss first-time setup" title="Dismiss on this browser"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><path d="M6 6l12 12M18 6 6 18"/></svg></button>
</div>
<script>(function(){const card=document.getElementById('setup-card');let dismissed=false;try{dismissed=localStorage.getItem('agenthub:setup-dismissed')==='1';}catch(e){}card.querySelector('.sc-dismiss').onclick=()=>{dismissed=true;card.hidden=true;try{localStorage.setItem('agenthub:setup-dismissed','1');}catch(e){}};fetch('/api/locations/state',{cache:'no-store'}).then(r=>r.json()).then(j=>{card.hidden=!!j.configured||dismissed;}).catch(()=>{});})();</script>

<div id="home-panels" aria-label="Overview"></div>
<div id="apps-before"></div>

<div id="yt-app-area">
<div class="yt-card">
  <div class="yt-header" id="yt-header">
    <div class="card-emoji"><svg viewBox="0 0 24 24" width="24" height="24" aria-hidden="true">
      <defs><linearGradient id="gUpload" x1="2" y1="3" x2="22" y2="21" gradientUnits="userSpaceOnUse">
        <stop offset="0" stop-color="#e60000"/><stop offset="1" stop-color="#7a0000"/>
      </linearGradient></defs>
      <rect x="1" y="1" width="22" height="22" rx="6" fill="url(#gUpload)"/>
      <path d="M12 18V9m0 0-3.2 3.2M12 9l3.2 3.2M6.5 6h11" stroke="#fff" stroke-width="2" fill="none" stroke-linecap="round" stroke-linejoin="round"/>
    </svg></div>
    <div class="card-body">
      <div class="card-name">YouTube Upload</div>
      <div class="card-status" id="yt-status-line"><span class="status-dot"></span>IDLE</div>
    </div>
    <div class="card-actions">
      <button type="button" class="btn" id="yt-toggle-btn">EXPAND</button>
    </div>
  </div>
  <div class="yt-expanded" id="yt-expanded">

    <div class="yt-section">
      <label>Account</label>
      <select id="yt-account"></select>
    </div>

    <div class="yt-section">
      <label>Source (Movie Clipper output)</label>
      <div class="yt-sources" id="yt-sources"></div>
      <button type="button" class="mini-btn yt-manual-btn" id="yt-manual-btn">+ Enter path manually</button>
    </div>

    <div class="yt-section" id="yt-manual-wrap" style="display:none">
      <label>Video path</label>
      <input type="text" id="yt-manual-path" placeholder="N:/path/to/video.mp4">
    </div>

    <div id="yt-details" style="display:none">
      <img class="yt-thumb-preview" id="yt-thumb-preview" style="display:none">
      <div class="yt-section">
        <label>Title</label>
        <input type="text" id="yt-title">
      </div>
      <div class="yt-section">
        <label>Description</label>
        <textarea id="yt-description"></textarea>
      </div>
      <div class="yt-section">
        <label>Tags (comma separated)</label>
        <input type="text" id="yt-tags">
      </div>
      <div class="yt-section">
        <label>Privacy</label>
        <select id="yt-privacy">
          <option value="private">Private</option>
          <option value="unlisted" selected>Unlisted</option>
          <option value="public">Public</option>
        </select>
      </div>
      <button type="button" class="btn" id="yt-upload-btn" style="width:100%;margin-top:14px">UPLOAD</button>
    </div>

    <div id="yt-progress-wrap" style="display:none">
      <div class="yt-progress-bar"><div class="yt-progress-fill" id="yt-progress-fill"></div></div>
      <div class="yt-progress-text" id="yt-progress-text">0%</div>
    </div>

    <div class="yt-result" id="yt-result" style="display:none"></div>

  </div>
</div>
</div>

<div id="ytdl-app-area">
<div class="yt-card">
  <div class="yt-header" id="ytdl-header">
    <div class="card-emoji"><svg viewBox="0 0 24 24" width="24" height="24" aria-hidden="true">
      <defs><linearGradient id="gDownload" x1="2" y1="3" x2="22" y2="21" gradientUnits="userSpaceOnUse">
        <stop offset="0" stop-color="#3ba7ff"/><stop offset="1" stop-color="#122e8f"/>
      </linearGradient></defs>
      <rect x="1" y="1" width="22" height="22" rx="6" fill="url(#gDownload)"/>
      <path d="M12 6v9m0 0-3.2-3.2M12 15l3.2-3.2M6.5 18h11" stroke="#fff" stroke-width="2" fill="none" stroke-linecap="round" stroke-linejoin="round"/>
    </svg></div>
    <div class="card-body">
      <div class="card-name">YouTube Download</div>
      <div class="card-status" id="ytdl-status-line"><span class="status-dot"></span>IDLE</div>
    </div>
    <div class="card-actions">
      <button type="button" class="btn" id="ytdl-toggle-btn">EXPAND</button>
    </div>
  </div>
  <div class="yt-expanded" id="ytdl-expanded">

    <div class="yt-section">
      <label>YouTube URL</label>
      <input type="text" id="ytdl-url" placeholder="https://youtube.com/watch?v=...">
    </div>

    <div class="yt-section">
      <label>Format</label>
      <div class="fmt-slider" id="ytdl-format-slider" data-value="video">
        <div class="fmt-slider-thumb"></div>
        <button type="button" class="fmt-slider-opt" data-fmt="video">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="5" width="15" height="14" rx="2"/><path d="M17 9.5 22 6v12l-5-3.5"/></svg>
          <span>VIDEO</span>
        </button>
        <button type="button" class="fmt-slider-opt" data-fmt="audio">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/></svg>
          <span>AUDIO</span>
        </button>
      </div>
    </div>

    <button type="button" class="btn" id="ytdl-download-btn" style="width:100%;margin-top:14px">DOWNLOAD</button>

    <div class="yt-active-title" id="ytdl-active-title" style="display:none"></div>
    <div id="ytdl-progress-wrap" style="display:none">
      <div class="yt-progress-bar"><div class="yt-progress-fill" id="ytdl-progress-fill"></div></div>
      <div class="yt-progress-text" id="ytdl-progress-text">0%</div>
    </div>

    <div class="yt-queue-list" id="ytdl-queue-list" style="display:none">
      <div class="yt-queue-label">QUEUED</div>
      <div id="ytdl-queue-rows"></div>
    </div>

    <div class="yt-result" id="ytdl-result" style="display:none"></div>

  </div>
</div>
</div>

<div id="apps-after"></div>
<div id="filebrowser-area"></div>

<div id="opencode-app-area">
<div class="yt-card">
  <div class="yt-header" id="oc-header">
    <div class="card-emoji" aria-hidden="true">
      <svg viewBox="0 0 24 24" width="27" height="27" fill="none" stroke-width="2"
           stroke-linecap="round" stroke-linejoin="round">
        <defs><linearGradient id="brainGrad" x1="2" y1="3" x2="22" y2="21" gradientUnits="userSpaceOnUse">
          <stop offset="0" stop-color="#3ba7ff"/><stop offset="1" stop-color="#ffcf47"/>
        </linearGradient></defs>
        <g stroke="url(#brainGrad)">
          <path d="M12 5a3 3 0 1 0-5.997.125 4 4 0 0 0-2.526 5.77 4 4 0 0 0 .556 6.588A4 4 0 1 0 12 18Z"/>
          <path d="M12 5a3 3 0 1 1 5.997.125 4 4 0 0 1 2.526 5.77 4 4 0 0 1-.556 6.588A4 4 0 1 1 12 18Z"/>
          <path d="M15 13a4.5 4.5 0 0 1-3-4 4.5 4.5 0 0 1-3 4"/>
          <path d="M17.599 6.5a3 3 0 0 0 .399-1.375"/>
          <path d="M6.003 5.125A3 3 0 0 0 6.401 6.5"/>
          <path d="M3.477 10.896a4 4 0 0 1 .585-.396"/>
          <path d="M19.938 10.5a4 4 0 0 1 .585.396"/>
          <path d="M6 18a4 4 0 0 1-1.967-.516"/>
          <path d="M19.967 17.484A4 4 0 0 1 18 18"/>
        </g>
      </svg>
    </div>
    <div class="card-body">
      <!-- The card is named for what it does, not for the runtime behind it:
           OpenCode is one of two (Claude Code is the other), and the site calls
           this capability AUTONOMOUS LLM. -->
      <div class="card-name">Auto-LLM</div>
      <div class="card-status" id="oc-status-line"><span class="status-dot"></span>agents &amp; missions</div>
    </div>
    __TALK_BUTTON__
    <button type="button" class="mcp-wire off" id="mcp-wire" title="PC control: checking" aria-label="PC control: checking"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.55" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="4" width="18" height="12" rx="1.8"/><path d="M8.5 20h7M12 16v4M6.5 10h.01M9.5 10h.01M12.5 10h.01M15.5 10h.01M18 7.5v5"/></svg></button>
    <div class="card-actions">
      <a class="btn" href="/missions" id="oc-missions-btn" style="position:relative">MISSIONS<span id="oc-missions-blip" hidden style="position:absolute;top:-7px;right:-7px;min-width:17px;height:17px;padding:0 4px;border-radius:9px;background:#e0a53c;color:#070a25;font:700 10px/17px sans-serif;text-align:center"></span></a>
      <a class="btn" href="/agents">AGENTS</a>
      <a class="btn" href="/graph">GRAPH</a>
      <button type="button" class="btn" id="oc-scratch-btn" title="A project-less OpenCode chat (raw UI, new tab)">QUICK CHAT</button>
    </div>
  </div>
</div>
</div>

<div class="power-scrim" id="power-scrim"></div>
<div class="power-wrap" id="power-wrap">
  <div class="power-menu" id="power-menu">
    <button type="button" class="power-item" data-action="lock">🔒 LOCK</button>
    <button type="button" class="power-item sleep" data-action="sleep">🌙 SLEEP</button>
    <button type="button" class="power-item warn" data-action="restart"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M21 12a9 9 0 1 1-2.6-6.36"/><path d="M21 4v5h-5"/></svg>RESTART</button>
    <button type="button" class="power-item danger" data-action="shutdown"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3v9"/><path d="M6.4 6.4a8 8 0 1 0 11.2 0"/></svg>SHUT DOWN</button>
  </div>
  <button type="button" class="power-btn" id="power-btn" title="Power" aria-label="Power menu">
    <svg viewBox="0 0 32 32" fill="none" stroke-linecap="round" stroke-linejoin="round">
      <defs><linearGradient id="pwrGrad" x1="4" y1="4" x2="28" y2="28" gradientUnits="userSpaceOnUse">
        <stop offset="0" stop-color="#00e676"/><stop offset=".5" stop-color="#00d0c0"/><stop offset="1" stop-color="#2b9bff"/>
      </linearGradient></defs>
      <circle cx="16" cy="16" r="14.2" stroke="url(#pwrGrad)" stroke-width="2"/>
      <g stroke="url(#pwrGrad)" stroke-width="3.4" transform="translate(9.5,9.5) scale(0.54)">
        <path d="M12 2v10"/>
        <path d="M18.4 6.6a9 9 0 1 1-12.77.04"/>
      </g>
    </svg>
  </button>
</div>

<div class="power-overlay" id="power-overlay">
  <div class="power-card">
    <h2 id="power-title">⚠ PC SHUTTING DOWN</h2>
    <div class="power-count" id="power-count">30</div>
    <div class="power-sub">Tap abort to cancel.</div>
    <button type="button" class="power-abort" id="power-abort">ABORT</button>
  </div>
</div>

<script>
const APPS = __APPS_JSON__;
const SHORTCUTS = __SHORTCUTS_JSON__;

// Non-blocking toast — a native alert() freezes the whole window (every link
// included) until dismissed, which on the PWA / a second monitor reads as
// "buttons stopped working".
let _toastT = null;
function toast(msg, kind) {
  const el = document.getElementById('hub-toast');
  if (!el) return;
  el.textContent = msg;
  el.classList.toggle('err', kind === 'err');
  el.classList.add('show');
  clearTimeout(_toastT);
  _toastT = setTimeout(() => el.classList.remove('show'), 4200);
}
const appsBefore = document.getElementById('apps-before');
const ocArea = document.getElementById('opencode-app-area');
const showAutoLlm = (on) => { if (ocArea) ocArea.hidden = !on; };
const appsAfter  = document.getElementById('apps-after');
const ytAppArea   = document.getElementById('yt-app-area');
const ytdlAppArea = document.getElementById('ytdl-app-area');
const ocAppArea   = document.getElementById('opencode-app-area');
const powerWrap   = document.getElementById('power-wrap');
let downCount = 0;   // consecutive failed status polls → surface the dormant page
const shortcutsEl = document.getElementById('header-shortcuts');

// Fixed page order: ingested apps (Movie Clipper — the "wire in" example — +
// the ＋ INGEST APP button) first, then the standard built-in features in a
// fixed order: OpenCode, YT Download, YT Upload, File Browser. The standard
// section is never draggable/wire-out-able — only the ingested-apps list is.
(function reorderSections() {
  const anchor = document.getElementById('power-scrim');
  if (!anchor || !anchor.parentNode) return;
  ['home-panels', 'apps-before', 'opencode-app-area', 'ytdl-app-area', 'yt-app-area', 'filebrowser-area']
    .forEach(id => { const el = document.getElementById(id); if (el) anchor.parentNode.insertBefore(el, anchor); });
})();

// SMB (and any other static shortcut) now lives inside its app's card, not the
// header — the header's top-right is the power/shutdown control.
const SMB_SHORTCUT = SHORTCUTS.find(s => s.name === 'SMB') || null;

// Turn Agent Hub off from the header X. Tailscale serve stays up when the
// backend dies, so after shutdown the service worker serves the dormant page —
// reloading a moment later lands there.
const shutdownBtn = document.getElementById('shutdown-btn');
shutdownBtn.onclick = async () => {
  if (!confirm('Turn off Agent Hub?\\n\\nRunning apps will be stopped and this page goes dormant until you start it again on the PC.')) return;
  shutdownBtn.disabled = true;
  shutdownBtn.classList.add('working');
  window.__hubShuttingDown = true;
  fetch('/api/shutdown', {method: 'POST'}).catch(() => {});
  setConn(false);
  document.title = 'AGENT HUB — Dormant';
  enterDormant();
};

// Restart from the header ⟳. The launcher's supervisor loop relaunches the
// server; we poll /api/status and reload this window as soon as it's back.
const restartBtn = document.getElementById('restart-btn');
// A 0-100 overlay for restarts. The number is an estimate: it follows what the page can see (the Hub answering, then not
// answering, then answering again) and finishes when Home has painted again.
const HubBoot = (() => {
  const box = document.getElementById('hub-boot'), lab = document.getElementById('hbl'), pc = document.getElementById('hbp'), fill = document.getElementById('hbf');
  let p = 0, timer = null, target = 0;
  const set = (v) => { p = Math.max(p, Math.min(100, v)); pc.textContent = Math.round(p) + '%'; fill.style.width = p + '%'; };
  return {
    show(text, startAt) { box.hidden = false; requestAnimationFrame(() => box.classList.add('on')); lab.textContent = text; p = 0; set(startAt || 0); },
    label(text) { lab.textContent = text; },
    ease(max, tau) { clearInterval(timer); const t0 = Date.now(), from = p; timer = setInterval(() => set(from + (max - from) * (1 - Math.exp(-(Date.now() - t0) / 1000 / tau))), 120); },
    set,
    finish() { clearInterval(timer); set(100); setTimeout(() => { box.classList.remove('on'); setTimeout(() => { box.hidden = true; }, 400); }, 450); },
    stop() { clearInterval(timer); box.classList.remove('on'); setTimeout(() => { box.hidden = true; }, 400); }
  };
})();
try {   // arriving after a restart: the page is new, so pick the meter up where the old page left it
  const b = Number(sessionStorage.getItem('agenthub:booting') || 0); sessionStorage.removeItem('agenthub:booting');
  if (b && Date.now() - b < 60000) { HubBoot.show('LOADING', 92); addEventListener('load', () => setTimeout(() => HubBoot.finish(), 500), {once: true}); }
} catch (e) {}
restartBtn.onclick = async () => {
  if (!confirm('Restart Agent Hub?')) return;
  window.__hubRestarting = true;
  restartBtn.disabled = true;
  shutdownBtn.disabled = true;
  restartBtn.classList.add('working');
  HubBoot.show('STOPPING'); HubBoot.ease(30, 2);
  try { await fetch('/api/restart', {method: 'POST'}); } catch (e) {}
  setConn(false);
  connLabel.textContent = 'RESTARTING';
  document.title = 'AGENT HUB — Restarting…';
  let tries = 0, wentDown = false;
  const poll = setInterval(async () => {
    tries += 1;
    let ok = false;
    try { const r = await fetch('/api/status', {cache: 'no-store', signal: AbortSignal.timeout(2000)}); ok = r.ok; } catch (e) {}
    if (!ok && !wentDown) { wentDown = true; HubBoot.label('STARTING'); HubBoot.ease(88, 7); }
    // ok before it ever went down is only the old Hub still answering for a moment: keep waiting
    if (ok && (wentDown || tries > 6)) {
      clearInterval(poll); HubBoot.label('LOADING'); HubBoot.set(92);
      try { sessionStorage.setItem('agenthub:booting', String(Date.now())); } catch (e) {}
      window.location.reload(); return;
    }
    if (tries > 60) { window.__hubRestarting = false; clearInterval(poll); HubBoot.stop(); connLabel.textContent = 'DISCONNECTED'; restartBtn.disabled = false; shutdownBtn.disabled = false; restartBtn.classList.remove('working'); }
  }, 1000);
};

async function openApp(id, name) {
  try {
    const res = await fetch(`/api/start/${id}`, {method: 'POST'});
    if (!res.ok) throw new Error(await res.text());
    const data = await res.json();
    window.location.href = data.base_path + '/';
  } catch (err) {
    alert(`Failed to start ${name}: ${err.message}`);
  }
}

function renderShortcuts() {
  shortcutsEl.innerHTML = '';
  for (const id of Object.keys(APPS)) {
    const info = APPS[id];
    if (!info.pinned) continue;
    const btn = document.createElement('button');
    btn.className = 'shortcut-btn';
    btn.title = info.name;
    btn.textContent = info.emoji;
    btn.onclick = () => openApp(id, info.name);
    shortcutsEl.appendChild(btn);
  }
}
renderShortcuts();

// Setup-prerequisite banner: mostly detection only — just says plainly
// what's missing instead of letting a card fail silently the first time you
// click it. A couple of issues (OpenCode, YouTube deps) additionally carry a
// same-machine, reversible install action (see hub/features/setup_actions.py)
// offered as a one-click button here; system-level issues (Node.js,
// Tailscale) only ever offer a copyable command, never auto-run. Checked
// once on load, not polled.
function setupActionHtml(action) {
  if (!action) return '';
  if (action.kind === 'install') {
    return `<button type="button" class="btn setup-action" data-id="${action.id}"
      onclick="runSetupInstall(this)" style="margin-top:8px">${action.label || 'INSTALL'}</button>`;
  }
  if (action.kind === 'link') {
    return `<a class="btn setup-action" href="${action.href}" style="margin-top:8px">${action.label || 'OPEN'}</a>`;
  }
  if (action.kind === 'command') {
    return `<button type="button" class="btn setup-action" data-cmd="${(action.command||'').replace(/"/g,'&quot;')}"
      onclick="copySetupCommand(this)" style="margin-top:8px">${action.label || 'COPY COMMAND'}</button>`;
  }
  return '';
}
window.copySetupCommand = (btn) => {
  const cmd = btn.dataset.cmd || '';
  (navigator.clipboard?.writeText(cmd) || Promise.reject()).catch(() => {});
  const orig = btn.textContent; btn.textContent = 'COPIED';
  setTimeout(() => { btn.textContent = orig; }, 1500);
};
window.runSetupInstall = async (btn) => {
  const id = btn.dataset.id;
  btn.disabled = true; btn.textContent = 'INSTALLING…';
  try {
    const r = await fetch('/api/setup/install/' + encodeURIComponent(id), {method: 'POST'});
    const data = await r.json();
    if (!data.ok) console.warn('setup install failed:', data.log);
    await loadSetupStatus();
  } catch (e) {
    btn.textContent = 'FAILED'; btn.disabled = false;
  }
};
async function loadSetupStatus() {
  const el = document.getElementById('setup-banner');
  try {
    const res = await fetch('/api/setup-status');
    const {issues} = await res.json();
    el.innerHTML = (issues || []).map(i => `
      <div class="setup-issue ${i.severity}">
        <b>${i.title}</b>
        <span class="detail">${i.detail}${i.readme_anchor ? ` — see README${i.readme_anchor}` : ''}</span>
        ${setupActionHtml(i.action)}
      </div>`).join('');
  } catch (e) { /* setup status is non-critical — fail silent */ }
}
loadSetupStatus();

let ACTION_APPS = [];   // tiles backed by MCP verbs, not by a server of their own
let PROPOSALS = [];     // wiring something worked out, waiting for you to say yes
const esc0 = (x) => String(x==null?'':x).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));

// A panel of verbs, drawn here rather than by whatever server supplies them.
// Opening a tile never runs anything; a button does, one press for one verb.
async function openActions(t){
  let host = document.getElementById('act-panel');
  if (!host) {
    host = document.createElement('div');
    host.id = 'act-panel';
    host.style.cssText = 'position:fixed;inset:0;z-index:60;display:flex;align-items:center;'
      + 'justify-content:center;background:rgba(0,0,0,.62)';
    document.body.appendChild(host);
  }
  const draw = (msg) => {
    host.innerHTML = '<div style="background:var(--panel,#0d1247);border:1px solid var(--border-bright,rgba(0,230,118,.45));'
      + 'border-radius:12px;padding:14px;max-width:420px;width:92%;max-height:80vh;overflow:auto">'
      + '<div style="display:flex;align-items:center;gap:9px;margin-bottom:10px">'
      + '<span style="font-size:20px">' + esc0(t.emoji||'') + '</span>'
      + '<b style="color:var(--ink,#d9ffe9)">' + esc0(t.name) + '</b>'
      + '<span style="flex:1"></span><button class="btn" id="act-close">CLOSE</button></div>'
      + '<div style="display:flex;flex-direction:column;gap:7px">'
      + t.tools.map(v => {
          const name = v.name || v, needs = (v.needs || []);
          return '<button class="btn" data-verb="' + esc0(name) + '" style="text-align:left">' + esc0(name)
            + (needs.length ? '<span style="opacity:.6"> …</span>' : '') + '</button>';
        }).join('')
      + '</div><div id="act-msg" style="font-size:12px;color:var(--text-muted,#a8cbb9);margin-top:10px">'
      + esc0(msg||'') + '</div></div>';
    document.getElementById('act-close').onclick = () => host.remove();
    host.querySelectorAll('[data-verb]').forEach(b => b.onclick = async () => {
      const name = b.dataset.verb;
      const spec = (t.tools || []).find(v => (v.name || v) === name) || {};
      const needs = spec.needs || [];
      // A verb that takes arguments asks for them, the same way a waiting
      // automation does, rather than being sent off with nothing.
      const args = {};
      for (const n of needs) {
        const got = prompt(n.label + (n.why ? ' — ' + n.why : ''));
        if (got === null) return;
        args[n.key] = got;
      }
      b.disabled = true;
      draw('Running ' + name + '...');
      try {
        const r = await fetch('/api/action-apps/' + t.id + '/run', {method:'POST',
          headers:{'Content-Type':'application/json'}, body: JSON.stringify({tool: name, args})});
        const text = await r.text();
        let j = {}; try { j = JSON.parse(text); } catch (e) {}
        draw(r.ok ? ((j.text||[]).join(' ').slice(0,300) || 'Done.') : text.slice(0,180));
      } catch (e) { draw(String(e.message || e)); }
    });
  };
  draw('');
}

let APP_LIST = __APP_LIST_JSON__;   // embedded by the server so every tile paints on the first frame; /api/apps keeps it fresh
let EDIT = false;
let _dragCard = null, _dragStartY = 0, _dragPointerId = null;

// A fancier badge icon for a standard feature card, in place of its plain
// registry emoji (which stays as the /api/apps fallback for anything else).
const CARD_ICONS = {
  'file-browser': `<svg viewBox="0 0 24 24" width="24" height="24" aria-hidden="true">
    <defs>
      <radialGradient id="gFolderBadge" cx="35%" cy="30%" r="85%">
        <stop offset="0" stop-color="#ffe9a8"/><stop offset=".5" stop-color="#d4a017"/><stop offset="1" stop-color="#7a5206"/>
      </radialGradient>
      <clipPath id="gFolderClip"><path d="M5 8.3h4.3l1.3 1.4H19a1 1 0 0 1 1 1V17a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V9.3a1 1 0 0 1 1-1Z"/></clipPath>
    </defs>
    <rect width="24" height="24" rx="3" fill="url(#gFolderBadge)"/>
    <g clip-path="url(#gFolderClip)">
      <rect x="0" y="0" width="24" height="9.7" fill="#9a9a9a"/>
      <rect x="0" y="9.7" width="24" height="14.3" fill="#111"/>
    </g>
    <path d="M5 8.3h4.3l1.3 1.4H19a1 1 0 0 1 1 1V17a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V9.3a1 1 0 0 1 1-1Z" fill="none" stroke="#c9c9c9" stroke-width=".6" stroke-linejoin="round"/>
  </svg>`,
};

// File Browser is a standard feature (like OpenCode/YT), not an ingested app —
// it renders as a fixed card via renderFileBrowser(), never in this editable list.
function buildAppCard(info, editable) {
  const id = info.id, running = !!info.running;
  const card = document.createElement('div');
  card.className = 'card app-card';
  card.dataset.id = id;
  card.innerHTML = `
    ${editable ? '<span class="drag-handle" title="Drag to reorder">⠿</span>' : ''}
    <div class="card-emoji">${CARD_ICONS[id] || info.emoji || '📦'}</div>
    <div class="card-body">
      <div class="card-name">${info.name}</div>
      <div class="card-status"><span class="status-dot ${running ? 'running' : ''}"></span>${running ? 'RUNNING' : 'IDLE'}${info.serve === 'direct' ? ' · NEW TAB' : ''}</div>
    </div>
    <div class="card-actions"></div>
    ${editable ? '<span class="wire-out" title="Wire out"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg></span>' : ''}`;
  const actions = card.querySelector('.card-actions');

  const openBtn = document.createElement('button');
  openBtn.className = 'btn';
  openBtn.textContent = running ? 'OPEN' : 'START';
  openBtn.onclick = async () => {
    openBtn.disabled = true;
    openBtn.textContent = running ? 'OPENING…' : 'STARTING…';
    try {
      const res = await fetch(`/api/start/${id}`, {method: 'POST'});
      if (!res.ok) throw new Error(await res.text());
      const data = await res.json();
      if (data.serve === 'direct' && data.open_url) window.open(data.open_url, '_blank');
      else window.location.href = data.base_path + '/';
    } catch (err) {
      toast(`Failed to start ${info.name}: ${err.message}`, 'err');
    } finally {
      openBtn.disabled = false;
      openBtn.textContent = running ? 'OPEN' : 'START';
    }
  };
  actions.appendChild(openBtn);

  if (id === 'file-browser' && SMB_SHORTCUT) {
    const smbBtn = document.createElement('a');
    smbBtn.className = 'btn';
    smbBtn.textContent = SMB_SHORTCUT.emoji + ' SMB';
    // A Mac's SMB client is refused when it connects by IP number but works by host name (diagnosed 2026-10-10 from the
    // Windows security log: the Mac's login failed only by number). `href_mac` is that name form; every other device keeps `href`.
    const onMac = /Macintosh/.test(navigator.userAgent) && !(navigator.maxTouchPoints > 1);   // iPadOS reports "Macintosh" too, but has touch
    smbBtn.href = (onMac && SMB_SHORTCUT.href_mac) || SMB_SHORTCUT.href;
    smbBtn.title = SMB_SHORTCUT.title;
    actions.appendChild(smbBtn);
  }

  if (running) {
    const stopBtn = document.createElement('button');
    stopBtn.className = 'btn stop';
    stopBtn.textContent = 'STOP';
    stopBtn.onclick = async () => {
      stopBtn.disabled = true;
      await fetch(`/api/stop/${id}`, {method: 'POST'});
      refresh();
    };
    actions.appendChild(stopBtn);
  }

  if (editable) {
    card.querySelector('.wire-out').onclick = (e) => { e.stopPropagation(); wireOut(info); };
    card.querySelector('.drag-handle').addEventListener('pointerdown', (e) => startDrag(e, card));
  }
  return card;
}

function render() {
  appsBefore.innerHTML = '';
  for (const info of APP_LIST) {
    if (info.hidden || info.id === 'file-browser') continue;
    appsBefore.appendChild(buildAppCard(info, true));
  }
  for (const t of ACTION_APPS) {
    const card = document.createElement('div');
    card.className = 'card app-card';
    card.innerHTML = '<span class="ico" style="font-size:22px">' + esc0(t.emoji || '[]') + '</span>' + esc0(t.name);
    card.onclick = () => openActions(t);
    appsBefore.appendChild(card);
  }
  // Proposals are not shown here. They belong to the Missions panel, and to the INGEST APP panel
  // when you open it: this grid is for things you have already added.
  const add = document.createElement('div');
  add.className = 'card ingest-card';
  add.innerHTML = '<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 5v14M5 12h14"/></svg>INGEST APP';
  add.onclick = ingestPrompt;
  appsBefore.appendChild(add);
}

function renderFileBrowser() {
  const host = document.getElementById('filebrowser-area');
  if (!host) return;
  host.innerHTML = '';
  const fb = APP_LIST.find(a => a.id === 'file-browser');
  if (fb && !fb.hidden) host.appendChild(buildAppCard(fb, false));
}

// ── reorder + drag-to-trash via Pointer Events — one code path for mouse AND
// touch (unlike HTML5 drag-and-drop, which touch browsers don't fire at all). ──
function startDrag(e, card) {
  if (!EDIT) return;
  e.preventDefault();
  _dragCard = card;
  _dragStartY = e.clientY;
  _dragPointerId = e.pointerId;
  try { card.setPointerCapture(e.pointerId); } catch (err) {}
  card.classList.add('dragging');
  card.style.zIndex = 60;
  document.addEventListener('pointermove', onDragMove);
  document.addEventListener('pointerup', onDragEnd, {once: true});
  document.addEventListener('pointercancel', onDragEnd, {once: true});
}
function onDragMove(e) {
  if (!_dragCard) return;
  e.preventDefault();
  _dragCard.style.transform = `translateY(${e.clientY - _dragStartY}px)`;

  const trash = document.getElementById('trash-zone');
  const tr = trash.getBoundingClientRect();
  const overTrash = e.clientY >= tr.top && e.clientY <= tr.bottom && e.clientX >= tr.left && e.clientX <= tr.right;
  trash.classList.toggle('hot', overTrash);
  if (overTrash) return;

  const siblings = [...appsBefore.querySelectorAll('.app-card')].filter(c => c !== _dragCard);
  for (const sib of siblings) {
    const r = sib.getBoundingClientRect();
    const mid = r.top + r.height / 2;
    const pos = sib.compareDocumentPosition(_dragCard);
    if (e.clientY < mid && (pos & Node.DOCUMENT_POSITION_FOLLOWING)) {
      appsBefore.insertBefore(_dragCard, sib);
      _dragStartY = e.clientY; _dragCard.style.transform = '';
      break;
    }
    if (e.clientY > mid && (pos & Node.DOCUMENT_POSITION_PRECEDING)) {
      appsBefore.insertBefore(_dragCard, sib.nextSibling);
      _dragStartY = e.clientY; _dragCard.style.transform = '';
      break;
    }
  }
}
function onDragEnd(e) {
  document.removeEventListener('pointermove', onDragMove);
  if (!_dragCard) return;
  const card = _dragCard, id = card.dataset.id;
  try { card.releasePointerCapture(_dragPointerId); } catch (err) {}
  card.classList.remove('dragging');
  card.style.transform = ''; card.style.zIndex = '';
  const trash = document.getElementById('trash-zone');
  const wasHot = trash.classList.contains('hot');
  trash.classList.remove('hot');
  _dragCard = null;
  if (wasHot) {
    const info = APP_LIST.find(a => a.id === id);
    if (info) wireOut(info);
    return;
  }
  const order = [...appsBefore.querySelectorAll('.app-card')].map(c => c.dataset.id);
  fetch('/api/apps/reorder', {method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({order})}).then(refresh);
}

async function wireOut(info) {
  const purge = info.source && info.source !== 'wired-in';
  const msg = info.builtin
    ? `Wire out "${info.name}"? Its repo on disk is untouched — restore it later with /api/apps/${info.id}/restore.`
    : `Wire out "${info.name}"${purge ? ' and delete its clone' : ''}?`;
  if (!confirm(msg)) return;
  await fetch(`/api/apps/${info.id}${purge ? '?purge=1' : ''}`, {method: 'DELETE'});
  toast(`${info.name} wired out`);
  refresh();
}

// Adding something to the hub is one question with more than one answer: a web
// app you point at, or something already worked out and waiting to be installed.
// Both arrive here, so both are offered here rather than in two unrelated places.
async function ingestPrompt() {
  let ready = [];
  try { ready = (await (await fetch('/api/proposals', {cache:'no-store'})).json()).proposals || []; }
  catch (e) {}

  const host = document.createElement('div');
  host.id = 'ingest-panel';
  host.style.cssText = 'position:fixed;inset:0;z-index:60;display:flex;align-items:center;'
    + 'justify-content:center;background:rgba(0,0,0,.62)';
  document.body.appendChild(host);

  const rows = ready.map(pr => {
    const pct = pr.confidence == null ? '' : ' \u00b7 ' + Math.round(pr.confidence * 100) + '% sure';
    return '<div class="ing-row"><div style="flex:1;min-width:0">'
      + '<div style="font-weight:600">' + esc0(pr.name) + '</div>'
      + '<div style="font-size:11.5px;opacity:.72">' + esc0(pr.why || '') + pct + '</div></div>'
      + '<button class="btn go" data-add="' + pr.id + '">ADD</button>'
      + '<button class="btn" data-drop="' + pr.id + '">DISMISS</button></div>';
  }).join('');

  host.innerHTML = '<div style="background:var(--panel,#0d1247);border:1px solid var(--border-bright,rgba(0,230,118,.45));'
    + 'border-radius:12px;padding:15px;max-width:460px;width:92%;max-height:84vh;overflow:auto">'
    + '<div style="display:flex;align-items:center;margin-bottom:11px">'
    + '<b style="color:var(--ink,#d9ffe9)">Add to the hub</b><span style="flex:1"></span>'
    + '<button class="btn" id="ing-close">CLOSE</button></div>'
    + (rows ? '<div style="font-size:11.5px;opacity:.72;margin-bottom:6px">Worked out already \u2014 press ADD to wire it in</div>' + rows
            : '<div style="font-size:11.5px;opacity:.72;margin-bottom:10px">Nothing is waiting to be wired in.</div>')
    + '<div style="border-top:1px solid var(--border-dim,rgba(0,230,118,.22));margin:12px 0 10px"></div>'
    + '<div style="font-size:11.5px;opacity:.72;margin-bottom:7px">Or bring in a web app from a git URL</div>'
    + '<div class="ing-row"><input id="ing-url" placeholder="https://github.com/\u2026" style="flex:1">'
    + '<button class="btn go" id="ing-go">INGEST</button></div>'
    + '<div id="ing-msg" style="font-size:12px;color:var(--text-muted,#a8cbb9);margin-top:9px"></div></div>';

  const close = () => host.remove();
  document.getElementById('ing-close').onclick = close;
  host.onclick = (e) => { if (e.target === host) close(); };

  host.querySelectorAll('[data-add]').forEach(b => b.onclick = async () => {
    b.disabled = true;
    await fetch('/api/proposals/' + b.dataset.add + '/accept', {method: 'POST'});
    close(); refresh();
  });
  host.querySelectorAll('[data-drop]').forEach(b => b.onclick = async () => {
    b.disabled = true;
    await fetch('/api/proposals/' + b.dataset.drop, {method: 'DELETE'});
    close(); refresh();
  });

  document.getElementById('ing-go').onclick = async () => {
    const url = (document.getElementById('ing-url').value || '').trim();
    const msg = document.getElementById('ing-msg');
    if (!url) { msg.textContent = 'Paste a git URL first.'; return; }
    msg.textContent = 'Starting\u2026';
    try {
      const res = await fetch('/api/apps/ingest', {method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({url})});
      if (!res.ok) throw new Error(await res.text());
      close();
      toast('Ingest mission started \u2014 review it on /missions, then APPLY to wire it in.');
      setTimeout(() => { window.location.href = '/missions'; }, 1200);
    } catch (e) { msg.textContent = 'Ingest failed: ' + e.message; }
  };
}

const editToggle = document.getElementById('edit-toggle');
editToggle.onclick = () => {
  if(window.__hubBoard&&__hubBoard.applyUi({board:'tidy'}))return;
  EDIT = !EDIT;
  document.body.classList.toggle('edit-mode', EDIT);
  editToggle.classList.toggle('on', EDIT);
  render();
};

const connLabel = document.getElementById('conn-label');
const connDot   = document.getElementById('conn-dot');
const orbHome   = document.getElementById('orb-home');

let orbMark = null;
window.__hubSuspendView = (permanent) => { if(window.HubVoice)HubVoice.close(); if(window.__hubReleaseMic)window.__hubReleaseMic(); if(permanent){if(orbMark){orbMark.destroy();orbMark=null;}quiesceLivePage();}else window.__hubPageTasks.pause(); };
window.__hubRefreshView=refresh;
// The orb takes you back to the landing page (the screen with START / ENTER).
orbHome.onclick = () => {
  const back = () => { location.href = '/offline.html'; };
  if (window.DepthLift) DepthLift.go('landing', back, orbHome); else back();
};
function mountOrb() {
  if (orbMark) return;
  if (window.__hubPhone && window.__hubPhone()) return;     // a phone keeps the orb as its still picture: three live canvases (one of them WebGL) for a 30 px button held every frame at 50 ms or more
  try {
    if (window.AgentHubMark && !/nomark/.test(location.hash))
      orbMark = AgentHubMark.mount(document.getElementById('orb-host'), {state: 'live', size: 40, shell: true, glowSize: 0.6, glowAlpha: 0.7, prewarm: false});
    // At this size the tetrahedral core is what should read: brighten it, and let the globe sit behind it, faint.
    const host = document.getElementById('orb-host'), core = orbMark && orbMark.core && orbMark.core.getCanvas && orbMark.core.getCanvas();
    if (core) core.style.filter = 'brightness(2.4) saturate(1.15)';
    host.querySelectorAll('canvas').forEach((c) => { if (c !== core) c.style.opacity = '0.55'; });
  } catch (e) { orbMark = null; }
}
if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',mountOrb,{once:true});else mountOrb();

function setConn(live) {
  if (window.__hubConnWas !== undefined && window.__hubConnWas !== live) {
    try { window.dispatchEvent(new CustomEvent('hub-log', {detail: {kind: 'hub', text: live ? 'Hub is on again' : window.__hubShuttingDown ? 'Hub turned off from the dashboard' : window.__hubRestarting ? 'Hub restarting: turned off, then on again' : 'Hub not answering: it is off or unreachable'}})); } catch (e) {}
  }
  window.__hubConnWas = live;
  orbHome.classList.toggle('down', !live);
  if (orbMark) { try { orbMark.setState(live ? 'live' : 'dormant'); } catch (e) {} }
  connLabel.textContent = live ? 'LIVE' : 'DISCONNECTED';
  connLabel.classList.toggle('live', live);
  connLabel.classList.toggle('down', !live);
  connDot.classList.toggle('live', live);
}

async function refresh() {
  if (window.__hubDormant || window.__hubViewSuspended) return;
  const generation=window.__hubViewGeneration||0;
  let statusConfirmed = false;     // the dormant screen has taken over this window
  try {
    // fire all three at once — they used to run one after another, so the menu waited for the sum
    const _o = (ms) => ({cache: 'no-store', signal: AbortSignal.timeout(ms)});
    const pApps = fetch('/api/apps', _o(4000)).then(r => r.ok ? r.json() : null).catch(() => null);
    // `ytdlOpen` is a `let` declared further down this script: on the FIRST refresh() (called before that line runs)
    // even `typeof ytdlOpen` throws (temporal dead zone) — that threw into the catch below and showed DISCONNECTED on
    // every page load until the next poll. Guard it.
    let _ytClosed = true;
    try { _ytClosed = (typeof ytdlOpen !== 'undefined') ? !ytdlOpen : true; } catch (e) { _ytClosed = true; }
    const pYt = _ytClosed
      ? fetch('/api/youtube-dl/status', _o(4000)).then(r => r.ok ? r.json() : null).catch(() => null)
      : Promise.resolve(null);
    const res = await fetch('/api/status', {signal: AbortSignal.timeout(4000)});
    if (!res.ok) throw new Error('bad status');
    await res.json();
    statusConfirmed = true;
    if(window.__hubViewSuspended||generation!==(window.__hubViewGeneration||0))return;
    setConn(true);
    downCount = 0;
    showAutoLlm(true);        // back online: the card's buttons mean something again
    ytAppArea.style.display = '';
    ytdlAppArea.style.display = '';
    powerWrap.style.display = '';
    // The page is already drawn (embedded first render) and the hub answered: that is readiness. Nothing below may
    // hold it back - the app lists and proposals are refinements, and a slow one used to stall the Depth Lift.
    window.__hubSetViewStatus({page:'home',state:'up',at:Date.now()});
    await window.__hubWaitForTransition();
    if(window.__hubViewSuspended||generation!==(window.__hubViewGeneration||0))return;
    { const a = await pApps; if (a) { APP_LIST = a.apps || APP_LIST; } }
    try { ACTION_APPS = (await (await fetch('/api/action-apps',{cache:'no-store',signal:AbortSignal.timeout(4000)})).json()).apps || []; } catch(e) {}
    try { PROPOSALS = (await (await fetch('/api/proposals',{cache:'no-store',signal:AbortSignal.timeout(4000)})).json()).proposals || []; } catch(e) {}
    // Lightweight YT-DL status, no websocket — so a device whose card is
    // COLLAPSED (or another device entirely, e.g. phone while PC downloads)
    // still shows "downloading"/"queued" instead of a stale "IDLE" until
    // someone happens to expand it. Skipped once the card's own live WS is
    // driving the status line for real (ytdlOpen) so the two never fight.
    try {
      if (typeof ytdlOpen !== 'undefined' && !ytdlOpen) {
        const s = await pYt;
        if (s) {
          const line = document.getElementById('ytdl-status-line');
          if (line) {
            const text = s.busy
              ? (s.title ? `DOWNLOADING: ${s.title}` : `DOWNLOADING ${s.progress.toFixed(0)}%`)
              : (s.queue_length ? `${s.queue_length} QUEUED` : 'IDLE');
            line.innerHTML = `<span class="status-dot ${s.busy ? 'running' : ''}"></span>${text}`;
          }
        }
      }
    } catch (e) { /* non-critical — leave whatever the status line last showed */ }
    if(window.__hubViewSuspended||generation!==(window.__hubViewGeneration||0))return;
    await window.__hubWaitForTransition();
    if(window.__hubViewSuspended||generation!==(window.__hubViewGeneration||0))return;
    if (!_dragCard) { render(); renderFileBrowser(); }   // don't yank the DOM mid-gesture
    window.__hubSetViewStatus({page:'home',state:'up',at:Date.now()});
  } catch (err) {
    if (statusConfirmed) {
      // A UI render error is not evidence of a lost network connection.
      console.warn('Agent Hub UI refresh failed after a successful status response:', err);
      window.__hubUiError = String(err && (err.stack || err.message) || err);
      return;
    }
    // One slow /api/status poll (>4s) must NOT yank the cards out of the layout —
    // that's what made MISSIONS / GRAPH look "unclickable" for a beat. Only react
    // once we've missed two polls in a row.
    downCount += 1;
    if (downCount >= 2) setConn(false);
    // Keep the actual Home layout intact while fading it out.
    // Hub is down → show the DORMANT screen right here. A reload depended on the service
    // worker still holding the page, which a phone can evict; this uses a copy fetched
    // while the hub was up, so it works with the worker absent or empty.
    if (downCount >= 2 && !window.__hubRestarting) enterDormant();
  }
}

// ── Dormant screen that does not depend on the service worker ─────────────────
const MARK_URL = '__MARK_URL__';
const OFFLINE_CACHE = '__OFFLINE_CACHE__';
let dormantHtml = null, dormantMark = null;
async function prepareDormant() {
  try {
    await window.__hubWaitForTransition();
    if(window.__hubViewSuspended)return;
    const [h, m] = await Promise.all([fetch('/offline.html', {cache: 'no-store'}), fetch(MARK_URL, {cache: 'no-store'})]);
    await window.__hubWaitForTransition();
    if(window.__hubViewSuspended)return;
    if (h.ok) dormantHtml = await h.text();
    if (m.ok) dormantMark = await m.text();
    // keep this device's cache stocked too, so a relaunch with the hub down still finds the page
    if ('caches' in window) {
      const c = await caches.open(OFFLINE_CACHE);
      await Promise.all(['/offline.html', MARK_URL, '/theme.css', '/favicon-256.png', '/favicon.svg', '/smith-icon.png'].map(async (u) => {
        try { if (!(await c.match(u))) { const r = await fetch(u); if (r.ok) await c.put(u, r); } } catch (e) {}
      }));
    }
  } catch (e) { /* the service worker is still the fallback */ }
}
// Everything the live page started - timers, animation loops, sockets - must stop before the dormant page
// takes the window over, or it keeps running behind it (it did, and a phone does not have the headroom).
function quiesceLivePage() {
  try { if (window.HubVoice) HubVoice.close(); } catch (e) {}
  // Dispose the header renderer before cancelling its pending frame. An in-place rewrite keeps window globals alive.
  if (orbMark) { orbMark.destroy(); orbMark = null; }
  try { if (window.__hubReleaseMic) window.__hubReleaseMic(); } catch (e) {}      // the dormant screen must not keep the microphone the live page opened
  try {
    if(window.__hubPageTasks)window.__hubPageTasks.stop();
    (window.__socks || []).forEach((s) => { try { s.onclose = s.onerror = s.onmessage = null; s.close(); } catch (e) {} });
  } catch (e) {}
}
async function enterDormant() {
  if (window.__hubDormant) return;
  window.__hubDormant = true;
  let html = dormantHtml;
  if (!html && 'caches' in window) {
    try { const r = await caches.match('/offline.html'); if (r) html = await r.text(); } catch (e) {}
  }
  if (!html) { location.reload(); return; }
  if (dormantMark) {      // inline the script too: nothing else is needed from the network
    html = html.replace('<script src="' + MARK_URL + '"><\\/script>',
                        () => '<script>' + dormantMark.replace(/<\\/script/gi, '<\\\\/script') + '<\\/script>');
  }
  if (window.DepthLift) DepthLift.dispose();
  const reduce = matchMedia('(prefers-reduced-motion: reduce)').matches || document.hidden;
  if (!reduce) {
    try { await document.body.animate([{opacity:1},{opacity:0}], {duration:400,fill:'forwards'}).finished; } catch(e) {}
  }
  html = html.replace('<head>', '<head><script>window.__hubDropFade=true;<\\/script>');
  quiesceLivePage();
  document.open(); document.write(html); document.close();
}

render(); renderFileBrowser();      // instant first paint from the embedded list
refresh();
setInterval(refresh, 5000);
setTimeout(prepareDormant, 1500);

if ('serviceWorker' in navigator) {
  navigator.serviceWorker.register('/sw.js').catch(() => {});
}

// ── YouTube Upload (expandable card, not a spawned app) ─────────────────────

const ytHeader     = document.getElementById('yt-header');
const ytToggleBtn  = document.getElementById('yt-toggle-btn');
const ytExpanded   = document.getElementById('yt-expanded');
const ytStatusLine = document.getElementById('yt-status-line');
const ytSourcesEl  = document.getElementById('yt-sources');
const ytManualBtn  = document.getElementById('yt-manual-btn');
const ytManualWrap = document.getElementById('yt-manual-wrap');
const ytManualPath = document.getElementById('yt-manual-path');
const ytDetails    = document.getElementById('yt-details');
const ytThumbImg   = document.getElementById('yt-thumb-preview');
const ytTitle      = document.getElementById('yt-title');
const ytDesc       = document.getElementById('yt-description');
const ytTags       = document.getElementById('yt-tags');
const ytPrivacy    = document.getElementById('yt-privacy');
const ytUploadBtn  = document.getElementById('yt-upload-btn');
const ytProgWrap   = document.getElementById('yt-progress-wrap');
const ytProgFill   = document.getElementById('yt-progress-fill');
const ytProgText   = document.getElementById('yt-progress-text');
const ytResultEl   = document.getElementById('yt-result');

let ytOpen = false;
let ytSelected = null;
// True only between starting an upload here and handling its completion. The
// server replays the last upload's 'done' event to every socket that connects
// (so a reloaded page can still see the result) — without this guard, merely
// EXPANDING the card would receive that stale 'done' and auto-collapse the card
// ~4s later, making it impossible to set up a new upload.
let ytUploadActive = false;

function ytSetStatus(text, running) {
  ytStatusLine.innerHTML = `<span class="status-dot ${running ? 'running' : ''}"></span>${text}`;
}

async function ytToggle() {
  if (ytOpen) { ytCollapse(); return; }
  ytOpen = true;
  ytExpanded.classList.add('open');
  ytToggleBtn.textContent = 'COLLAPSE';
  ytConnectWs();

  const [accounts, sources] = await Promise.all([
    fetch('/api/youtube/accounts').then(r => r.json()),
    fetch('/api/youtube/sources').then(r => r.json()),
  ]);

  const accSel = document.getElementById('yt-account');
  // A channel with no token has never been authorized: say so here rather than
  // letting the first upload stop halfway on a Google sign-in the user expected.
  accSel.innerHTML = accounts.map(a =>
    `<option value="${a.tag}">${a.tag}${a.authorized ? '' : ' — needs sign-in'}</option>`).join('');
  if (!accounts.length) accSel.innerHTML = '<option value="">No channels — add one in Settings</option>';

  ytSourcesEl.innerHTML = '';
  if (!sources.length) {
    ytSourcesEl.innerHTML = '<div style="padding:14px;font-size:12px;color:var(--text-faint)">No finished Movie Clipper edits found.</div>';
  }
  for (const s of sources) {
    const row = document.createElement('div');
    row.className = 'yt-source-row';
    row.innerHTML = `
      ${s.has_thumbnail
        ? `<img class="yt-source-thumb" src="/api/youtube/thumbnail/${encodeURIComponent(s.id)}">`
        : `<div class="yt-source-thumb yt-no-thumb">🎬</div>`}
      <div class="yt-source-info">
        <div class="yt-source-title">${s.title}</div>
        <div class="yt-source-meta">${s.size_mb} MB · ${s.date}${s.has_thumbnail ? ' · has thumbnail' : ''}</div>
      </div>
    `;
    row.onclick = () => ytSelectSource(s, row);
    ytSourcesEl.appendChild(row);
  }
}

function ytSelectSource(s, rowEl) {
  ytSelected = {
    video_path: s.video_path,
    source_id: s.id,
  };
  document.querySelectorAll('.yt-source-row').forEach(r => r.classList.remove('selected'));
  if (rowEl) rowEl.classList.add('selected');
  ytManualWrap.style.display = 'none';

  ytTitle.value = s.title || '';
  ytDesc.value = s.description || '';
  ytTags.value = (s.tags || []).join(', ');

  if (s.has_thumbnail) {
    ytThumbImg.src = `/api/youtube/thumbnail/${encodeURIComponent(s.id)}`;
    ytThumbImg.style.display = 'block';
  } else {
    ytThumbImg.style.display = 'none';
  }
  ytDetails.style.display = 'block';
}

ytManualBtn.onclick = () => {
  ytManualWrap.style.display = 'block';
  document.querySelectorAll('.yt-source-row').forEach(r => r.classList.remove('selected'));
  ytSelected = {manual: true};
  ytThumbImg.style.display = 'none';
  ytTitle.value = '';
  ytDesc.value = '';
  ytTags.value = '';
  ytDetails.style.display = 'block';
};

ytUploadBtn.onclick = async () => {
  let videoPath = ytSelected && ytSelected.manual ? ytManualPath.value.trim() : (ytSelected && ytSelected.video_path);
  if (!videoPath) { alert('Pick a source or enter a path first.'); return; }
  if (!ytTitle.value.trim()) { alert('Title is required.'); return; }

  const payload = {
    account: document.getElementById('yt-account').value,
    video_path: videoPath,
    title: ytTitle.value.trim(),
    description: ytDesc.value,
    tags: ytTags.value,
    privacy: ytPrivacy.value,
    source_id: ytSelected && ytSelected.source_id ? ytSelected.source_id : null,
  };

  ytUploadBtn.disabled = true;
  ytDetails.style.display = 'none';
  ytProgWrap.style.display = 'block';
  ytResultEl.style.display = 'none';
  ytSetStatus('UPLOADING', true);

  try {
    const res = await fetch('/api/youtube/upload', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(payload),
    });
    if (!res.ok) throw new Error(await res.text());
    ytUploadActive = true;
  } catch (err) {
    ytProgWrap.style.display = 'none';
    ytResultEl.style.display = 'block';
    ytResultEl.textContent = `Failed to start: ${err.message}`;
    ytUploadBtn.disabled = false;
    ytSetStatus('IDLE', false);
  }
};

function ytCollapse() {
  ytOpen = false;
  ytUploadActive = false;
  ytDisconnectWs();
  ytExpanded.classList.remove('open');
  ytDetails.style.display = 'none';
  ytManualWrap.style.display = 'none';
  ytProgWrap.style.display = 'none';
  ytResultEl.style.display = 'none';
  ytUploadBtn.disabled = false;
  ytSelected = null;
  ytToggleBtn.textContent = 'EXPAND';
  ytSetStatus('IDLE', false);
}

ytHeader.onclick = ytToggle;

const ytWsProto = location.protocol === 'https:' ? 'wss:' : 'ws:';
// The websocket lives only while the card is expanded — opened on EXPAND,
// closed on collapse (which auto-fires a few seconds after success). A
// persistent always-open socket would hold the server's graceful shutdown
// hostage for nothing. Progress made while collapsed isn't lost: the server
// replays all lines on connect.
let ytWs = null;
function ytConnectWs() {
  if (ytWs) return;
  const ws = new WebSocket(`${ytWsProto}//${location.host}/ws/youtube`); (window.__socks = window.__socks || []).push(ws);
  ytWs = ws;
  ws.onmessage = ev => {
    const d = JSON.parse(ev.data);
    if (d.type === 'line') {
      ytProgFill.style.width = d.progress + '%';
      ytProgText.textContent = d.progress + '%';
    } else if (d.type === 'done') {
      // Ignore a replayed 'done' from a prior upload (e.g. on card expand) —
      // only react to the completion of an upload started in this session.
      if (!ytUploadActive) return;
      ytUploadActive = false;
      ytProgWrap.style.display = 'none';
      ytResultEl.style.display = 'block';
      ytUploadBtn.disabled = false;
      if (d.ok && d.result && d.result.url) {
        ytResultEl.innerHTML = `✅ Uploaded — <a href="${d.result.url}" target="_blank">watch it</a>`;
        ytSetStatus('DONE', false);
        setTimeout(ytCollapse, 4000);
      } else {
        ytResultEl.textContent = '❌ Upload failed — check the account/credentials and try again.';
        ytSetStatus('FAILED', false);
      }
    }
  };
  ws.onclose = () => {
    if (ytWs !== ws) return;  // closed on purpose by ytDisconnectWs
    ytWs = null;
    if (ytOpen) setTimeout(() => { if (ytOpen) ytConnectWs(); }, 3000);
  };
}
function ytDisconnectWs() {
  const ws = ytWs;
  ytWs = null;
  if (ws) ws.close();
}

// ── YouTube Download (expandable card, same shape as Upload) ────────────────

const ytdlHeader     = document.getElementById('ytdl-header');
const ytdlToggleBtn  = document.getElementById('ytdl-toggle-btn');
const ytdlExpanded   = document.getElementById('ytdl-expanded');
const ytdlStatusLine = document.getElementById('ytdl-status-line');
const ytdlUrl        = document.getElementById('ytdl-url');
const ytdlFormatSlider = document.getElementById('ytdl-format-slider');
const ytdlDownloadBtn = document.getElementById('ytdl-download-btn');
const ytdlActiveTitle = document.getElementById('ytdl-active-title');
const ytdlProgWrap   = document.getElementById('ytdl-progress-wrap');
const ytdlProgFill   = document.getElementById('ytdl-progress-fill');
const ytdlProgText   = document.getElementById('ytdl-progress-text');
const ytdlResultEl   = document.getElementById('ytdl-result');
const ytdlQueueList  = document.getElementById('ytdl-queue-list');
const ytdlQueueRows  = document.getElementById('ytdl-queue-rows');

// Icon slider: click either side to pick the format — data-value on the
// wrapper drives both the sliding thumb and which label lights up (CSS).
ytdlFormatSlider.querySelectorAll('.fmt-slider-opt').forEach(opt => {
  opt.onclick = () => { ytdlFormatSlider.dataset.value = opt.dataset.fmt; };
});
function ytdlSelectedFormat() { return ytdlFormatSlider.dataset.value; }

function esc(s) {
  const d = document.createElement('div');
  d.textContent = s == null ? '' : String(s);
  return d.innerHTML;
}

const YTDL_FMT_ICON = {
  video: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="5" width="15" height="14" rx="2"/><path d="M17 9.5 22 6v12l-5-3.5"/></svg>',
  audio: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/></svg>',
};

// One row per WAITING item — the active download is shown separately via
// ytdlActiveTitle/ytdlProgWrap above, never listed here. Rows carry their
// own swap (format) / delete controls since they're only valid pre-start.
function ytdlRenderQueue(queue) {
  if (!queue || !queue.length) { ytdlQueueList.style.display = 'none'; ytdlQueueRows.innerHTML = ''; return; }
  ytdlQueueList.style.display = 'block';
  ytdlQueueRows.innerHTML = queue.map(item => `
    <div class="yt-queue-row" data-id="${item.id}">
      <button type="button" class="yt-queue-fmt-toggle" data-id="${item.id}" data-fmt="${item.format}"
              title="Swap to ${item.format === 'video' ? 'audio' : 'video'}">${YTDL_FMT_ICON[item.format]}</button>
      <span class="yt-queue-url">${esc(item.url)}</span>
      <button type="button" class="yt-queue-del" data-id="${item.id}" title="Remove from queue"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg></button>
    </div>`).join('');
}

// Event delegation — rows are rebuilt wholesale on every queue_update, so
// listeners go on the (stable) container instead of each row.
ytdlQueueRows.onclick = async (ev) => {
  const swapBtn = ev.target.closest('.yt-queue-fmt-toggle');
  const delBtn = ev.target.closest('.yt-queue-del');
  if (swapBtn) {
    const next = swapBtn.dataset.fmt === 'video' ? 'audio' : 'video';
    try {
      await fetch(`/api/youtube-dl/queue/${swapBtn.dataset.id}/format`, {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({format: next}),
      });
      // Server broadcasts queue_update to every connected tab, including
      // this one — no need to hand-patch the DOM here.
    } catch (e) { /* ignore — the row just won't have changed */ }
  } else if (delBtn) {
    try { await fetch(`/api/youtube-dl/queue/${delBtn.dataset.id}`, {method: 'DELETE'}); }
    catch (e) { /* ignore */ }
  }
};
// Lines from the ACTUAL bundled youtube/ytdl.py that mark ffmpeg post-
// processing (no % available for this phase, unlike the download itself) —
// see ytdlWs.onmessage below. Audio and video use different wording
// ("Square-cropping cover" / "Converting thumbnail → JPEG", "Embedding
// cover art" / "Embedding poster") — matched against the standalone
// yt-fetch project's wording once before; this is the real script's text.
const YTDL_PROCESSING_RE = /post-processing|cropping cover|Converting thumbnail|Embedding cover art|Embedding poster/i;

let ytdlOpen = false;
let ytdlActive = false;  // see ytUploadActive — guards against replayed 'done' on expand

function ytdlSetStatus(text, running) {
  ytdlStatusLine.innerHTML = `<span class="status-dot ${running ? 'running' : ''}"></span>${text}`;
}

function ytdlToggle() {
  if (ytdlOpen) { ytdlCollapse(); return; }
  ytdlOpen = true;
  ytdlExpanded.classList.add('open');
  ytdlToggleBtn.textContent = 'COLLAPSE';
  ytdlConnectWs();
}

function ytdlCollapse() {
  ytdlOpen = false;
  ytdlActive = false;
  ytdlDisconnectWs();
  ytdlExpanded.classList.remove('open');
  ytdlProgWrap.style.display = 'none';
  ytdlProgFill.classList.remove('processing');
  ytdlActiveTitle.style.display = 'none';
  ytdlResultEl.style.display = 'none';
  ytdlToggleBtn.textContent = 'EXPAND';
  ytdlUrl.value = '';
  ytdlSetStatus('IDLE', false);
  // Deliberately NOT touching ytdlQueueList/ytdlQueueRows here — waiting
  // items are a server-side fact independent of whether this card is open;
  // collapsing just stops watching, it doesn't cancel anything queued.
}

ytdlHeader.onclick = ytdlToggle;

ytdlDownloadBtn.onclick = async () => {
  const url = ytdlUrl.value.trim();
  if (!url) { alert('Paste a YouTube URL first.'); return; }

  const payload = {url, format: ytdlSelectedFormat()};
  // Never disabled: the backend now queues a request instead of rejecting it
  // when one's already running, so clicking again (to line up another URL)
  // is always valid, not just when idle.

  try {
    const res = await fetch('/api/youtube-dl/download', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(payload),
    });
    if (!res.ok) throw new Error(await res.text());
    const data = await res.json();
    ytdlUrl.value = '';
    if (data.queued) return;  // queue_update (broadcast) renders the new row
    ytdlActive = true;
    ytdlProgWrap.style.display = 'block';
    ytdlResultEl.style.display = 'none';
    ytdlActiveTitle.style.display = 'none';
    ytdlActiveTitle.textContent = '';
    ytdlProgFill.classList.remove('processing');
    ytdlProgFill.style.width = '0%';
    ytdlProgText.textContent = '0%';
    ytdlSetStatus('DOWNLOADING', true);
  } catch (err) {
    ytdlResultEl.style.display = 'block';
    ytdlResultEl.textContent = `Failed to start: ${err.message}`;
  }
};

// Same expand-only lifecycle as the upload card's socket.
let ytdlWs = null;
function ytdlConnectWs() {
  if (ytdlWs) return;
  const ws = new WebSocket(`${ytWsProto}//${location.host}/ws/youtube-dl`); (window.__socks = window.__socks || []).push(ws);
  ytdlWs = ws;
  ws.onmessage = ev => {
    const d = JSON.parse(ev.data);
    if (d.type === 'line') {
      // A live line means a download is in flight — even one started on ANOTHER
      // device. Mark it active so its 'done' isn't dropped by the guard below
      // (that drop left this tab stuck on PROCESSING + the last title).
      ytdlActive = true;
      ytdlProgWrap.style.display = 'block';
      ytdlResultEl.style.display = 'none';
      if (d.title) {
        ytdlActiveTitle.textContent = d.title;
        ytdlActiveTitle.style.display = 'block';
      }
      if (YTDL_PROCESSING_RE.test(d.text)) {
        ytdlProgFill.classList.add('processing');
        ytdlProgText.textContent = 'PROCESSING…';
        ytdlSetStatus('PROCESSING', true);
      } else if (d.text.startsWith('Downloading:')) {
        ytdlProgFill.classList.remove('processing');
        ytdlProgFill.style.width = d.progress + '%';
        ytdlProgText.textContent = d.progress.toFixed(0) + '%';
        ytdlSetStatus('DOWNLOADING', true);
      }
    } else if (d.type === 'queue_update') {
      // Full snapshot, broadcast to every connected tab on any queue change
      // (add/swap/delete/dequeue) — always just re-render, never patch.
      ytdlRenderQueue(d.queue);
    } else if (d.type === 'done') {
      if (!ytdlActive) return;  // ignore a replayed 'done' from a prior download
      const hasNext = d.queue_remaining > 0;
      ytdlProgFill.classList.remove('processing');
      ytdlResultEl.style.display = 'block';
      if (d.ok) {
        ytdlResultEl.textContent = `✅ Saved: ${(d.result && d.result.saved_to) || 'done'}`
          + (hasNext ? ' — starting next queued download…' : '');
        ytdlSetStatus('DONE', false);
      } else {
        const why = d.result && d.result.error;
        ytdlResultEl.textContent = (why ? ('❌ ' + why) : '❌ Download failed — check the URL and try again.')
          + (hasNext ? ' — starting next queued download…' : '');
        ytdlSetStatus('FAILED', false);
      }
      if (hasNext) {
        // A queued item auto-starts server-side — stay "active" so ITS
        // 'done' isn't ignored, and reset the visible progress for it
        // shortly (the backend needs a moment to spawn the next process).
        // Its own queue_update (item removed) arrives separately.
        setTimeout(() => {
          ytdlResultEl.style.display = 'none';
          ytdlActiveTitle.style.display = 'none';
          ytdlActiveTitle.textContent = '';
          ytdlProgFill.style.width = '0%';
          ytdlProgText.textContent = '0%';
          ytdlSetStatus('DOWNLOADING', true);
        }, 1500);
      } else {
        ytdlActive = false;
        ytdlProgWrap.style.display = 'none';
        ytdlActiveTitle.style.display = 'none';
        setTimeout(ytdlCollapse, 4000);
      }
    }
  };
  ws.onclose = () => {
    if (ytdlWs !== ws) return;  // closed on purpose by ytdlDisconnectWs
    ytdlWs = null;
    if (ytdlOpen) setTimeout(() => { if (ytdlOpen) ytdlConnectWs(); }, 3000);
  };
}
function ytdlDisconnectWs() {
  const ws = ytdlWs;
  ytdlWs = null;
  if (ws) ws.close();
}
</script>

<script>
// ── OpenCode card — links to Missions / Agents / Graph; QUICK CHAT = raw scratch UI
(function () {
  const scratchBtn = document.getElementById('oc-scratch-btn');
  const statusEl   = document.getElementById('oc-status-line');
  const mcpWire    = document.getElementById('mcp-wire');
  let windowsMcp = null;

  const PC_CONTROL_HERE = __PC_CONTROL__;      // false on a Mac or Linux: PC control drives Windows only (hub/platforms.py); the button stays and says so
  function paintMcp(server) {
    windowsMcp = server || null;
    const usable = !!(server && server.installed);
    const on = !!(usable && server.enabled);
    mcpWire.disabled = false;                   // a click on a not-installed one says how to add it, instead of doing nothing
    mcpWire.classList.toggle('on', on);
    mcpWire.classList.toggle('off', !on);
    mcpWire.title = usable ? `PC control: ${on ? 'ON — TALK can control this PC' : 'OFF'}`
                           : (PC_CONTROL_HERE ? 'PC control is not installed: click for how to add it' : 'PC control is not available on this computer');
    mcpWire.setAttribute('aria-label', mcpWire.title);
  }
  async function syncMcp() {
    try {
      const data = await (await fetch('/api/mcp', {cache:'no-store'})).json();
      paintMcp((data.servers || []).find(s => s.pc || s.name === 'windows'));
    } catch (e) { paintMcp(null); }
  }
  mcpWire.onclick = async () => {
    if (!windowsMcp || !windowsMcp.installed) {
      toast(PC_CONTROL_HERE ? 'PC control is not installed yet. Settings > Tools > PC control > INSTALL adds it.'
                            : 'PC control is not available on this computer.', 'err');
      return;
    }
    const on = !windowsMcp.enabled;
    mcpWire.disabled = true;
    try {
      const res = await fetch('/api/mcp/windows/enabled', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({enabled:on})});
      if (!res.ok) throw new Error(await res.text());
      const data = await res.json();
      const confirmed = (data.servers || []).find(s => s.pc || s.name === 'windows');
      paintMcp(confirmed);
      if (confirmed) window.dispatchEvent(new CustomEvent('hub-log', {detail:{kind:'hub', text:'MCP / PC control ' + (confirmed.enabled ? 'ON' : 'OFF')}}));
      toast(on ? 'PC control ON — TALK can now open apps, Edge, YouTube and web searches. New OpenCode and Mission workspaces get PC control.' : 'PC control OFF — TALK, new OpenCode chats, and new Mission workspaces cannot control this computer.');
    } catch (e) { window.dispatchEvent(new CustomEvent('hub-log', {detail:{kind:'hub', text:'MCP / PC control could not change: ' + (e.message || e), err:true}})); toast('PC control could not change: ' + (e.message || e), 'err'); await syncMcp(); }
  };

  scratchBtn.onclick = async () => {
    scratchBtn.disabled = true; scratchBtn.textContent = 'STARTING…';
    try {
      const res = await fetch('/api/opencode/sessions', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({source: 'scratch'}),
        signal: AbortSignal.timeout(45000),
      });
      if (!res.ok) throw new Error((await res.text()) || res.status);
      const s = await res.json();
      const chat = await fetch('/api/opencode/projects/' + encodeURIComponent(s.slug) + '/chats', { method:'POST', headers:{'Content-Type':'application/json'}, body:'{}', signal:AbortSignal.timeout(15000) });
      if (!chat.ok) throw new Error((await chat.text()) || 'could not create a chat');
      const created = await chat.json();
      if (created.url) window.open(created.url, 'oc-scratch');
      else throw new Error('no chat URL returned');
    } catch (e) {
      toast('Quick chat could not start: ' + (e.message || e), 'err');
    } finally {
      scratchBtn.disabled = false; scratchBtn.textContent = 'QUICK CHAT';
    }
  };

  async function tick() {
    try {
      const m = (await (await fetch('/api/missions', {cache:'no-store'})).json()).missions || [];
      const run = m.filter(x => x.status === 'running').length;
      const rev = m.filter(x => x.status === 'awaiting_review').length;
      statusEl.innerHTML = `<span class="status-dot ${run?'running':''}"></span>` +
        (m.length ? `${run} running · ${rev} to review` : 'agents & missions');
      const need = m.filter(x => ['awaiting_review', 'needs_input', 'plan_ready'].includes(x.status)).length;
      const blip = document.getElementById('oc-missions-blip');
      if (blip) { blip.textContent = need; blip.hidden = !need; }
    } catch (e) {}
  }
  tick(); syncMcp(); setInterval(() => { tick(); syncMcp(); }, 5000);
})();
</script>

<script>
// ── PC power menu (center-bottom button) ─────────────────────────────────────
(function () {
  const btn      = document.getElementById('power-btn');
  const menu     = document.getElementById('power-menu');
  const overlay  = document.getElementById('power-overlay');
  const titleEl  = document.getElementById('power-title');
  const countEl  = document.getElementById('power-count');
  const abortBtn = document.getElementById('power-abort');
  let timer = null;

  // confirm text + (for destructive actions) the countdown banner verb
  const CFG = {
    lock:     {confirm: '',                        banner: ''},
    sleep:    {confirm: 'Put this PC to sleep?',   banner: ''},
    restart:  {confirm: 'Restart this PC?',        banner: 'PC RESTARTING'},
    shutdown: {confirm: 'Shut down this PC?',      banner: 'PC SHUTTING DOWN'},
  };

  // The PIN is asked every time the panel is OPENED (not per shutdown). The
  // entered pin is held only until the panel closes and sent with each action.
  const scrim = document.getElementById('power-scrim');
  let pin = '';

  function openMenu() { menu.classList.add('open'); scrim.classList.add('show'); }
  function closeMenu() { menu.classList.remove('open'); scrim.classList.remove('show'); }

  menu.addEventListener('click', (e) => e.stopPropagation());
  scrim.addEventListener('click', closeMenu);
  document.addEventListener('click', closeMenu);

  btn.onclick = async (e) => {
    e.stopPropagation();
    if (menu.classList.contains('open')) { closeMenu(); return; }
    // Authenticate on every open. Try no-PIN first; a 403 means one is set → ask.
    let res = await fetch('/api/power/unlock', {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: '{}',
    });
    if (res.status === 403) {
      const entered = prompt('Enter the power PIN:');
      if (!entered) return;
      res = await fetch('/api/power/unlock', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({pin: entered}),
      });
      if (!res.ok) { alert('Wrong PIN.'); return; }
      pin = entered;
    } else if (res.ok) {
      pin = '';   // no PIN configured
    } else {
      alert('Could not reach the hub.'); return;
    }
    openMenu();
  };

  async function runPower(action) {
    const res = await fetch('/api/power/' + action, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(pin ? {pin} : {}),
    });
    return res.ok;
  }

  function startCountdown(banner) {
    let n = 30;
    titleEl.textContent = '⚠ ' + banner;
    countEl.textContent = n;
    overlay.classList.add('show');
    timer = setInterval(() => {
      n -= 1;
      countEl.textContent = Math.max(0, n);
      if (n <= 0) { clearInterval(timer); timer = null; }
    }, 1000);
  }

  menu.querySelectorAll('.power-item').forEach((item) => {
    item.onclick = async () => {
      const action = item.dataset.action;
      const cfg = CFG[action];
      closeMenu();
      const prompt2 = cfg.banner ? (cfg.confirm + ' It powers off in 30s — you can abort.') : cfg.confirm;
      if (cfg.confirm && !confirm(prompt2)) return;
      let ok = false;
      try { ok = await runPower(action); } catch (e) {}
      if (!ok) { alert('Could not ' + action + ' the PC.'); return; }
      if (cfg.banner) startCountdown(cfg.banner);
    };
  });

  abortBtn.onclick = async () => {
    try { await fetch('/api/power/abort', {method: 'POST'}); } catch (e) {}
    if (timer) { clearInterval(timer); timer = null; }
    overlay.classList.remove('show');
  };
})();
</script>
<script>__PICKER_JS__</script>
<script>
// Cached server-side for hours, so this costs a local request, not a GitHub round trip.
fetch('/api/update', {cache:'no-store'}).then(r => r.ok ? r.json() : null).then(u => {
  if (!u || !u.newer) return;
  const pin = document.getElementById('loc-btn');
  if (!pin) return;
  pin.classList.add('update-ready');
  pin.title = 'Agent Hub ' + u.latest + ' is available — you have ' + u.current;
  pin.setAttribute('aria-label', pin.title);
}).catch(() => {});
</script>
__VOICE_WIDGET__
<script>__HOME_BOARD_JS__</script>
<script>__HOME_PANELS_JS__</script>
<script>__DEPTH_LIFT__</script>
</body>
</html>
"""


def _render_menu() -> str:
    import json
    from . import app_registry
    from .supervisor import APP_PROCS
    try:
        app_list = [{**m, "running": bool(APP_PROCS.get(m.get("id")) and APP_PROCS[m.get("id")].running)}
                    for m in app_registry.load_raw()]
    except Exception:
        app_list = []
    apps_json = json.dumps({
        aid: {"name": cfg["name"], "emoji": cfg["emoji"], "pinned": cfg.get("pinned", False)}
        for aid, cfg in APPS.items()
    })
    def _pc_control_here() -> bool:
        try:
            from . import platforms as _PF
            return _PF.supports("pc_control")
        except Exception:  # noqa: BLE001
            return True
    shortcuts = list(SHORTCUTS)
    try:                                       # the shared drive saved in Settings (Files) is the File Browser card's SMB button
        from . import locations as _LOC
        href = _LOC.share_href(_LOC.get("smb_share") or "")
        if href and not any(x.get("name") == "SMB" for x in shortcuts):
            shortcuts.append({"name": "SMB", "emoji": "\U0001F5C2\uFE0F", "href": href, "title": "Open the shared drive"})
    except Exception:  # noqa: BLE001 - a shortcut must never stop the page
        pass
    shortcuts_json = json.dumps(shortcuts)
    return (_HTML
            .replace("__PICKER_JS__", _PICKER)
            .replace("__HOME_BOARD_JS__", _HOME_BOARD_JS).replace("__HOME_PANELS_JS__", _HOME_PANELS_JS)
            .replace("__OFFLINE_CACHE__", _OFFLINE_CACHE)
            .replace("__MARK_URL__", _MARK_URL)
            .replace("__DL_ARRIVE__", _DL_ARRIVE)
            .replace("__DEPTH_LIFT__", _DEPTH_LIFT_JS)
            .replace("__VOICE_WIDGET__", _WIDGET)
            .replace("__TALK_BUTTON__", TALK_BUTTON)
            .replace("__APPS_JSON__", apps_json)
            .replace("__APP_LIST_JSON__", json.dumps(app_list).replace("</", "<\\/"))
            .replace("__SHORTCUTS_JSON__", shortcuts_json)
            .replace("__PC_CONTROL__", "true" if _pc_control_here() else "false")
            .replace("__SETUP_LINK__", _setup_link()))


_HTML = _HTML.replace('</head>', '<style>' + _PHONE_CSS + '</style></head>', 1)


@routes.get("/")
async def index(request: web.Request) -> web.Response:
    return web.Response(text=_render_menu(), content_type="text/html", charset="utf-8")


@routes.get("/favicon.png")
async def favicon_png(request: web.Request) -> web.Response:
    path = HERE / "favicon.png"
    if not path.exists():
        raise web.HTTPNotFound()
    return web.Response(body=path.read_bytes(), content_type="image/png")


@routes.get("/favicon-64.png")
async def favicon_64_png(request: web.Request) -> web.Response:
    # Small raster icon for browsers that don't render SVG favicons; falls back
    # to the full-size png if the downscaled one isn't present.
    path = HERE / "favicon-64.png"
    if not path.exists():
        path = HERE / "favicon.png"
    if not path.exists():
        raise web.HTTPNotFound()
    return web.Response(body=path.read_bytes(), content_type="image/png")


@routes.get("/favicon-256.png")
async def favicon_256_png(request: web.Request) -> web.Response:
    path = HERE / "favicon-256.png"
    if not path.exists():
        path = HERE / "favicon.png"
    if not path.exists():
        raise web.HTTPNotFound()
    return web.Response(body=path.read_bytes(), content_type="image/png")


@routes.get("/favicon.svg")
async def favicon_svg(request: web.Request) -> web.Response:
    return web.Response(text=_FAVICON_SVG, content_type="image/svg+xml", charset="utf-8")


@routes.get("/manifest.webmanifest")
async def manifest(request: web.Request) -> web.Response:
    """Web app manifest so Agent Hub can be installed as its own app (own window +
    its own taskbar icon, instead of the generic Edge icon)."""
    import json
    return web.json_response({
        "name": "Agent Hub",
        "short_name": "Agent Hub",
        "start_url": "/",
        "scope": "/",
        "display": "standalone",
        "background_color": "#080c28",
        "theme_color": "#080c28",
        "icons": [
            {"src": "/favicon-64.png", "sizes": "64x64", "type": "image/png"},
            {"src": "/favicon-256.png", "sizes": "256x256", "type": "image/png", "purpose": "any"},
            {"src": "/favicon-256.png", "sizes": "256x256", "type": "image/png", "purpose": "maskable"},
        ],
    }, content_type="application/manifest+json")


# A way back into first-run setup once it has been dismissed. Installed builds
# only: from source there is no setup wizard to return to.
_SETUP_LINK = ('<a href="/onboarding" style="position:fixed;bottom:16px;right:16px;z-index:900;'
               'background:#080c28;border:1px solid rgba(0,230,118,.5);border-radius:8px;padding:8px 12px;'
               'color:#00e676;font:600 11px Orbitron,monospace;letter-spacing:1px;text-decoration:none">SETUP</a>')


def _setup_link() -> str:
    return _SETUP_LINK if RT.PACKAGED else ""


@routes.get("/static/agent-hub-mark.js")
async def mark_script(request: web.Request):
    return web.Response(text=_MARK_JS, content_type="application/javascript", charset="utf-8")


@routes.get("/offline.html")
async def offline_page(request: web.Request) -> web.Response:
    return web.Response(text=_OFFLINE_HTML.replace("__SETUP_LINK__", _setup_link()),
                        content_type="text/html", charset="utf-8")


@routes.get("/sw.js")
async def service_worker(request: web.Request) -> web.Response:
    return web.Response(text=_SW_JS, content_type="application/javascript", charset="utf-8")





# Shared presentation resource: the board remains the source of the doctor path.
_DOCTOR_MATCH = re.search(r"extra:\s*\['support',\s*'Support',\s*'/support',\s*'([^']+)'\]", _HOME_BOARD_JS)
_DOCTOR_PATH = _DOCTOR_MATCH.group(1) if _DOCTOR_MATCH else ""
_DOCTOR_SVG = ('<svg class="hub-doctor" viewBox="0 0 24 24" width="24" height="24" fill="none" stroke="#41ebff" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="' + _DOCTOR_PATH + '"/></svg>')

@routes.get("/doctor-icon.svg")
async def doctor_icon(request: web.Request) -> web.Response:
    return web.Response(text=_DOCTOR_SVG.replace('<svg ', '<svg xmlns="http://www.w3.org/2000/svg" id="doctor" ', 1), content_type="image/svg+xml")

def setup(app: web.Application) -> None:
    @web.middleware
    async def support_presentation(request, handler):
        response = await handler(request)
        if request.path == "/support" and isinstance(response, web.Response) and response.content_type == "text/html" and response.text:
            response.text = response.text.replace('<h1>', '<h1 style="display:flex;align-items:center;gap:10px"><img src="/static/agent-icons/doctor.png" alt="The Doctor" width="36" height="36" style="object-fit:contain;filter:drop-shadow(0 0 4px #41ebff55)" onerror="this.outerHTML=window.__doctorGlyph||''">' + '<script>window.__doctorGlyph=' + json.dumps(_DOCTOR_SVG) + ';</script>', 1)
        return response
    app.middlewares.append(support_presentation)
