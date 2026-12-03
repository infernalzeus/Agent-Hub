"""Rules of thumb from your corrections (the ExpeL / Reflexion idea, without changing any weights).

ExpeL keeps past tries and distils short rules from what succeeded against what failed; Reflexion writes a note after a failure and shows it
next time. The risk both papers' readers warn about is self-reinforcing error: a model learning from its own unchecked output. So here a rule
of thumb is built ONLY from sentences you graded in TEACH, never from what the Hub or tev decided on its own.

How a rule is formed. For each correction you made more than once (the Hub said A, you said B), take the words those sentences share, and keep
the ones that are rare among the sentences you confirmed really were A. What is left is what told A and B apart, in your own sentences:

    "play ..." with an app named  ->  app_task, not conversation   (you corrected this 3 times; e.g. "play lofi in spotify")

Where it is used: shown on the LEARNER tab; given to the Doctor when you ask it about routing; and, only if you switch on "Show tev the rules
of thumb" (KNOBS, Router yardstick), shown to tev beside your nearest corrected sentences. The R8b replay measures whether that helps.
"""
from __future__ import annotations

import re
from collections import Counter

_STOP = set("a an the to of in on for and or is it me my i you your this that please can could would will just now some with at by from be do".split())


def _words(text: str) -> "set[str]":
    return {w for w in re.findall(r"[a-z0-9']+", (text or "").casefold()) if w not in _STOP and len(w) > 1}


def lessons(limit: int = 12) -> "list[dict]":
    """[{"wrong", "right", "words", "n", "examples", "text"}], most-corrected first. Built from graded rows only."""
    from . import router_challenger as RC, knobs as K
    from ..features import binning as BIN
    ex = RC.examples()
    if not ex:
        return []
    rows = {r.get("text"): r for r in BIN._rows() if r.get("kind") not in ("outcome", "verdict") and r.get("text")}
    confirmed: "dict[str, list[set]]" = {}
    pairs: "dict[tuple, list[str]]" = {}
    for e in ex:
        if e["rules_right"]:
            confirmed.setdefault(e["label"], []).append(_words(e["text"]))
        else:
            said = (rows.get(e["text"]) or {}).get("bin")
            if said and said != e["label"]:
                pairs.setdefault((said, e["label"]), []).append(e["text"])
    try:
        need = int(K.get("lesson_min"))
    except Exception:  # noqa: BLE001
        need = 2
    out = []
    for (wrong, right), texts in pairs.items():
        if len(texts) < need:
            continue
        counts = Counter(w for t in texts for w in _words(t))
        shared = [w for w, c in counts.items() if c >= max(2, (len(texts) + 1) // 2)]
        others = confirmed.get(wrong, [])
        keep = [w for w in shared if sum(1 for o in others if w in o) <= len(others) * 0.2]
        keep.sort(key=lambda w: (-counts[w], w))
        words = keep[:4]
        what = (" and ".join(f'"{w}"' for w in words) + " in the sentence") if words else "sentences like these"
        out.append({"wrong": wrong, "right": right, "words": words, "n": len(texts), "examples": texts[:3],
                    "text": f"{what}: {right}, not {wrong} (corrected {len(texts)} times; e.g. \"{texts[0][:80]}\")"})
    out.sort(key=lambda d: (-d["n"], d["right"]))
    return out[:limit]


def for_tev() -> "list[str]":
    """The rules as short lines for tev's state, only when the switch is on. Never raises."""
    try:
        from . import knobs as K
        if not K.get("lessons_to_tev"):
            return []
        return [d["text"] for d in lessons(6)]
    except Exception:  # noqa: BLE001
        return []
