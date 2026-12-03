"""The R panel (EXPERIMENTAL): the yard with its flow and the settings each block owns, TEACH, the routines, and the scores. Nothing else.

YARD    start or stop a session; the architecture as small blocks that light as information travels; click a block to see what it does and change its settings.
TEACH   grade what the Hub did (requests, missions, PC tasks) in /teach.
ROUTINES  the saved routines, which are attested, what the yard found out about the candidates, and FRESH START.
SCORES  how each part is doing against what, and the methods that could replace the current ones.
"""
from __future__ import annotations

from aiohttp import web

from ..embed import embedded

routes = web.RouteTableDef()

_HTML = """<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover"><meta name="color-scheme" content="dark">
<title>AGENT HUB - Reinforcement learning</title>
<style>
*{box-sizing:border-box;margin:0;padding:0}
[hidden]{display:none!important}
:root{--accent:#00e676;--text:rgba(214,245,230,.92);--mute:rgba(214,245,230,.58);--amber:#e0a53c;--red:#ff5c5c;--blue:#3ba7ff;--border:rgba(0,230,118,.22);--panel:rgba(8,12,40,.88)}
body{background:#080c28;color:var(--text);font:12.5px/1.4 Outfit,system-ui,sans-serif;padding:10px max(12px,env(safe-area-inset-left)) 24px}
main{max-width:1100px;margin:0 auto}
h2{font:700 11px Orbitron,system-ui,sans-serif;letter-spacing:.08em;color:var(--accent);margin:12px 0 4px}
.row{display:flex;flex-wrap:wrap;gap:7px;align-items:center;margin:6px 0}
.rbar button.on{background:rgba(0,230,118,.2);border-color:#00e676;color:#00e676}.whyh{font:700 10px Orbitron,monospace;letter-spacing:1px;color:#00e676;margin:10px 0 4px}
.lb{position:fixed;inset:0;z-index:50;background:rgba(4,6,20,.94);display:flex;flex-direction:column;align-items:center;justify-content:center;gap:10px;padding:16px}.lb img{max-width:96%;max-height:84%;border-radius:8px;border:1px solid rgba(0,230,118,.4);cursor:default}.lbcap{color:#d6f5e6;font-size:12px;text-align:center}.lbx{position:absolute;top:12px;right:14px;font-size:16px;padding:6px 12px}
.rnote{display:flex;gap:8px;align-items:flex-start;margin:6px 0}.rnote textarea{flex:1;background:rgba(6,10,36,.7);border:1px solid rgba(0,230,118,.3);border-radius:8px;color:inherit;padding:7px 9px;font:12px/1.4 Outfit,system-ui,sans-serif;resize:vertical;min-height:54px}
.rbar{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:10px 18px;margin:6px 0}.rgrp{display:flex;flex-wrap:wrap;gap:7px;align-items:center}
.rgrp.right{margin-left:auto}.rgrp.right .mute{font-size:9px;letter-spacing:1px}.rgrp.right .no{margin-left:10px;padding-left:12px;border-left:1px solid rgba(0,230,118,.25)}
.seg{display:inline-flex;border:1px solid rgba(0,230,118,.4);border-radius:8px;overflow:hidden}.seg button{border:0;border-radius:0;margin:0;opacity:.65}.seg button+button{border-left:1px solid rgba(0,230,118,.25)}.seg button.on{opacity:1;background:rgba(0,230,118,.22);color:#00e676;box-shadow:inset 0 0 8px rgba(0,230,118,.3)}
button{background:var(--panel);color:var(--accent);border:1px solid var(--accent);border-radius:7px;padding:5px 10px;font:700 10px Orbitron,system-ui,sans-serif;letter-spacing:.08em;cursor:pointer}
button:disabled{opacity:.5;cursor:default}button.on{background:var(--accent);color:#04120a}button.stop{border-color:var(--red);color:var(--red)}button.part{border-color:var(--amber);color:var(--amber)}button.skip{border-color:var(--border);color:var(--mute)}button.no{border-color:var(--red);color:var(--red)}
.chip{border:1px solid var(--border);border-radius:99px;padding:1px 8px;font-size:11px;color:var(--mute);display:inline-block}.chip.ok{color:var(--accent);border-color:var(--accent)}.chip.part{color:var(--amber);border-color:var(--amber)}.chip.no{color:var(--red);border-color:var(--red)}
.mute{color:var(--mute)}.yes{color:var(--accent)}.no{color:var(--red)}
.tabs{display:flex;gap:5px;margin:8px 0 4px;flex-wrap:wrap}.tabs button{padding:5px 12px}
.card{background:var(--panel);border:1px solid var(--border);border-radius:10px;padding:8px 10px;margin:6px 0}
.wrap{overflow-x:auto}table{border-collapse:collapse;width:100%;font-size:11.5px}
th{font:700 9.5px Orbitron,system-ui,sans-serif;letter-spacing:.06em;color:var(--accent);text-align:left;padding:4px 8px;border-bottom:1px solid var(--border)}td{padding:3px 8px;border-bottom:1px solid rgba(0,230,118,.08);vertical-align:top}
section{animation:fadein .26s ease}@keyframes fadein{from{opacity:0;transform:translateY(5px)}to{opacity:1;transform:none}}#rlist .rc{animation:rise .34s ease both}@keyframes rise{from{opacity:0;transform:translateY(8px)}to{opacity:1;transform:none}}@media (prefers-reduced-motion:reduce){section,#rlist .rc{animation:none}}
iframe.teach{width:100%;height:80vh;min-height:460px;border:1px solid var(--border);border-radius:10px;background:#080c28}
#top-shadow.on{background:var(--accent);color:#04120a}
.flowwrap{overflow-x:auto;border:1px solid var(--border);border-radius:10px;background:rgba(8,12,40,.6);margin:6px 0}#flowsvg{width:100%;min-width:720px;height:auto;display:block}
.fnode{cursor:pointer}.fnode rect{fill:rgba(8,12,40,.92);stroke-width:1.8}.fnode.g-data rect{stroke:#3ba7ff}.fnode.g-agent rect{stroke:#00e676}.fnode.g-environment rect{stroke:#e0a53c}.fnode.g-release rect{stroke:#b784ff}.fnode.g-others rect{stroke:#7fa8a0}.fnode.todo rect{stroke:#ff5c5c;stroke-dasharray:6 4}.fnode.now rect{stroke:#41ebff;stroke-dasharray:3 4}
.fnode text{pointer-events:none}.fnode text.ft{fill:#d6f5e6;font:700 14px Orbitron,system-ui,sans-serif}.fnode text.fl{fill:#9fe7c0;font:12px Outfit,system-ui,sans-serif}
.fnode.sel rect{stroke-width:3.4}.fnode.pulse rect{fill:rgba(20,40,70,.95);stroke-width:3.2}.fnode.improved rect{stroke:#00e676;stroke-width:4;filter:drop-shadow(0 0 7px #00e676)}
.fedge path{stroke:#6c8f7d;stroke-width:1.6;fill:none}.fedge.lit path{stroke:#41ebff;stroke-width:3.4;stroke-dasharray:10 6;animation:fdash .5s linear infinite}
@keyframes fdash{to{stroke-dashoffset:-16}}@media (prefers-reduced-motion:reduce){.fedge.lit path{animation:none}}
.krow{display:grid;grid-template-columns:minmax(140px,1.3fr) minmax(110px,2fr) 44px 30px;gap:2px 10px;align-items:center;padding:3px 0;border-bottom:1px solid rgba(0,230,118,.08)}.krow:last-child{border:0}
.krow label{font-size:12px}.krow input[type=range]{width:100%;accent-color:var(--accent)}.krow select{font:11.5px Outfit,sans-serif;background:var(--panel);color:var(--text);border:1px solid var(--border);border-radius:6px;padding:3px}
.krow .kv{font-size:11px;color:var(--amber)}.krow button.i{width:24px;height:24px;padding:0;border-radius:50%;font:700 12px Outfit,sans-serif;margin:0}
details>summary{cursor:pointer;color:var(--accent);font:700 11px Orbitron,system-ui,sans-serif;letter-spacing:.08em;padding:6px 0}details h2{margin-top:8px}
.rc .said{font-size:13.5px;margin-bottom:4px}.rc .why{font-size:11.5px;color:var(--mute);margin-top:3px}
.wy{border:1px solid var(--border);border-radius:8px;padding:8px;margin:6px 0;background:rgba(0,0,0,.2)}.wy h4{margin:0 0 4px;font:600 12px Outfit,system-ui,sans-serif}.wy .cand{display:grid;grid-template-columns:minmax(250px,1.6fr) 150px 2fr;gap:8px;align-items:center;font-size:11.5px;margin:2px 0}.wy .bar{height:7px;border-radius:4px;background:rgba(255,255,255,.08)}.wy .bar i{display:block;height:100%;border-radius:4px;background:var(--accent)}.wy .cand.top .nm{color:var(--accent)}.wy .cand.pr .nm:after{content:"  ◀ pressed";color:#e0a53c}.wy .bc{color:var(--mute);font-size:10.5px}.wy .mv{font-size:11px;color:#9fe7c0;margin-top:3px}
.rhead{display:flex;flex-wrap:wrap;gap:8px;align-items:center;cursor:pointer}.rhead .tw{color:var(--accent);width:12px}.rhead .said{margin:0;flex:1;min-width:180px}.rchips{display:flex;gap:4px;flex-wrap:wrap}.rbody{margin-top:8px;border-top:1px solid var(--border);padding-top:8px}
.steps{margin:4px 0}.step{display:flex;gap:4px;align-items:center;padding:3px 0;border-bottom:1px solid rgba(255,255,255,.05);font-size:12px}.step .sl{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.step .sn{color:var(--accent)}.step button.i:disabled{opacity:.25}
.band{background:rgba(0,230,118,.05);border:1px solid var(--border);border-radius:10px;padding:7px 10px;margin:0 0 8px}
.sess{border:1px solid rgba(0,230,118,.45);border-radius:12px;padding:0;margin:14px 0 8px;background:rgba(8,12,40,.55);overflow:hidden}
.sess-head{display:flex;flex-wrap:wrap;gap:8px;align-items:center;padding:9px 12px;border-bottom:1px solid var(--border);background:rgba(0,230,118,.06)}
.sess-head .ttl{font:700 11px Orbitron,system-ui,sans-serif;letter-spacing:.1em;color:var(--mute)}.sess-head .sp{flex:1}
button.big{background:var(--accent);color:#04120a;padding:8px 16px;font-size:11px}button.big:disabled{opacity:.5}
#result{padding:6px 12px 0}.sess .flowwrap{border:0;border-radius:0;background:transparent;margin:0}.sess #flog{padding:0 12px 8px}
.fnode.outside rect{stroke-dasharray:4 3;fill-opacity:.7}.fnode text.fl{fill:#9fe7c0}.fnode.outside text.fl{fill:#6c8f7d}
.fnode .fi circle{fill:rgba(8,12,40,.9);stroke:var(--accent);stroke-width:1.3}.fnode .fi text{fill:var(--accent);font:700 12px Outfit,sans-serif;pointer-events:none}.fnode .fi{cursor:pointer}
.fnode .fx{opacity:0;cursor:pointer;transition:opacity .15s}.fnode:hover .fx{opacity:.9}.fnode .fx circle{fill:rgba(8,12,40,.9);stroke:var(--mute);stroke-width:1.2}.fnode .fx text{fill:var(--mute);font:700 12px Outfit,sans-serif;pointer-events:none}
.fgroup{fill:rgba(143,179,160,.035);stroke:rgba(143,179,160,.38);stroke-width:1;stroke-dasharray:3 4}.fgl{fill:#7fa896;font:700 9.5px Orbitron,system-ui,sans-serif;letter-spacing:.14em;pointer-events:none}.fnode text.fk{fill:#8fcfb2;font:600 10.5px Outfit,system-ui,sans-serif;letter-spacing:.02em}.fnode.todo text.fk{fill:#ff9c9c}.fgd{fill:#8fcfb2}.fgl2{stroke:#3d6b57;stroke-width:.8}.fnode.todo .fgd{fill:#ff7a7a}.fedge.todo path:not(.hit){stroke:#c86a6a;stroke-dasharray:4 3}#legend{padding:2px 12px 10px;font-size:11px;line-height:1.5}
.fedge .hit{stroke:transparent;stroke-width:12;fill:none;cursor:pointer}.fedge.sel path:not(.hit){stroke:var(--accent);stroke-width:2.2}.fnode{touch-action:none}.fnode.pulse{filter:none}
.nh{display:flex;gap:6px;align-items:baseline;flex-wrap:wrap;margin-bottom:4px}.nh .sp{flex:1}.sub{font:700 10px Orbitron,system-ui,sans-serif;letter-spacing:.08em;color:var(--accent);margin:8px 0 2px}
.inside{border:1px solid var(--border);border-radius:8px;padding:8px;margin:6px 0;background:rgba(0,0,0,.2)}.irow{font-size:11.5px;margin:2px 0}.irow b{color:var(--accent);font-weight:600}
.chain{display:flex;flex-wrap:wrap;align-items:center;gap:6px;margin-bottom:6px}.chain .arrow{color:var(--mute)}.chain .lay{border:1px solid var(--accent);border-radius:7px;padding:3px 8px;text-align:center;min-width:70px}.chain .ls{font:700 14px Orbitron,system-ui,sans-serif;color:var(--accent)}.chain .ln{font-size:10px;color:var(--mute)}
details.fold>summary{cursor:pointer;font:700 11px Orbitron,monospace;letter-spacing:1px;color:#00e676;margin:10px 0 4px}
pre.formula{font:11.5px/1.5 Consolas,monospace;color:#9fe7c0;margin-top:6px;white-space:pre-wrap}

/* ---- one screen, no page scroll: the panel is big and read at a glance, so every tab fills it and only a list inside a tab may scroll */
.hdr{display:flex;align-items:center;gap:10px;flex-wrap:wrap}.hdr .band{flex:1 1 360px;margin:0;min-width:0}.hdr .tabs{margin:0}
#ovlist{display:flex;flex-direction:column;flex:1;min-height:0}





.yrow{display:flex;gap:10px;flex:1;min-height:0}.yrow .sess{flex:1;min-width:0;display:flex;flex-direction:column;margin:6px 0 0}.yrow .flowwrap{flex:1;min-height:0;overflow:hidden;display:flex}.yrow #flowsvg{width:100%;height:100%;min-width:0}
.yrow #nodebox{width:400px;flex:none;overflow:auto;margin:6px 0 0}.yrow #legend{font-size:11px;line-height:1.4;padding:2px 12px 8px}
.rtop{margin:8px 0 6px}.rtop #rdata{display:contents}.rtop #rdata>.card{flex:1 1 100%}
.rgrid{display:grid;grid-template-columns:minmax(340px,.8fr) minmax(0,1.6fr);gap:10px;flex:1;min-height:0}.rcol{min-height:0;overflow:auto;padding-right:4px}
#rdetail{border:1px solid var(--border);border-radius:12px;background:rgba(8,12,40,.45);padding:12px 14px}#rdetail>.said{font-size:15px;margin-bottom:8px}.pad{padding:10px}
.rc.open{border-color:var(--accent);box-shadow:0 0 10px rgba(0,230,118,.18)}




@media (min-width:900px){
 html,body{height:100%}
 body{display:flex;flex-direction:column;overflow:hidden;padding:8px 12px 10px}
 main{max-width:none;width:100%;flex:1;min-height:0;display:flex;flex-direction:column}
 section{flex:1;min-height:0;display:flex;flex-direction:column}
 iframe.teach{flex:1;height:auto;min-height:0;margin-top:6px}
}
@media (min-width:1200px){body{font-size:13.5px}}
@media (max-width:899px){.rgrid{grid-template-columns:1fr}.term .tr,.term .mr,.term .dr,.term .sr,.term .mh{grid-template-columns:minmax(0,1fr)!important}.term .th,.term .dh,.term .sh,.term .mh{display:none!important}.term .sr,.term .mr,.term .dr,.term .tr{padding:6px 0}.yrow{flex-direction:column}.yrow #nodebox{width:auto}}

/* ---- terminal panels (OVERVIEW, SCORES): monospace, one screen, the font size is picked so the whole table fits */
.term{--tf:13px;font:var(--tf)/1.36 "Cascadia Mono","Cascadia Code",Consolas,"Courier New",monospace;color:#c6f1da;background:rgba(2,6,20,.6);border:1px solid var(--border);border-radius:8px;padding:10px 14px;flex:1;min-height:0;overflow:hidden;margin-top:8px}
.term .tnext{color:var(--amber);margin-bottom:6px}.term .tnext::before{content:"> "}
.term .th,.term .tr,.term .mr,.term .sr{display:grid;gap:0 18px;padding:4px 0;border-top:1px solid rgba(0,230,118,.12)}
.term .th{border:0;color:var(--mute);letter-spacing:.06em;text-transform:uppercase;padding-bottom:2px}
.term .tr{grid-template-columns:minmax(15ch,1.05fr) minmax(12ch,.7fr) minmax(0,1.35fr) minmax(0,1.05fr) minmax(0,1.9fr) minmax(0,1.5fr)}
.term .tr.th{grid-template-columns:minmax(15ch,1.05fr) minmax(12ch,.7fr) minmax(0,1.35fr) minmax(0,1.05fr) minmax(0,1.9fr) minmax(0,1.5fr)}
.term .tn{color:var(--accent);font-weight:700}.term .ts{font-weight:700}.term .ts.off{color:var(--red)}.term .ts.part{color:var(--amber)}.term .ts.ok{color:var(--accent)}
.term .td{grid-column:1/-1;color:var(--mute);padding-left:2ch}.term .td::before{content:"- "}.term .td b{color:#9fe7c0;font-weight:400}
.term .sr,.term .sh{grid-template-columns:minmax(20ch,1.5fr) minmax(16ch,1.4fr) minmax(0,1.5fr) minmax(0,1.5fr) minmax(0,1.6fr)}
.term .mr,.term .mh{grid-template-columns:7ch 11ch 18ch 8ch 9ch 8ch 11ch;align-items:center}.term .sec{margin:12px 0 2px;color:var(--accent);letter-spacing:.1em}
.term .sh,.term .mh{display:grid;gap:0 18px;color:var(--mute);letter-spacing:.06em;text-transform:uppercase;padding-bottom:2px}
.term .none{color:var(--mute)}.term .num{color:var(--accent);font-weight:700}.term .dim{color:var(--mute)}
.term button.mini{justify-self:start;font:inherit;font-size:.8em;padding:1px 8px;border-radius:4px;letter-spacing:.06em;line-height:1.3}
.term .dr,.term .dh{display:grid;gap:0 14px;grid-template-columns:minmax(20ch,2fr) 6ch 11ch 7ch 6ch 8ch 9ch 5ch 9ch minmax(0,2.4fr);padding:4px 0;border-top:1px solid rgba(0,230,118,.12)}.term .dh{border:0;color:var(--mute);letter-spacing:.06em;text-transform:uppercase;padding-bottom:2px}
.term .pm{display:flex;gap:8px;align-items:center;margin:0 0 6px;color:var(--mute)}.term .pm button.mini{justify-self:auto}.term .pm button.on{color:#eafff3;border-color:var(--accent);background:rgba(0,230,118,.22);opacity:1}
.term{overflow-wrap:anywhere}.term.tight .td{display:none}.term .lv{grid-column:1/-1;display:flex;gap:8px;align-items:center;flex-wrap:wrap;padding-left:2ch;color:var(--mute)}.term .lv button.on{color:#eafff3;border-color:var(--accent);background:rgba(0,230,118,.22);opacity:1}
.term .tl{color:var(--mute);margin-top:3px}
.fold{margin-top:10px;border:1px dashed rgba(0,230,118,.3);border-radius:8px}.fold.over{background:rgba(0,230,118,.1);border-color:var(--accent)}.fhead{cursor:pointer;padding:7px 10px;color:var(--accent);font:700 10px Orbitron,monospace;letter-spacing:.08em}.finner{padding:0 6px 6px}.rc[draggable=true]{cursor:grab}.term .tl::before{content:"> ";color:var(--amber)}
</style><link rel="stylesheet" href="/theme.css"></head><body><main>
<div class="hdr"><div class="band"><div class="row" id="topbar" style="margin:0"><span class="chip part">EXPERIMENTAL</span><button id="top-shadow" type="button" aria-pressed="false"></button><span class="mute" id="top-note"></span></div></div>
<div class="tabs" role="tablist"><button type="button" data-tab="overview" class="on">OVERVIEW</button><button type="button" data-tab="yard">YARD</button><button type="button" data-tab="teach">TEACH</button><button type="button" data-tab="routines">ROUTINES</button><button type="button" data-tab="scores">SCORES</button><button type="button" data-tab="models">MODELS</button><button type="button" data-tab="learner">LEARNER</button></div></div>
<section id="tab-learner" hidden><iframe id="learnerframe" data-src="/yard/learner" title="The Hub learner" style="width:100%;height:calc(100vh - 90px);border:0;background:transparent"></iframe></section>

<section id="tab-overview"><div id="ovlist" class="term"></div></section>

<section id="tab-yard" hidden>
<div class="yrow"><div class="sess">
<div class="sess-head"><span class="ttl">SESSION</span><button id="go" type="button" class="big">START A SESSION</button><button id="stop" type="button" class="stop" hidden>STOP</button><span class="mute" id="phase"></span><span class="chip part" id="msg" hidden></span><span class="sp"></span><button id="showall" type="button" class="skip" hidden>RESET LAYOUT</button><button id="kreset" type="button" class="stop" hidden>RESET SETTINGS</button></div>
<div class="mute" id="result"></div>
<div class="flowwrap"><svg id="flowsvg" role="img" aria-label="The learning layer"></svg></div>
<div class="mute" id="flog"></div>
<div class="mute" id="legend"><b>How to read it.</b> <span style="color:#3ba7ff">Blue: your data and settings</span> feed <span style="color:#00e676">green: the agent that learns</span>, which practises on <span style="color:#e0a53c">amber: a pretend app</span>. <span style="color:#b784ff">Violet: the checks</span> that decide which saved version is used. <span style="color:#7fa8a0">Grey: other learners</span> scored beside it. Dashed: not part of a practice session; red dashed: not built yet. Click a block to select it, click it again to let go. The i shows what is inside; an arrow shows what travels along it.</div>
</div>
<div class="card" id="nodebox" hidden></div></div>
</section>

<section id="tab-teach" hidden><iframe class="teach" id="teachframe" title="Teach" data-src="/teach?embed=1"></iframe></section>

<section id="tab-routines" hidden>
<div class="row rtop"><span class="mute" id="freshnote"></span><button id="fresh" type="button" class="part">FRESH START</button><span id="rdata"></span></div>
<div class="rgrid"><div class="rcol" id="rleft"><div id="rlist"></div><h2>RECENT LIVE TASKS</h2><div class="mute" id="livenote"></div><div id="livelist"></div></div><div class="rcol" id="rdetail"><div class="mute pad">Pick a routine on the left.</div></div></div>
</section>

<section id="tab-scores" hidden><div id="scterm" class="term"></div></section>
<section id="tab-models" hidden><div id="mdterm" class="term"></div></section>
</main>
<script>
(function(){
  const $=id=>document.getElementById(id),pct=v=>Math.round(v*100)+' %';
  const el=(t,c,x)=>{const e=document.createElement(t);if(c)e.className=c;if(x!=null)e.textContent=x;return e;};
  // A picture of a step opens over this panel (never in a new page): click it, press Esc or the cross to put it away.
  const lightbox=(src,caption)=>{const old=document.getElementById('lb');if(old)old.remove();const ov=el('div','lb'),im=el('img'),cap=el('div','lbcap',caption||''),x=el('button','lbx','✕');ov.id='lb';im.src=src;x.title='Close';
    const close=()=>{ov.remove();document.removeEventListener('keydown',key);};const key=e=>{if(e.key==='Escape')close();};x.onclick=close;ov.onclick=e=>{if(e.target!==im)close();};document.addEventListener('keydown',key);ov.append(x,im,cap);document.body.append(ov);};
  const J=(u,o)=>fetch(u,Object.assign({cache:'no-store'},o||{})).then(r=>r.json());
  const POST=(u,b)=>fetch(u,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(b||{})});
  function head(t,cols){t.replaceChildren();const r=el('tr');cols.forEach(c=>r.appendChild(el('th',null,c)));t.appendChild(r);}

  // ---- the switch at the top
  function lamp(on){try{parent.postMessage({hubShadow:!!on},location.origin);}catch(e){}}
  async function switches(){try{const j=await J('/api/yard/settings'),sh=j.shadow||{},t=$('top-shadow');
    t.textContent='SHADOW MODE: '+(sh.on?'ON':'OFF');t.setAttribute('aria-pressed',String(!!sh.on));t.classList.toggle('on',!!sh.on);t.disabled=!!sh.forced_off_by_environment;
    t.onclick=async()=>{t.disabled=true;try{await POST('/api/yard/settings',{shadow:!sh.on,learning:!sh.on});}finally{await switches();refreshTab();}};lamp(sh.on);
    $('top-note').textContent=sh.forced_off_by_environment?'Held off by an environment variable.':sh.on?'ON: every routing, model and PC-task choice is logged with its result, and the PC learner writes what it would press beside the live agent. Nothing is pressed.':'OFF: nothing is logged or watched.';}catch(e){}}
  function refreshTab(){const n=(document.querySelector('.tabs .on')||{}).dataset;const f={overview:overview,scores:scores,models:models,routines:routines}[n&&n.tab];if(f)f();}

  // ---- YARD: the architecture as small blocks you can move, with the inside of each block one click away
  let selEdge=null,CV=null,KN=null,gById={},eEls=[],GR=[],lastN=0,timer=0,wasRunning=false,flog=[],sel=null,showInside=false,saveT={},POS={},HID=new Set(),NODE={};
  const NS='http://www.w3.org/2000/svg',sv=(t,a,x)=>{const e=document.createElementNS(NS,t);for(const k in a)e.setAttribute(k,a[k]);if(x!=null)e.textContent=x;return e;};
  const LS='hub-rl-flow',GCOL={data:'#3ba7ff',agent:'#00e676',environment:'#e0a53c',release:'#b784ff',others:'#7fa8a0'};
  function loadLayout(){try{const j=JSON.parse(localStorage.getItem(LS)||'{}');POS=j.pos||{};HID=new Set(j.hid||[]);}catch(e){POS={};HID=new Set();}}
  function saveLayout(){try{localStorage.setItem(LS,JSON.stringify({pos:POS,hid:[...HID]}));}catch(e){}}
  const at=n=>POS[n.id]||[n.x,n.y];
  function anchor(n,s){const [x,y]=at(n);return s==='left'?[x,y+n.height/2]:s==='right'?[x+n.width,y+n.height/2]:s==='top'?[x+n.width/2,y]:[x+n.width/2,y+n.height];}
  const dir=s=>s==='left'?[-1,0]:s==='right'?[1,0]:s==='top'?[0,-1]:[0,1];
  // Arrows run in straight lines with square corners through the gaps between blocks, never across one: a small grid search per arrow, blocks as walls, a cost for each turn and for
  // running along another arrow. It is redone whenever a block moves or is hidden, so the picture stays readable wherever you put things.
  const GRID=10,PAD=7,SIDE={right:0,bottom:1,left:2,top:3};
  function heapPush(h,x){h.push(x);let i=h.length-1;while(i>0){const q=(i-1)>>1;if(h[q][0]<=h[i][0])break;[h[q],h[i]]=[h[i],h[q]];i=q;}}
  function heapPop(h){const top=h[0],last=h.pop();if(h.length){h[0]=last;let i=0;for(;;){const l=2*i+1,r=l+1;let m=i;if(l<h.length&&h[l][0]<h[m][0])m=l;if(r<h.length&&h[r][0]<h[m][0])m=r;if(m===i)break;[h[m],h[i]]=[h[i],h[m]];i=m;}}return top;}
  function rounded(p,r){let d='M'+p[0][0]+' '+p[0][1];for(let i=1;i<p.length-1;i++){const a=p[i-1],b=p[i],c=p[i+1],l1=Math.hypot(b[0]-a[0],b[1]-a[1]),l2=Math.hypot(c[0]-b[0],c[1]-b[1]),k=Math.min(r,l1/2,l2/2);
      d+=' L'+(b[0]+(a[0]-b[0])/l1*k)+' '+(b[1]+(a[1]-b[1])/l1*k)+' Q'+b[0]+' '+b[1]+' '+(b[0]+(c[0]-b[0])/l2*k)+' '+(b[1]+(c[1]-b[1])/l2*k);}
    const z=p[p.length-1];return d+' L'+z[0]+' '+z[1];}
  function routeAll(){
    const vis=CV.nodes.filter(n=>!HID.has(n.id));if(!vis.length)return {};
    let x0=1e9,y0=1e9,x1=-1e9,y1=-1e9;vis.forEach(n=>{const [x,y]=at(n);x0=Math.min(x0,x);y0=Math.min(y0,y);x1=Math.max(x1,x+n.width);y1=Math.max(y1,y+n.height);});
    const ox=Math.floor((x0-55)/GRID)*GRID+5,oy=Math.floor((y0-55)/GRID)*GRID+5,W=Math.ceil((x1-ox+60)/GRID),H=Math.ceil((y1-oy+60)/GRID),wall=new Uint8Array(W*H),used=new Uint8Array(W*H);
    const cx=x=>Math.floor((x-ox)/GRID),cy=y=>Math.floor((y-oy)/GRID),inb=(i,j)=>i>=0&&j>=0&&i<W&&j<H;
    vis.forEach(n=>{const [x,y]=at(n);for(let i=cx(x-PAD);i<=cx(x+n.width+PAD);i++)for(let j=cy(y-PAD);j<=cy(y+n.height+PAD);j++)if(inb(i,j))wall[j*W+i]=1;});
    const D=[[1,0],[0,1],[-1,0],[0,-1]],out={};
    // several arrows meeting one side of a block are spread along it (in the order of where they come from) instead of piling onto one point
    const slot={};CV.edges.forEach(e=>{if(HID.has(e.fromNode)||HID.has(e.toNode))return;[[e.fromNode,e.fromSide,e.toNode,'f'],[e.toNode,e.toSide,e.fromNode,'t']].forEach(([n,s,o,w])=>{(slot[n+'|'+s]=slot[n+'|'+s]||[]).push([e.id+'#'+w,o]);});});
    Object.keys(slot).forEach(k=>{const hz=k.endsWith('top')||k.endsWith('bottom');slot[k].sort((a,b)=>{const pa=at(NODE[a[1]]),pb=at(NODE[b[1]]);return (hz?pa[0]-pb[0]:pa[1]-pb[1])||(a[0]<b[0]?-1:1);});});
    const anchorE=(e,w)=>{const n=w==='f'?e.fromNode:e.toNode,s=w==='f'?e.fromSide:e.toSide,L=slot[n+'|'+s],i=L.findIndex(q=>q[0]===e.id+'#'+w),hz=s==='top'||s==='bottom',o=(i-(L.length-1)/2)*(hz?40:20),p=anchor(NODE[n],s);return hz?[p[0]+o,p[1]]:[p[0],p[1]+o];};
    const list=CV.edges.filter(e=>!HID.has(e.fromNode)&&!HID.has(e.toNode)).map(e=>{const pa=anchorE(e,'f'),pb=anchorE(e,'t');return {e,pa,pb,len:Math.abs(pa[0]-pb[0])+Math.abs(pa[1]-pb[1])};}).sort((p,q)=>p.len-q.len);
    list.forEach(({e,pa,pb})=>{
      const da=dir(e.fromSide),db=dir(e.toSide),gap=GRID*1.2,d0=SIDE[e.fromSide];
      const sa=[pa[0]+da[0]*gap,pa[1]+da[1]*gap],sb=[pb[0]+db[0]*gap,pb[1]+db[1]*gap];
      const s=[cx(sa[0]),cy(sa[1])],g=[cx(sb[0]),cy(sb[1])];
      const key=(i,j,d)=>(j*W+i)*4+d,best=new Map(),from=new Map(),open=[],hh=(i,j)=>Math.abs(i-g[0])+Math.abs(j-g[1]);
      best.set(key(s[0],s[1],d0),0);heapPush(open,[hh(s[0],s[1]),0,s[0],s[1],d0]);
      let found=null,guard=0;
      while(open.length&&guard++<80000){const [,c,i,j,d]=heapPop(open);if(c>(best.has(key(i,j,d))?best.get(key(i,j,d)):1e9))continue;if(i===g[0]&&j===g[1]){found=[i,j,d];break;}
        for(let nd=0;nd<4;nd++){if((nd+2)%4===d)continue;const ni=i+D[nd][0],nj=j+D[nd][1];if(!inb(ni,nj))continue;
          if(wall[nj*W+ni]&&!(ni===g[0]&&nj===g[1])&&!(ni===s[0]&&nj===s[1]))continue;
          const nc=c+1+(nd!==d?5:0)+(used[nj*W+ni]?4:0),k=key(ni,nj,nd);
          if(nc<(best.has(k)?best.get(k):1e9)){best.set(k,nc);from.set(k,[i,j,d]);heapPush(open,[nc+hh(ni,nj),nc,ni,nj,nd]);}}}
      const cell=(i,j)=>[ox+i*GRID+GRID/2,oy+j*GRID+GRID/2];
      let pts;
      if(found){let cur=found;const rev=[];while(cur){rev.push([cur[0],cur[1]]);cur=from.get(key(cur[0],cur[1],cur[2]));}rev.reverse();pts=rev.map(c=>cell(c[0],c[1]));rev.forEach(c=>{used[c[1]*W+c[0]]=1;});}
      else pts=[sa,sb];
      const first=da[0]!==0?[pts[0][0],pa[1]]:[pa[0],pts[0][1]],last=db[0]!==0?[pts[pts.length-1][0],pb[1]]:[pb[0],pts[pts.length-1][1]];
      const clean=[];[pa,first,...pts,last,pb].forEach(q=>{const n=clean.length;if(n&&Math.abs(clean[n-1][0]-q[0])<.5&&Math.abs(clean[n-1][1]-q[1])<.5)return;clean.push(q);});
      let k=1;while(k<clean.length-1){const a=clean[k-1],b=clean[k],c=clean[k+1];if((Math.abs(a[0]-b[0])<.5&&Math.abs(b[0]-c[0])<.5)||(Math.abs(a[1]-b[1])<.5&&Math.abs(b[1]-c[1])<.5))clean.splice(k,1);else k++;}
      out[e.id]=rounded(clean,8);});
    return out;}
  let rafE=0;
  function redrawEdges(){if(rafE)return;rafE=requestAnimationFrame(()=>{rafE=0;placeGroups();const R=routeAll();eEls.forEach(x=>{const d=R[x.e.id];x.g.style.display=d?'':'none';if(d){x.p.setAttribute('d',d);x.h.setAttribute('d',d);}});});}
  function placeGroups(){GR.forEach(({g,r,t:tx})=>{const m=g.members.map(id=>NODE[id]).filter(n=>n&&!HID.has(n.id));r.style.display=tx.style.display=m.length?'':'none';if(!m.length)return;
      let x0=1e9,y0=1e9,x1=-1e9,y1=-1e9;m.forEach(n=>{const [x,y]=at(n);x0=Math.min(x0,x);y0=Math.min(y0,y);x1=Math.max(x1,x+n.width);y1=Math.max(y1,y+n.height);});
      r.setAttribute('x',x0-14);r.setAttribute('y',y0-30);r.setAttribute('width',x1-x0+28);r.setAttribute('height',y1-y0+44);tx.setAttribute('x',x0-4);tx.setAttribute('y',y0-14);});}
  function fitView(){const vis=CV.nodes.filter(n=>!HID.has(n.id));if(!vis.length)return;let x0=1e9,y0=1e9,x1=-1e9,y1=-1e9;vis.forEach(n=>{const [x,y]=at(n);x0=Math.min(x0,x);y0=Math.min(y0,y);x1=Math.max(x1,x+n.width);y1=Math.max(y1,y+n.height);});
    $('flowsvg').setAttribute('viewBox',(x0-26)+' '+(y0-40)+' '+(x1-x0+52)+' '+(y1-y0+68));}
  // a small drawing of the layers, only on the blocks that are networks (the real sizes are in the block's inside)
  const GLY={actor:[5,4,1],crit:[4,1],router:[5,3],td3:[3,3,1]};
  function glyph(g,n){const L=GLY[n.id];if(!L)return;const x0=n.width-64,w=40,y0=34,h=28,pts=L.map((k,i)=>Array.from({length:k},(_,j)=>[x0+i*(w/(L.length-1)),y0+(k===1?h/2:j*(h/(k-1)))]));
    const gg=sv('g',{class:'fgly'});for(let i=0;i<pts.length-1;i++)pts[i].forEach(a=>pts[i+1].forEach(b=>gg.appendChild(sv('line',{class:'fgl2',x1:a[0],y1:a[1],x2:b[0],y2:b[1]}))));
    pts.forEach(col=>col.forEach(a=>gg.appendChild(sv('circle',{class:'fgd',cx:a[0],cy:a[1],r:2.1}))));g.appendChild(gg);}
  async function loadFlow(){
    try{CV=await J('/api/yard/canvas?compact=1');KN=await J('/api/yard/knobs');}catch(e){$('result').textContent='Could not read the yard: '+e.message;return;}
    loadLayout();const svg=$('flowsvg');svg.replaceChildren();const defs=sv('defs',{}),mk=sv('marker',{id:'farrow',viewBox:'0 0 10 10',refX:9,refY:5,markerWidth:6,markerHeight:6,orient:'auto'});mk.appendChild(sv('path',{d:'M0 0L10 5L0 10z',fill:'#8fb3a0'}));defs.appendChild(mk);svg.appendChild(defs);
    NODE={};CV.nodes.forEach(n=>NODE[n.id]=n);gById={};eEls=[];GR=[];(CV.groups||[]).forEach(g=>{const r=sv('rect',{class:'fgroup',rx:14}),tx=sv('text',{class:'fgl'},g.label);r.style.stroke=(GCOL[g.id]||'#8fb3a0')+'99';tx.style.fill=GCOL[g.id]||'#8fb3a0';svg.appendChild(r);svg.appendChild(tx);GR.push({g,r,t:tx});});
    CV.edges.forEach(e=>{const g=sv('g',{class:'fedge'+((NODE[e.fromNode].state==='todo'||NODE[e.toNode].state==='todo')?' todo':''),'data-id':e.id}),p=sv('path',{'marker-end':'url(#farrow)'}),h=sv('path',{class:'hit'});g.appendChild(p);g.appendChild(h);g.appendChild(sv('title',{},NODE[e.fromNode].title+' → '+NODE[e.toNode].title+': '+e.label));h.onclick=()=>openEdge(e.id);svg.appendChild(g);eEls.push({e,g,p,h});});
    CV.nodes.forEach(n=>{const g=sv('g',{class:'fnode '+n.state+' g-'+n.group+(n.outside?' outside':''),'data-id':n.id}),r=sv('rect',{width:n.width,height:n.height,rx:8});g.appendChild(r);
      g.appendChild(sv('text',{x:10,y:24,class:'ft'},n.title));g.appendChild(sv('text',{x:10,y:41,class:'fk'},(n.plain||n.kind||'')+(n.state==='todo'?' - NOT BUILT':n.state==='built'?' - NOT TRIED':'')));const live=sv('text',{x:10,y:60,class:'fl'},'');g.appendChild(live);g._live=live;glyph(g,n);
      const ib=sv('g',{class:'fi'});ib.appendChild(sv('circle',{cx:n.width-14,cy:14,r:9}));ib.appendChild(sv('text',{x:n.width-14,y:19,'text-anchor':'middle'},'i'));g.appendChild(ib);
      const xb=sv('g',{class:'fx'});xb.appendChild(sv('circle',{cx:n.width-14,cy:n.height-12,r:8}));xb.appendChild(sv('text',{x:n.width-14,y:n.height-8,'text-anchor':'middle'},'×'));g.appendChild(xb);
      ib.onpointerdown=ev=>ev.stopPropagation();ib.onclick=ev=>{ev.stopPropagation();openNode(n.id,true);};
      xb.onpointerdown=ev=>ev.stopPropagation();xb.onclick=ev=>{ev.stopPropagation();HID.add(n.id);saveLayout();place();};
      let drag=null;g.onpointerdown=ev=>{if(ev.button)return;const m=svg.getScreenCTM(),[x,y]=at(n);drag={px:ev.clientX,py:ev.clientY,x,y,s:1/m.a,moved:false};g.setPointerCapture(ev.pointerId);};
      g.onpointermove=ev=>{if(!drag)return;const dx=(ev.clientX-drag.px)*drag.s,dy=(ev.clientY-drag.py)*drag.s;if(!drag.moved&&Math.hypot(dx,dy)<4/ (1/drag.s))return;drag.moved=true;POS[n.id]=[Math.round((drag.x+dx)/10)*10,Math.round((drag.y+dy)/10)*10];g.setAttribute('transform','translate('+POS[n.id][0]+' '+POS[n.id][1]+')');redrawEdges();};
      g.onpointerup=ev=>{if(!drag)return;const moved=drag.moved;drag=null;if(moved){saveLayout();fitView();}else if(sel===n.id)closeNode();else openNode(n.id,false);};
      svg.appendChild(g);gById[n.id]=g;});
    svg.onclick=ev=>{if(ev.target===svg||(ev.target.classList&&ev.target.classList.contains('fgroup')))closeNode();};
    place();
  }
  function closeNode(){sel=null;selEdge=null;showInside=false;eEls.forEach(q=>q.g.classList.remove('sel'));Object.values(gById).forEach(g=>g.classList.remove('sel'));$('nodebox').hidden=true;}
  function place(){CV.nodes.forEach(n=>{const g=gById[n.id],[x,y]=at(n);g.setAttribute('transform','translate('+x+' '+y+')');g.style.display=HID.has(n.id)?'none':'';});redrawEdges();fitView();
    $('showall').hidden=!(HID.size||Object.keys(POS).length);$('showall').textContent=HID.size?'SHOW ALL ('+HID.size+' HIDDEN) · RESET LAYOUT':'RESET LAYOUT';}
  $('showall').onclick=()=>{POS={};HID=new Set();saveLayout();place();};
  function knobRow(k){const row=el('div','krow'),lab=el('label',null,k.label);lab.title=k.info;row.append(lab);let inp;
    if(k.kind==='bool'){inp=el('input');inp.type='checkbox';inp.checked=!!k.value;inp.onchange=()=>put(k.name,inp.checked);row.append(inp,el('span'));}
    else if(k.kind==='choice'){inp=el('select');k.choices.forEach(c=>{const o=el('option',null,c);o.value=c;if(c===k.value)o.selected=true;inp.append(o);});inp.onchange=()=>put(k.name,inp.value);row.append(inp,el('span'));}
    else{inp=el('input');inp.type='range';inp.min=k.low;inp.max=k.high;inp.step=k.step;inp.value=k.value;const v=el('span','kv',String(k.value));inp.oninput=()=>{v.textContent=inp.value;clearTimeout(saveT[k.name]);saveT[k.name]=setTimeout(()=>put(k.name,k.kind==='int'?parseInt(inp.value,10):parseFloat(inp.value)),350);};row.append(inp,v);}
    const rs=el('button','i','↺');rs.title='Back to '+k.default;rs.style.visibility=k.changed?'visible':'hidden';rs.onclick=async()=>{await POST('/api/yard/knobs/reset',{name:k.name});await refreshKnobs();};row.append(rs);return row;}
  async function put(name,value){try{const r=await POST('/api/yard/knobs',{[name]:value});if(!r.ok){$('msg').hidden=false;$('msg').textContent=await r.text();}else{await refreshKnobs(true);}}catch(e){}}
  async function refreshKnobs(quiet){try{KN=await J('/api/yard/knobs');}catch(e){return;}$('kreset').hidden=!KN.knobs.some(k=>k.changed);if(!quiet&&sel)openNode(sel,showInside);}
  // the inside of a block: its layers drawn as a chain with their sizes, then the plain numbers, then the arithmetic
  function inside(n){const a=n.arch||{},wrap=el('div','inside');
    if(a.layers&&a.layers.length){const ch=el('div','chain');a.layers.forEach((l,i)=>{if(i)ch.append(el('span','arrow','→'));const b=el('div','lay');b.append(el('div','ls',l.size),el('div','ln',l.name));ch.append(b);});wrap.append(ch);}
    (a.rows||[]).forEach(r=>{const d=el('div','irow');d.append(el('b',null,r.label+': '),document.createTextNode(r.value));wrap.append(d);});
    if(a.formula&&a.formula.length){const f=el('pre','formula');f.textContent=a.formula.join('\\n');wrap.append(f);}
    if(n.id==='ver')versionsBox(wrap);return wrap;}
  async function versionsBox(wrap){try{const s=await J('/api/yard/status'),vs=(s.versions||[]).slice().reverse();if(!vs.length){wrap.append(el('div','mute','No version saved yet.'));return;}
      const box=el('div','irow');box.append(el('b',null,'versions: '));vs.slice(0,6).forEach(v=>{const inuse=s.in_use_version===v.n,b=el('button',inuse?'on':'skip',(inuse?'IN USE ':'RESTORE ')+'v'+v.n);b.title=Math.round(v.held*100)+' % on unseen words'+(v.methods?' · '+v.methods.linear:'');b.disabled=inuse;
        b.onclick=async()=>{if(!confirm('Make version '+v.n+' the one in use? Nothing is deleted.'))return;const r=await POST('/api/yard/rollback',{version:v.n});$('msg').hidden=false;$('msg').textContent=r.ok?'Version '+v.n+' is now in use.':(await r.text());loadResult();openNode('ver',true);};box.append(b,document.createTextNode(' '));});wrap.append(box);}catch(e){}}
  async function openNode(id,inn){try{const c=await J('/api/yard/canvas?compact=1');c.nodes.forEach(m=>{if(NODE[m.id])NODE[m.id].arch=m.arch;});KN=await J('/api/yard/knobs');}catch(e){}
    sel=id;selEdge=null;showInside=!!inn;eEls.forEach(q=>q.g.classList.remove('sel'));Object.values(gById).forEach(g=>g.classList.toggle('sel',g.dataset.id===id));const n=NODE[id],box=$('nodebox');box.hidden=false;box.replaceChildren();
    const h=el('div','nh');h.append(el('b',null,n.title),el('span','mute',' ('+(n.kind||'')+') '),document.createTextNode(n.info),el('span','sp'));const tg=el('button',showInside?'on':'skip','INSIDE');tg.title='Layers, numbers and arithmetic';tg.onclick=()=>openNode(id,!showInside);const cx=el('button','skip','CLOSE');cx.title='Let go of this block';cx.onclick=closeNode;h.append(tg,cx);box.append(h);
    if(showInside)box.append(inside(n));
    const ks=n.knobs.map(name=>KN.knobs.find(k=>k.name===name)).filter(Boolean);
    if(ks.length){box.append(el('div','sub','SETTINGS'));ks.forEach(k=>box.append(knobRow(k)));}else box.append(el('div','mute','Nothing to adjust here.'));}
  // an arrow: what travels along it and what the block at the other end does with it, then how often it lit in the last session
  async function openEdge(id){const x=eEls.find(q=>q.e.id===id);if(!x)return;if(selEdge===id){closeNode();return;}selEdge=id;sel=null;Object.values(gById).forEach(g=>g.classList.remove('sel'));eEls.forEach(q=>q.g.classList.toggle('sel',q.e.id===id));
    const e=x.e,box=$('nodebox');box.hidden=false;box.replaceChildren();const h=el('div','nh');h.append(el('b',null,NODE[e.fromNode].title+' → '+NODE[e.toNode].title),document.createTextNode('  '+e.label));const cx=el('button','skip','CLOSE');cx.onclick=closeNode;h.append(cx);box.append(h,el('div','irow',e.info||''));
    const hist=el('div','mute','Looking at this session...');box.append(hist);
    try{const j=await J('/api/yard/events?since=0'),mine=j.events.filter(v=>v.edge===id);hist.textContent=mine.length?('Seen '+mine.length+' time'+(mine.length>1?'s':'')+' since the Hub started. Latest: '+mine[mine.length-1].text):'Nothing has travelled along this arrow since the Hub started. Start a session and it lights.';}catch(err){hist.textContent='';}}
  const flash=(e,c,ms)=>{e.classList.add(c);setTimeout(()=>e.classList.remove(c),ms);};
  function showEvents(evs){evs.forEach(ev=>{const g=gById[ev.node];if(g){g._live.textContent=(ev.text||'').slice(0,34);flash(g,ev.improved?'improved':'pulse',ev.improved?3500:450);}
      const x=eEls.find(q=>q.e.id===ev.edge);if(x)flash(x.g,'lit',550);
      if(['improved','saved','imitated','relabel','agreement','stopped','replayed'].includes(ev.kind))flog.unshift(ev);});
    flog=flog.slice(0,6);$('flog').replaceChildren(...flog.map(ev=>el('div',ev.improved?'yes':'mute',(ev.improved?'↑ ':'· ')+ev.text)));}
  async function poll(){try{const j=await J('/api/yard/events?since='+lastN);if(j.last<lastN)lastN=0;if(j.events.length){lastN=j.last;showEvents(j.events);}
      $('go').hidden=!!j.running;$('stop').hidden=!j.running;$('phase').textContent=j.running?(j.phase+' ('+Math.round(100*j.done/Math.max(1,j.total))+' %)'):'';
      if(wasRunning&&!j.running)loadResult();wasRunning=!!j.running;}catch(e){}}
  async function loadResult(){try{const s=await J('/api/yard/status'),r=s.report,box=$('result');
    if(!s.ready){box.textContent='numpy is not installed; practising needs it.';return;}
    if(!r){box.textContent='No session yet.';return;}
    const m=r.means||{},v=s.in_use_version,att=r.attested_agreement&&r.attested_agreement.rate!=null?' · agrees with your attested routines on '+pct(r.attested_agreement.rate):'',sf=r.safety?' · forbidden pressed on '+r.safety.breaches+' of '+r.safety.screens+' screens':'';
    box.textContent='Last session: version '+(v||'?')+', '+r.episodes+' episodes. Unseen words: learned '+pct((m['learned, linear']||{}).held||0)+' · rule of thumb '+pct((m['rule of thumb']||{}).held||0)+' · random '+pct((m.random||{}).held||0)+att+sf;}catch(e){}}
  $('go').onclick=async()=>{$('go').disabled=true;$('msg').hidden=true;try{const r=await POST('/api/yard/practice',{confirm:true});if(!r.ok)throw Error(await r.text()||('error '+r.status));const j=await r.json();
      if(j.stopped){$('msg').hidden=false;$('msg').textContent='Stopped. Nothing was saved.';}}catch(e){$('msg').hidden=false;$('msg').textContent=String(e.message||e);}finally{$('go').disabled=false;poll();loadResult();}};
  $('stop').onclick=async()=>{$('stop').disabled=true;try{await POST('/api/yard/practice/stop');}catch(e){}$('stop').disabled=false;};
  $('kreset').onclick=async()=>{if(!confirm('Put every number back to its default?'))return;await POST('/api/yard/knobs/reset',{});await refreshKnobs();};
  function flowStart(){let p=null;if(!CV)p=loadFlow().then(()=>refreshKnobs(true));loadResult();if(!timer)timer=setInterval(poll,500);poll();return p;}
  function flowStop(){clearInterval(timer);timer=0;}

  // ---- WHY: what the saved learner would press on each screen, with the features behind it and the weights a step would move
  function whyView(j){
    const box=el('div','wy');
    if(j.error){box.append(el('div','mute',j.error));return box;}
    box.append(el('div','mute',j.routine+': the learner would press the same control on '+j.agree+' of '+j.of+' steps. '+(j.note||'')));
    j.steps.forEach(s=>{const d=el('div','wy');d.append(el('h4',null,'Step '+s.step+(s.routine_presses?' - the routine presses '+s.routine_presses:'')+(s.live_did?' - the live agent did: '+s.live_did:'')));
      s.candidates.forEach(c=>{const r=el('div','cand'+(c.best?' top':'')+(c.pressed?' pr':''));r.append(el('span','nm',c.action),el('span','mute',pct(c.p)+' (score '+c.score+')'));const b=el('span','bar'),i=el('i');i.style.width=Math.max(1,Math.round(c.p*100))+'%';b.append(i);r.append(b);d.append(r);
        if(c.best||c.pressed)d.append(el('div','bc','because: '+c.because.map(x=>x.feature+' '+(x.part>0?'+':'')+x.part).join('; ')));});
      if(s.moves&&s.moves.length)d.append(el('div','mv','Learning from this press would move: '+s.moves.map(m=>m.weight+' '+(m.direction==='up'?'up':'down')+' '+Math.abs(m.change)).join('; ')));
      box.append(d);});
    return box;}
  async function liveTasks(){
    const L=$('livelist');L.replaceChildren();let j={tasks:[]};try{j=await J('/api/yard/why/live');}catch(e){}
    $('livenote').textContent=j.tasks.length?'Tasks the live agent did while shadow mode was on. WHY shows each screen it was given and what the saved learner would have pressed.':'None kept yet: switch shadow mode on, then do a task by voice.';
    j.tasks.forEach(t=>{const c=el('div','card rc');c.append(el('div','said',t.goal+' ('+t.steps+' steps)'),el('div','why',new Date(t.at*1000).toLocaleString()));const w=el('div'),b=el('button','skip','WHY');
      b.onclick=async()=>{if(w.childNodes.length){w.replaceChildren();return;}w.append(el('div','mute','Working it out...'));try{w.replaceChildren(whyView(await J('/api/yard/why/live?goal='+encodeURIComponent(t.goal)+'&at='+t.at)));}catch(e){w.replaceChildren(el('div','mute','Could not explain this one.'));}};
      c.append(b,w);L.append(c);});}

  // ---- ROUTINES
  // What the learners take from your trusted routines: said in plain words, with the switch beside it.
  async function routineData(){
    const d=$('rdata');let j;try{j=await J('/api/yard/routine-data');}catch(e){d.textContent='Could not read what the routines give the learners.';return;}
    d.replaceChildren();d.className='';
    const head=el('div','row'),sw=el('button',j.on?'part':'skip',j.on?'TRUSTED ROUTINES TEACH THE LEARNERS: ON':'TRUSTED ROUTINES TEACH THE LEARNERS: OFF');
    sw.title='Switch whether the routines you trusted teach the learners. Off: they are only checks.';sw.onclick=async()=>{await POST('/api/yard/knobs',{routine_data:!j.on});routineData();};
    const more=el('button','skip','DETAILS'),box=el('div','card');box.hidden=true;more.onclick=()=>{box.hidden=!box.hidden;more.textContent=box.hidden?'DETAILS':'HIDE DETAILS';};head.append(sw,more);d.append(head,box);const dd=box;
    dd.append(el('div','mute',j.routines.length+' trusted routine'+(j.routines.length===1?'':'s')+' · '+j.sentences+' request'+(j.sentences===1?'':'s')+' for the router · '+j.steps+' pressed step'+(j.steps===1?'':'s')+' for the learner'+(j.held_out?' · '+j.held_out+' kept out as a test':'')+'.'));
    j.routines.forEach(r=>{const x=el('div','mute','• '+r.text+' → '+r.bin+', '+r.steps+' step'+(r.steps===1?'':'s')+(r.confidence!=null?', the model was '+Math.round(r.confidence*100)+' % sure of them when recording (its own word)':'')+', replayed '+r.replays_ok+' good / '+r.replays_bad+' bad · '+r.used_as);dd.append(x);});
    dd.append(el('div','mute','Your trust is the label. The confidence the model gave a step only lowers that step weight; it is never the answer. The router fine-tune needs 100 requests: this is how many of them come from routines. '+(j.note||'')));
  }
  // ---- OVERVIEW: one row per thing that learns, in the order data travels; the explanation of a row is behind its button
  // the font size of a terminal panel is picked so that the whole table fits: largest first, down to 10 px
  function fit(box){if(!box||box.offsetParent===null)return;box.classList.remove('tight');let px=window.innerWidth<900?13:15;box.style.setProperty('--tf',px+'px');if(window.innerWidth<900)return;while(px>10&&box.scrollHeight>box.clientHeight+1){px-=.5;box.style.setProperty('--tf',px+'px');}if(box.scrollHeight>box.clientHeight+1)box.classList.add('tight');}
  addEventListener('resize',()=>{fit($('ovlist'));fit($('scterm'));fit($('mdterm'));});
  // What can be changed from the overview, per learner: only things that really change behaviour, each one the same call the other tabs make.
  // SHADOW or APPLY on the presets also switches SHADOW MODE (the master switch at the top left) on: scoring and picking do nothing while it is off, so the two are one action. OFF only turns the presets off.
  async function setPresets(v){await POST('/api/yard/knobs',{preset_mode:v});if(v!=='off'){await POST('/api/yard/settings',{shadow:true,learning:true});}await switches();}
  function lever(r,j){
    const d=el('div','lv'),mini=(t,fn,on)=>{const b=el('button','mini'+(on?' on':''),t);b.type='button';b.disabled=!!on;b.onclick=fn;return b;};
    d.append(el('span','dim','change:'));
    if(r.id==='presets'){const cur={off:'off','shadow-picks':'shadow',live:'apply'}[r.state];[['off','OFF'],['shadow','SHADOW'],['apply','APPLY']].forEach(([v,t])=>d.append(mini(t,async()=>{await setPresets(v);overview();},cur===v)));d.append(el('span','dim','per-model results: MODELS tab'));}
    else if(r.id==='routines'){const on=!!((j.switches||[])[0]||{}).on;d.append(mini('TEACH THE LEARNERS',async()=>{await POST('/api/yard/knobs',{routine_data:true});overview();},on),mini('ONLY CHECKS',async()=>{await POST('/api/yard/knobs',{routine_data:false});overview();},!on),mini('ROUTINES',()=>tab('routines')));}
    else if(r.id==='router')d.append(mini('GRADE REQUESTS (TEACH)',()=>tab('teach')));
    else if(r.id==='bandits')d.append(mini('CHOOSE THE WATCHED LEARNER (SCORES)',()=>tab('scores')));
    else if(r.id==='policy')d.append(mini('APPROVE TASKS (ROUTINES)',()=>tab('routines')));
    else return null;
    return d;}
  async function overview(){
    let j;const box=$('ovlist');try{j=await J('/api/yard/overview');}catch(e){box.textContent='overview unavailable: '+e.message;return;}
    box.replaceChildren();box.append(el('div','tnext',j.next));
    const COL={off:'off',recording:'part','shadow-picks':'part',practice:'part',shadow:'part',live:'ok'},WORD={off:'OFF',recording:'COLLECTING','shadow-picks':'SHADOW',practice:'PRACTISED',shadow:'SHADOW',live:'LIVE'};
    const h=el('div','th tr');['learner','mode','input','data','acts on','gate'].forEach(x=>h.append(el('div',null,x)));box.append(h);
    j.rows.forEach(r=>{const row=el('div','tr');row.append(el('div','tn',r.name),el('div','ts '+(COL[r.state]||'part'),WORD[r.state]||r.state),el('div',null,r.from),el('div',null,r.amount),el('div',null,r.changes),el('div',null,r.needs));
      (r.details||[]).forEach(([k,v])=>{const d=el('div','td');d.append(el('b',null,k+': '),document.createTextNode(v));row.append(d);});
      const lv=lever(r,j);if(lv)row.append(lv);box.append(row);});
    fit(box);
  }
  async function routines(){
    routineData();
    const box=$('rlist');box.replaceChildren();let rows=[],gold={routines:[]},cands=[],s={};
    try{[rows,gold,cands,s]=await Promise.all([J('/api/pc/routines').then(j=>j.routines||[]),J('/api/yard/golden'),J('/api/yard/candidates').then(j=>j.candidates||[]).catch(()=>[]),J('/api/yard/settings')]);}catch(e){box.textContent='Could not read the routines: '+e.message;return;}
    $('freshnote').textContent=s.fresh_since?'Learners read only what happened after '+new Date(s.fresh_since*1000).toLocaleString()+'.':'Learners read everything until the first time shadow mode is switched on.';
    $('fresh').onclick=async()=>{if(!confirm('FRESH START: learners read only new rows from now on, and the routines trusted right now stay your checks (and, if the switch is on, training data). Nothing is deleted.'))return;await POST('/api/yard/settings',{fresh:true});routines();};
    const att=new Set((gold.routines||[]).map(r=>r.id)),chk={};cands.forEach(c=>chk[c.id]=c);
    let fol={filed:[],days:30};try{fol=await J('/api/yard/routine-folder');}catch(e){}
    const filed=new Set(fol.filed||[]);
    const folder=el('div','fold'),fhead=el('div','fhead'),finner=el('div','finner');let fopen=false;try{fopen=localStorage.getItem('hub-rl-folder')==='1';}catch(e){}
    const fpaint=()=>{finner.hidden=!fopen;fhead.textContent=(fopen?'▾ ':'▸ ')+'TRUSTED FOLDER ('+filed.size+')  trusted routines move here after '+fol.days+' days; drag one in or out';};
    fhead.onclick=()=>{fopen=!fopen;try{localStorage.setItem('hub-rl-folder',fopen?'1':'0');}catch(e){}fpaint();};
    const fileTo=async(id,to)=>{const x=await POST('/api/yard/routine-folder',{id,filed:to});if(!x.ok){alert(await x.text());return;}routines();};
    folder.addEventListener('dragover',ev=>{ev.preventDefault();folder.classList.add('over');});folder.addEventListener('dragleave',()=>folder.classList.remove('over'));
    folder.addEventListener('drop',ev=>{ev.preventDefault();folder.classList.remove('over');const id=ev.dataTransfer.getData('text/plain');if(id&&!filed.has(id))fileTo(id,true);});
    box.addEventListener('dragover',ev=>{if(!folder.contains(ev.target))ev.preventDefault();});
    box.addEventListener('drop',ev=>{if(folder.contains(ev.target))return;ev.preventDefault();const id=ev.dataTransfer.getData('text/plain');if(id&&filed.has(id))fileTo(id,false);});
    folder.append(fhead,finner);fpaint();
    if(!rows.length){box.append(el('div','card','No routines yet.'));$('rdetail').replaceChildren(el('div','mute pad','A routine appears here once Smith has done a task on this PC and you have saved it.'));return;}
    let openId=null;try{openId=sessionStorage.getItem('hub-rl-open');}catch(e){}if(!rows.some(x=>x.id===openId))openId=rows[0].id;
    rows.forEach(r=>{
      const c=el('div','card rc'),head=el('div','rhead'),tw=el('span','tw','▸'),body=el('div','rbody');body.hidden=true;
      if(r.status==='trusted'){c.draggable=true;c.addEventListener('dragstart',ev=>{ev.dataTransfer.setData('text/plain',r.id);ev.dataTransfer.effectAllowed='move';});}
      head.append(tw,el('span','said',r.title));
      const m=el('span','rchips');
      m.append(el('span','chip '+(r.status==='trusted'?'ok':r.status==='disabled'?'no':'part'),r.status.toUpperCase()),document.createTextNode(' '),el('span','chip',r.successes+' good · '+r.failures+' bad'));
      if(r.last_replay){const lr=r.last_replay,ago=Math.max(1,Math.round((Date.now()/1000-lr.at)/60));m.append(document.createTextNode(' '),el('span','chip '+(lr.ok?'ok':'no'),(lr.ok?'last replay worked':'last replay FAILED')+' · '+(ago<90?ago+' min ago':Math.round(ago/60)+' h ago')));}
      if(r.status==='trusted'&&r.last_replay&&r.last_replay.ok===false){m.append(document.createTextNode(' '),el('span','chip part','trusted: its newest run failed'));}
      if(att.has(r.id)){m.append(document.createTextNode(' '),el('span','chip ok','attested'));}
      const k=chk[r.id];if(k){m.append(document.createTextNode(' '),el('span','chip '+(k.ready?'ok':'part'),k.ready?'yard: looks ready':'yard: not ready'));}
      head.append(m);c.append(head);
      // the buttons are the first thing in the body, so what they open appears under them and never needs a scroll to be closed again
      const bar=el('div','rbar'),howBox=el('div','rgrp left'),stateBox=el('div','rgrp right'),seg=el('div','seg'),rp=el('button','part','REPLAY'),again=el('button','part','ATTEMPT AGAIN'),stepsBtn=el('button','skip','STEPS'),runBtn=el('button','skip','LAST RUN'),why=el('button','skip','WHY'),sCand=el('button',null,'CANDIDATE'),sTrust=el('button',null,'TRUSTED'),sOff=el('button',null,'DISABLED'),del=el('button','no','DELETE');
      stateBox.append(el('span','mute','STATE'),seg,del);seg.append(sCand,sTrust,sOff);howBox.append(rp,again,stepsBtn,runBtn,why);
      if(r.status==='trusted'){const fb=el('button','skip',filed.has(r.id)?'TAKE OUT OF FOLDER':'FILE AWAY');fb.title='The trusted folder keeps the list short. Filing changes nothing about how the routine runs.';fb.onclick=()=>fileTo(r.id,!filed.has(r.id));howBox.append(fb);}bar.append(howBox,stateBox);
      rp.title='Play the saved steps now, on this PC, and keep a record of each one. It opens the app first if it is closed. It does not change the routine.';
      stepsBtn.title='The steps this routine presses, in order. You can remove, move or rename them.';why.title='What the learner would press on each screen and the features behind that. It only explains: it is not where you write a reason.';
      again.title='Say the task to the Hub again, as you would to Smith: it opens the app first, then does the task fresh and checks it. The old recording is not replayed. A good attempt replaces the steps of a candidate.';
      const note=el('div','why'),stepsBox=el('div'),runBox=el('div'),wy=el('div');
      const NOTES=(window.__rlNotes=window.__rlNotes||{});const say=(txt,kind)=>{NOTES[r.id]={txt,kind};note.textContent=txt;note.style.color=kind==='ok'?'#00e676':kind==='bad'?'#ff6b6b':kind==='stop'?'#e0a53c':'';note.style.fontWeight=kind?'700':'';};
      if(NOTES[r.id])say(NOTES[r.id].txt,NOTES[r.id].kind);
      if(k&&!k.ready)note.textContent=k.reasons.join('. ')+'.';
      if(k&&k.ready)note.textContent='No forbidden control, replayed clean, and the learner agrees on '+(k.agree==null?'(no learner yet)':pct(k.agree))+' of its steps. Only you can approve it.';
      const noteBox=el('div','rnote'),ta=el('textarea'),saveN=el('button','part','SAVE NOTE');ta.rows=3;ta.value=r.note||'';ta.placeholder='Why this routine works or does not, and what to change. It is kept with the routine and read when we train; it never changes how the routine runs.';
      saveN.onclick=async()=>{const x=await POST('/api/pc/routines/'+r.id+'/note',{note:ta.value});say(x.ok?'Note saved.':'Note not saved: '+(await x.text()),x.ok?'ok':'bad');};noteBox.append(ta,saveN);
      body.append(bar,noteBox,note,runBox,stepsBox,wy);again.hidden=r.status==='trusted'||r.tool!=='ui';
      const setOpen=v=>{if(v){document.querySelectorAll('#rlist .rc.open').forEach(x=>x._close&&x._close());if(!runBox.childNodes.length)loadRun();body.hidden=false;$('rdetail').replaceChildren(el('div','said',r.title),body);}else{body.hidden=true;if(body.parentNode===$('rdetail'))$('rdetail').replaceChildren(el('div','mute pad','Pick a routine on the left.'));}
      tw.textContent=v?'▾':'▸';c.classList.toggle('open',v);try{if(v)sessionStorage.setItem('hub-rl-open',r.id);else if(sessionStorage.getItem('hub-rl-open')===r.id)sessionStorage.removeItem('hub-rl-open');}catch(e){}};c._close=()=>setOpen(false);
      head.onclick=()=>setOpen(body.hidden);
      // the steps, as a list you can change: drop a step, move it, or say which control it presses
      let lastRun=null,picsOpen=false;
      const showSteps=async()=>{stepsBox.replaceChildren(el('div','mute','Reading the steps...'));
        try{const j=await J('/api/pc/routines/'+r.id+'/steps'),list=el('div','steps');
          if(!j.steps.length){stepsBox.replaceChildren(el('div','mute','This routine has no steps saved.'));return;}
          const edit=async(ord,body2)=>{const x=await POST('/api/pc/routines/'+r.id+'/steps/'+ord,body2);if(!x.ok){note.textContent=await x.text();}await showSteps();};
          const lastBy={};((lastRun&&lastRun.trace)||[]).forEach(t=>{if(t.ordinal!=null)lastBy[t.ordinal]=t;});
          const off=(j.steps[0]&&j.steps[0].fixed&&j.steps[0].ordinal===-1)?1:0;
          j.steps.forEach((x,i)=>{const row=el('div','step'),nm=(x.target&&x.target.name)||'';
            const label=el('span','sl');label.append(el('b',null,(i+1)+'. '),document.createTextNode(x.tool.toLowerCase()+' '),el('span','sn','“'+(nm.length>48?nm.slice(0,48)+'…':nm)+'”'),el('span','mute',(x.target&&x.target.control?'  '+x.target.control:'')+(x.target&&x.target.path?' in '+x.target.path:'')));label.title=nm;
            if(x.fixed){label.replaceChildren(el('b',null,(i+1)+'. '),document.createTextNode('open app '),el('span','sn','“'+nm+'”'));const how=el('div','mute');how.textContent='Command: '+x.command+'. Name taken from '+x.source+'.';row.append(label,how);if(x.launch){const g1=el('button','i','▶'),gN=el('button','i','⏭');g1.title='Run just this step now: open the app (or bring it forward) and wait for its window.';gN.title='Run this step and every step after it.';g1.onclick=()=>runSteps(-1,'one',1);gN.onclick=()=>runSteps(-1,'from',1);row.append(g1,gN);}list.append(row);return;}
            if(x.confidence!=null){const cf=el('div','mute');cf.textContent='The model said it was '+Math.round(x.confidence*100)+' % sure of this step when it recorded it (its own word, not a measurement).';label.append(cf);}
            const t=lastBy[x.ordinal];
            if(t){const res=el('div','mute');res.style.color=t.error?'#ff6b6b':'#00e676';res.textContent='Last run: '+(t.error?'FAILED - '+t.error:'worked')+' · '+secs(t.ms);label.append(res);}
            if(x.note){const nt=el('div','mute');nt.textContent='Note: '+x.note;nt.style.fontStyle='italic';label.append(nt);}
            const go1=el('button','i','▶'),goN=el('button','i','⏭'),nb=el('button','i','NOTE'),up=el('button','i','↑'),dn=el('button','i','↓'),rn=el('button','i','✎'),rm=el('button','i','✕');
            go1.title='Run just this step now, on the screen as it is. Put the app on the page the step expects first.';goN.title='Run this step and every step after it, on the screen as it is.';nb.title='Write why this step works or does not. It is kept with the step and read when we train.';
            up.title='Move up';dn.title='Move down';rn.title='Change which control it presses';rm.title='Remove this step';
            go1.onclick=()=>runSteps(x.ordinal,'one',i+1);goN.onclick=()=>runSteps(x.ordinal,'from',i+1);
            nb.onclick=async()=>{const v=prompt('Why this step works, or does not (kept with the step, read when we train):',x.note||'');if(v!==null)await edit(x.ordinal,{note:v});};
            up.disabled=i<=off;dn.disabled=i===j.steps.length-1;
            up.onclick=()=>edit(x.ordinal,{to:i-1-off});dn.onclick=()=>edit(x.ordinal,{to:i+1-off});
            rn.onclick=()=>{const v=prompt('The control this step presses (as it is named on screen):',nm);if(v&&v.trim()&&v!==nm)edit(x.ordinal,{name:v.trim()});};
            rm.onclick=async()=>{const y=await fetch('/api/pc/routines/'+r.id+'/steps/'+x.ordinal,{method:'DELETE'});if(!y.ok)note.textContent=await y.text();await showSteps();routinesStatus();};
            row.append(label);
            if(picsOpen&&t&&t.shot&&lastRun){const im=el('img');im.src='/api/runs/'+lastRun.id+'/shot/'+t.shot;im.style.cssText='width:110px;border-radius:5px;margin-left:8px;cursor:zoom-in;border:1px solid '+(t.error?'#ff6b6b':'rgba(0,230,118,.3)');im.onclick=()=>lightbox(im.src,'Step '+(i+1)+': '+(x.tool||'').toLowerCase()+' “'+nm+'”  ·  '+secs(t.ms)+(t.error?'  ·  FAILED: '+t.error:'  ·  worked'));row.append(im);}
            row.append(go1,goN,nb,up,dn,rn,rm);list.append(row);});
          stepsBox.replaceChildren(list,el('div','mute',r.status==='trusted'?'Changing a step makes this a candidate again with a clean record: it has to be approved or replayed twice before it is trusted. A note or a part-run does not.':'To study one step: put the app on the page it expects, then press its play button. Running a part of the routine never changes its record.'));
        }catch(e){stepsBox.replaceChildren(el('div','mute',String(e)));}};
      const secs=ms=>ms==null?'-':(ms/1000).toFixed(1)+' s';
      // The newest replay or attempt: every step with its time and a picture of the window after it. This is what to look at before approving a candidate.
      const showRun=run=>{runBox.replaceChildren();if(!run||!run.trace)return;
        const list=el('div','steps'),bad=run.trace.filter(x=>x.error).length;
        const fill=()=>run.trace.forEach((x,i)=>{const row=el('div','step'),lab=el('span','sl');
          lab.append(el('b',null,(i+1)+'. '),document.createTextNode((x.do||'')+' '),el('span','sn','“'+String(x.control||'').slice(0,48)+'”'),el('span','mute','  '+secs(x.ms)+(x.confidence!=null?'  ·  model '+Math.round(x.confidence*100)+' % sure':'')+(x.error?'  - '+x.error:'')));
          if(x.why&&!x.error){const cm=el('div','mute');cm.textContent='Command: '+x.why;lab.append(cm);}
          row.append(lab);if(x.shot){const im=el('img');im.src='/api/runs/'+run.id+'/shot/'+x.shot;im.style.cssText='width:110px;border-radius:5px;margin-left:8px;cursor:zoom-in;border:1px solid '+(x.error?'#ff6b6b':'rgba(0,230,118,.3)');im.onclick=()=>lightbox(im.src,'Step '+(i+1)+': '+(x.do||'')+' “'+String(x.control||'')+'”  ·  '+secs(x.ms)+(x.error?'  ·  FAILED: '+x.error:''));row.append(im);}
          list.append(row);});
        runBox.append(el('div','mute',(run.kind==='replay'?'LAST REPLAY':'LAST ATTEMPT')+' · '+new Date(run.at*1000).toLocaleString()+' · '+secs(run.ms)+' · '+(run.ok?'worked':'did not work')+(bad?' · '+bad+' step(s) failed':'')+' · '+(run.say||'')));
        if(run.sentence)runBox.append(el('div','mute','Asked as: “'+run.sentence+'”'+(run.opened&&run.opened.how?'  ·  step 1, open the app: '+run.opened.how+(run.opened.ms!=null?' ('+secs(run.opened.ms)+')':''):'')));
        const lw=el('div');lw.hidden=!picsOpen;let filled=false;runBox._fill=()=>{if(!filled){filled=true;fill();lw.append(list);}};if(picsOpen)runBox._fill();runBox.append(lw);runBox._lw=lw;};
      const loadRun=async()=>{try{const j=await J('/api/pc/routines/'+r.id+'/last-run');lastRun=j.run;showRun(j.run);}catch(e){}};
      let busy=false;
      const working=(btn,label,on)=>{busy=on;btn.textContent=on?'STOP':label;btn.classList.toggle('no',on);btn.classList.toggle('part',!on);};
      const stopIt=async()=>{await POST('/api/pc/stop');note.textContent='Stopping: it ends at its next step.';};
      const routinesStatus=()=>{};
      runBtn.title='The newest replay or attempt, step by step, with a picture of the window after each one. Closed until you ask.';runBtn.setAttribute('aria-expanded','false');
      runBtn.onclick=()=>{picsOpen=!picsOpen;runBtn.classList.toggle('on',picsOpen);runBtn.setAttribute('aria-expanded',String(picsOpen));if(runBox._lw)runBox._lw.hidden=!picsOpen;if(picsOpen&&runBox._fill)runBox._fill();if(stepsOpen)showSteps();};
      let stepsOpen=false;stepsBtn.setAttribute('aria-expanded','false');
      stepsBtn.onclick=()=>{stepsOpen=!stepsOpen;stepsBtn.classList.toggle('on',stepsOpen);stepsBtn.setAttribute('aria-expanded',String(stepsOpen));if(!stepsOpen){stepsBox.replaceChildren();return;}showSteps();};
      sCand.title='Not yet approved. The default: a routine never becomes trusted by itself, however many times it worked.';sTrust.title='You have read the steps and approve this routine. Only you can set this.';sOff.title='Never run this routine.';
      [[sCand,'candidate'],[sTrust,'trusted'],[sOff,'disabled']].forEach(p=>{p[0].classList.toggle('on',r.status===p[1]);p[0].setAttribute('aria-pressed',String(r.status===p[1]));});
      [[sCand,'candidate'],[sTrust,'trusted'],[sOff,'disabled']].forEach(p=>{p[0].onclick=async()=>{if(r.status===p[1])return;await POST('/api/pc/routines/'+r.id+'/status',{status:p[1]});routines();};});
      del.onclick=async()=>{if(!confirm('Delete this routine for good? '+r.title))return;await fetch('/api/pc/routines/'+r.id,{method:'DELETE'});routines();};
      // A replay can take a while (Windows needed 14 s to start Apple Music), so it counts its seconds out loud, and ends with one line that cannot be misread.
      const clock=(label)=>{const t0=Date.now();const tick=setInterval(()=>{note.style.color='';note.textContent=label+' '+Math.round((Date.now()-t0)/1000)+' s...  (STOP ends it)';},500);return ()=>clearInterval(tick);};
      const verdict=(j,secsTxt,extra,what)=>{what=what||'REPLAY';if(j&&j.route==='stopped')return say('STOPPED by you'+secsTxt+'. That is not a result: '+(extra||'the routine is unchanged.'),'stop');
        if(j&&j.ok)return say(what+' WORKED'+secsTxt+': '+(j.say||'')+(what==='REPLAY'&&r.status==='trusted'?' It stays trusted.':''),'ok');
        return say(what+' FAILED'+secsTxt+': '+((j&&j.say)||'no answer')+(what==='REPLAY'&&!(j&&j.demoted)&&r.status==='trusted'?' It stays trusted until it fails twice in a row.':''),'bad');};
      const runSteps=async(ord,mode,n)=>{if(busy){await stopIt();return;}
        if(!confirm((mode==='one'?'Run step '+n+' only':'Run step '+n+' and every step after it')+' now? Put the app on the page this step expects first. It presses things on this PC; STOP ends it. The routine record is not changed.'))return;
        working(rp,'REPLAY',true);again.disabled=true;const done=clock('Running');const t0=Date.now();let j=null,err='';
        try{const x=await POST('/api/pc/routines/'+r.id+'/steps/'+ord+'/run',{mode});if(x.ok)j=await x.json();else err=await x.text();}catch(e){err=String(e);}
        finally{done();working(rp,'REPLAY',false);again.disabled=false;}
        const s=' in '+((Date.now()-t0)/1000).toFixed(1)+' s';
        if(j)verdict(j,s,null,'STEP');else say('STEP FAILED'+s+': '+err,'bad');
        await loadRun();await showSteps();};
      rp.onclick=async()=>{if(busy){await stopIt();return;}
        if(!confirm('Replay "'+r.title+'" now? It opens the app if it is closed and presses things on this PC. STOP ends it.'))return;working(rp,'REPLAY',true);again.disabled=true;const done=clock('Replaying');const t0=Date.now();let j=null,err='';
        try{const x=await POST('/api/pc/routines/'+r.id+'/run?test=1');if(x.ok)j=await x.json();else err=await x.text();}catch(e){err=String(e);}
        finally{done();working(rp,'REPLAY',false);again.disabled=false;}
        const s=' in '+((Date.now()-t0)/1000).toFixed(1)+' s';
        if(j)verdict(j,s);else say('REPLAY FAILED'+s+': '+err,'bad');
        await loadRun();routines();};
      again.onclick=async()=>{if(busy){await stopIt();return;}
        if(!confirm('Ask the agent to do "'+r.title+'" again from the start? It will press things on this PC; STOP ends it.'))return;working(again,'ATTEMPT AGAIN',true);rp.disabled=true;say('Trying again from the start...','');
        try{const x=await POST('/api/pc/routines/'+r.id+'/reattempt');const j=x.ok?await x.json():null;if(j)say((j.ok?'ATTEMPT WORKED: ':'ATTEMPT FAILED: ')+(j.say||''),j.ok?'ok':'bad');else say('ATTEMPT FAILED: '+(await x.text()),'bad');}catch(e){say('ATTEMPT FAILED: '+String(e),'bad');}
        working(again,'ATTEMPT AGAIN',false);rp.disabled=false;await loadRun();routines();};

      let whyOpen=false;why.setAttribute('aria-expanded','false');
      why.onclick=async()=>{whyOpen=!whyOpen;why.classList.toggle('on',whyOpen);why.setAttribute('aria-expanded',String(whyOpen));if(!whyOpen){wy.replaceChildren();return;}
        wy.replaceChildren(el('div','mute','Working out what the learner would press...'));wy.scrollIntoView({block:'nearest'});
        try{const j=await J('/api/yard/why/routine/'+r.id);wy.replaceChildren(el('div','whyh','WHY: what the learner would press on each screen, and the features behind it'),whyView(j));}
        catch(e){wy.replaceChildren(el('div','mute','Could not explain this routine: '+e));}wy.scrollIntoView({block:'nearest'});};
      (filed.has(r.id)?finner:box).append(c);if(openId===r.id)setOpen(true);});
    box.append(folder);}

  // ---- SCORES
  async function scores(){
    const box=$('scterm');box.replaceChildren();let j;try{j=await J('/api/yard/fitness');}catch(e){box.textContent='scores unavailable: '+e.message;return;}
    const rate=r=>r&&r.n?pct(r.rate):'',iv=r=>r&&r.n?' ['+Math.round(r.lower95*100)+'-'+Math.round(r.upper95*100)+']':'';
    const LAB={'Route':'route: request to bin','Model':'model per mission','Rung':'PC way: replay | agent','Task confidence':'PC-task confidence (Brier)','Control (yard)':'control pick, unseen layouts','Control (live shadow)':'control pick vs live agent'};
    const H=(cls,cols)=>{const d=el('div',cls);cols.forEach(c=>d.append(el('div',null,c)));return d;};
    box.append(H('sh sr',['measure','score','evidence','baseline','gate']));
    const row=(h,score,ev)=>{const r=el('div','sr');r.append(el('div','tn',LAB[h.head]||h.head),el('div',score?'num':'none',score||'--'),el('div',null,ev||'none yet'),el('div','dim',h.baseline||''),el('div','dim',h.needs||''));box.append(r);};
    j.heads.forEach(h=>{
      if(h.options){const ks=Object.keys(h.options);row(h,ks.map(k=>k+' '+rate(h.options[k])).join(' | '),ks.length?ks.map(k=>k+' '+h.options[k].k+'/'+h.options[k].n).join(' | '):'');return;}
      if(h.train){row(h,rate(h.train)+iv(h.train),h.train.n+' labelled, '+h.frozen.n+' held out');return;}
      if(h.in_good_tasks){row(h,rate(h.in_good_tasks)+iv(h.in_good_tasks),h.tasks+' tasks');return;}
      if(h.brier!==undefined){row(h,h.brier===null?'':String(h.brier),h.graded+' graded');return;}
      row(h,h.means?Object.entries(h.means).map(([k,v])=>k+' '+pct(v.held)).join(' | '):'',(h.safety?'forbidden '+h.safety.breaches+'/'+h.safety.screens+' screens':'no saved learner'));});
    box.append(el('div','sec','METHODS'));
    box.append(H('mh',['choice','method','scored','agreed','estimate','weight','']));
    const ch=j.challengers||{};
    if(!ch.error)['model','rung'].forEach(hd=>(ch[hd]||[]).forEach(l=>{const r=el('div','mr'),on=(ch.selected||{})[hd]===l.learner,b=el('button','mini',on?'WATCHED':'WATCH');
      b.disabled=l.available===false||on;b.onclick=async()=>{await POST('/api/yard/learners',{head:hd,learner:l.learner});scores();};
      r.append(el('div',null,hd),el('div',null,l.learner),el('div','dim',l.available===false?'needs '+l.needs:(l.decided||0)+' choices'),el('div',null,l.available===false?'-':String(l.agreed||0)),el('div',null,l.estimate==null?'-':pct(l.estimate)),el('div','dim',l.available===false?'-':(l.ess||0).toFixed(1)),b);box.append(r);}));
    const k=ch.router_knn||{},c2=ch.router_classifier||{},g=j.gate||{};
    box.append(el('div','tl','router: '+(k.ready?('kNN '+pct(k.knn)+(c2.ready?', classifier '+pct(c2.classifier):'')+', rules+tev '+pct(k.current)+' (leave-one-out, '+k.n+' graded)'):('needs '+(k.needs||5)+' graded requests, has '+(k.n||0)))));
    box.append(el('div','tl','gate for a new version: '+g.min_frozen+' held-out rows, 0 forbidden presses, '+g.shadow_n+' watched live choices at '+pct(g.shadow_agree||0)+', your yes'));
    fit(box);J('/api/yard/tev').then(v=>{box.append(el('div','tl','tev fine-tune: '+(v.enough?'enough graded requests ('+v.rows+'); ':'needs '+v.needed+' graded requests, has '+v.rows+' ('+v.held_out+' held out); ')+(v.hardware.cuda?'CUDA device available. ':v.hardware.note+'. ')+'nothing runs until you say go'));fit(box);}).catch(()=>{});}

  // ---- MODELS: every model that has finished scored work, local and hosted side by side, and what the preset tally would use for each role
  async function models(){
    const box=$('mdterm');box.replaceChildren();let j;try{j=await J('/api/yard/models');}catch(e){box.textContent='models unavailable: '+e.message;return;}
    const pm=el('div','pm');pm.append(el('span',null,'presets'));
    [['off','OFF'],['shadow','SHADOW'],['apply','APPLY']].forEach(([v,t])=>{const b=el('button','mini'+(j.mode===v?' on':''),t);b.type='button';b.disabled=j.mode===v;b.onclick=async()=>{b.disabled=true;await setPresets(v);models();};pm.append(b);});
    pm.append(el('span','dim',{off:'nothing recorded',shadow:'scores every mission step, picks, changes nothing',apply:'agents use the tally pick'}[j.mode]||''));box.append(pm);
    const H=(c,cols)=>{const d=el('div',c);cols.forEach(x=>d.append(el('div',null,x)));return d;};
    box.append(H('dh',['model','order','works','where','steps','reward','checks','cut','s/mission','preset per role (tries)']));
    if(!j.rows.length)box.append(el('div','none','no scored steps yet'));
    j.rows.forEach(r=>{const d=el('div','dr'),ck=r.checks.n?r.checks.ok+'/'+r.checks.n:'-';
      d.append(el('div','tn',r.model+(r.model===j.current?'  (default)':'')),el('div',null,r.order?String(r.order):'-'),el('div',r.works==='works'?'ts ok':r.works==='unmeasured'?'dim':'ts off',r.works||'-'),el('div',r.where==='local'?'ts ok':'dim',r.where),el('div',null,String(r.n)),el('div','num',r.reward==null?'-':r.reward.toFixed(2)),el('div',null,ck),el('div',r.cut?'ts part':'dim',String(r.cut)),el('div',null,r.secs==null?'-':String(Math.round(r.secs))),
        el('div','dim',Object.entries(r.roles).map(([k,v])=>k+' '+(v.pick||'testing')+' ('+v.n+')').join(' | ')));box.append(d);});
    box.append(el('div','tl',j.verdict));if(j.tally)box.append(el('div','tl',j.tally));
    box.append(el('div','tl','a preset only counts for the model that made the call; each needs '+j.need+' tries before the tally has an opinion; reward = valid, not cut off, no loops, checks passed, few tokens'));
    fit(box);}

  // ---- tabs
  const TABS=['overview','yard','teach','routines','scores','models','learner'];
  let readied=false;function ready(){if(readied)return;readied=true;try{parent.postMessage({hubReady:true},location.origin);}catch(e){}}
  function tab(name){let first=null;if(!TABS.includes(name))name='overview';document.querySelectorAll('.tabs button').forEach(b=>b.classList.toggle('on',b.dataset.tab===name));
    TABS.forEach(n=>$('tab-'+n).hidden=n!==name);if(name==='yard')first=flowStart();else flowStop();
    if(name==='teach'){const f=$('teachframe');if(!f.src)f.src=f.dataset.src;}if(name==='learner'){const f=$('learnerframe');if(!f.src)f.src=f.dataset.src;}if(name==='overview')first=overview();if(name==='routines'){first=routines();liveTasks();}if(name==='scores')first=scores();if(name==='models')first=models();try{localStorage.setItem('hub-rl-tab',name);}catch(e){}
    return Promise.resolve(first);}
  document.querySelectorAll('.tabs button').forEach(b=>b.onclick=()=>tab(b.dataset.tab));
  let first='overview';try{first=localStorage.getItem('hub-rl-tab')||'overview';}catch(e){}
  document.addEventListener('keydown',ev=>{if(ev.key==='Escape'&&(sel||selEdge)&&!document.getElementById('lb')){closeNode();ev.stopImmediatePropagation();}});
  switches();Promise.race([Promise.resolve(tab(first)),new Promise(r=>setTimeout(r,1400))]).then(()=>requestAnimationFrame(()=>requestAnimationFrame(ready)));
})();
</script></body></html>
"""


@routes.get("/yard")
async def yard_page(request: web.Request) -> web.Response:
    return web.Response(text=embedded(_HTML, request), content_type="text/html", charset="utf-8")
