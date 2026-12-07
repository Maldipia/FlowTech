"""Auto-hook finder: rank ~3 s moments by what is said and how loud it is.

Score parts (all explainable, stored in `reasons`):
  price      a price/number is said ("₱4,500", "3k", "pesos")      +2.5
  keyword    each brand hook keyword (brand.yaml hook_keywords)   +2.0
  reveal     reveal / reaction words (look, grabe, eto na, wow)   +1.5
  energy     mean loudness vs. the loudest moment in the shoot    +0..2
  clean_in   window starts on a sentence start                    +0.5
  filler_in  window starts on a filler word                       -1.0
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Iterable

from .transcribe import Transcript

REVEAL_WORDS = ("look", "tingnan", "check", "wow", "grabe", "ganda", "solid", "fire", "finally",
                "here", "eto", "ito na", "new", "bago", "reveal", "unbox", "omg", "sobrang")
_PRICE = re.compile(r"(₱|\bphp\b|\bpesos?\b|\bpiso\b|\b\d[\d,]*(\.\d+)?\s?k\b|\b\d{3,}[\d,]*\b)", re.I)
_TOKEN = re.compile(r"[^\w₱ ]+", re.UNICODE)

PAUSE = 0.25          # gap that counts as a natural in-point
MAX_OVERRUN = 1.5     # a hook may run this much past hook_seconds to finish a phrase

W_PRICE, W_KEYWORD, W_REVEAL, W_ENERGY, W_CLEAN, W_FILLER = 2.5, 2.0, 1.5, 2.0, 0.5, -1.0


@dataclass
class Hook:
    clip_id: str
    start: float
    end: float
    score: float
    text: str = ""
    reasons: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["score"] = round(self.score, 3)
        return d


def _norm(text: str) -> str:
    return " " + _TOKEN.sub(" ", text.lower()).strip() + " "


def _count_phrases(text_norm: str, phrases: Iterable[str]) -> list[str]:
    return [p for p in phrases if f" {p.lower()} " in text_norm]


def score_window(text: str, energy: float, *, keywords: list[str], fillers: list[str],
                 first_word: str | None, sentence_start: bool) -> tuple[float, list[str]]:
    n = _norm(text)
    score, reasons = 0.0, []
    if _PRICE.search(text):
        score += W_PRICE
        reasons.append("price")
    kws = _count_phrases(n, keywords)
    if kws:
        score += W_KEYWORD * len(kws)
        reasons.append("keyword:" + ",".join(kws))
    rev = _count_phrases(n, REVEAL_WORDS)
    if rev:
        score += W_REVEAL
        reasons.append("reveal:" + ",".join(rev))
    if energy > 0:
        score += W_ENERGY * energy
        reasons.append(f"energy:{energy:.2f}")
    if sentence_start:
        score += W_CLEAN
        reasons.append("clean_in")
    if first_word and _norm(first_word).strip() in fillers:
        score += W_FILLER
        reasons.append("filler_in")
    return score, reasons


def _inside(ranges: list[tuple[float, float]], a: float, b: float) -> float:
    if b <= a:
        return 0.0
    cover = sum(max(0.0, min(b, y) - max(a, x)) for x, y in ranges)
    return cover / (b - a)


def rank(clips: list[dict], transcripts: dict[str, Transcript], energy: dict[str, list[float]], *,
         keywords: list[str], fillers: list[str], hook_seconds: float = 3.0,
         energy_window: float = 0.5, step: float = 0.5, top: int = 5,
         allowed: dict[str, list[tuple[float, float]]] | None = None) -> list[Hook]:
    """`allowed`: per-clip keep ranges; a hook must sit (>=80%) inside them,
    so a cut retake or dead air can never become the opening."""
    peak = max((max(e) for e in energy.values() if e), default=0.0) or 1.0
    hooks: list[Hook] = []
    for clip in clips:
        cid, dur = clip["id"], float(clip["duration"])
        if dur < 0.5:
            continue
        span = min(hook_seconds, dur)
        t = transcripts.get(cid) or {"segments": []}
        segs = t.get("segments", [])
        words = [w for s in segs for w in (s.get("words") or [])]
        seg_starts = {round(float(s["start"]), 3) for s in segs}
        if words:
            # clean in-points only: sentence starts and words after a pause
            starts_set = set(seg_starts)
            for prev, w in zip(words, words[1:]):
                if float(w["start"]) - float(prev["end"]) >= PAUSE:
                    starts_set.add(round(float(w["start"]), 3))
            starts = sorted(starts_set | {round(float(words[0]["start"]), 3)})
        else:
            starts = [round(i * step, 3) for i in range(int(max(dur - span, 0) / step) + 1)]
        e = energy.get(cid) or []
        for s0 in starts:
            s0 = min(s0, max(dur - span, 0.0))
            s1 = s0 + span
            in_win: list[dict] = []
            if words:
                # take whole words: everything that starts inside the window,
                # letting the last phrase finish (up to MAX_OVERRUN extra)
                in_win = [w for w in words if s0 - 1e-6 <= float(w["start"]) < s1]
                if in_win:
                    s1 = min(max(s1, float(in_win[-1]["end"]) + 0.1), s0 + span + MAX_OVERRUN, dur)
                    in_win = [w for w in in_win if float(w["end"]) <= s1 + 1e-6]
            if allowed is not None and _inside(allowed.get(cid, []), s0, s1) < 0.8:
                continue
            text = " ".join(w["word"] for w in in_win)
            lo, hi = int(s0 / energy_window), max(int(s0 / energy_window) + 1, int(s1 / energy_window))
            chunk = e[lo:hi]
            en = (sum(chunk) / len(chunk) / peak) if chunk else 0.0
            sc, why = score_window(text, en, keywords=keywords, fillers=fillers,
                                   first_word=in_win[0]["word"] if in_win else None,
                                   sentence_start=round(s0, 3) in seg_starts)
            hooks.append(Hook(cid, round(s0, 3), round(s1, 3), sc, text, why))
    hooks.sort(key=lambda h: (-h.score, h.clip_id, h.start))
    # de-duplicate overlapping windows in the same clip, keep the best
    picked: list[Hook] = []
    for h in hooks:
        if any(p.clip_id == h.clip_id and h.start < p.end and p.start < h.end for p in picked):
            continue
        picked.append(h)
        if len(picked) >= top:
            break
    return picked
