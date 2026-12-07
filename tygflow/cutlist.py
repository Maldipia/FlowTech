"""Silence, filler and retake removal, then the ordered cut list.

All times are seconds in the clip's own timeline. Frames are only computed in
resolve_bridge, so this module stays pure and easy to test.
"""

from __future__ import annotations

import difflib
import re
from dataclasses import asdict, dataclass

from .transcribe import Transcript

Range = tuple[float, float]
_TOKEN = re.compile(r"[^\w]+", re.UNICODE)
EPS = 1e-6


@dataclass
class Segment:
    clip_id: str
    src_in: float
    src_out: float
    rec_in: float = 0.0
    role: str = "body"          # hook | body | endcard
    speed: float = 1.0          # 0.5 = half-speed slow motion (timeline length = source / speed)

    @property
    def length(self) -> float:
        return (self.src_out - self.src_in) / self.speed

    @property
    def rec_out(self) -> float:
        return self.rec_in + self.length

    def to_dict(self) -> dict:
        d = asdict(self)
        d.update(rec_out=round(self.rec_out, 3), length=round(self.length, 3))
        for k in ("src_in", "src_out", "rec_in"):
            d[k] = round(d[k], 3)
        return d


# ---------------------------------------------------------------- ranges

def merge(ranges: list[Range]) -> list[Range]:
    out: list[Range] = []
    for a, b in sorted(r for r in ranges if r[1] > r[0]):
        if out and a <= out[-1][1] + EPS:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def subtract(base: list[Range], cut: list[Range]) -> list[Range]:
    result: list[Range] = []
    cut = merge(cut)
    for a, b in base:
        cur = a
        for c, d in cut:
            if d <= cur or c >= b:
                continue
            if c > cur:
                result.append((cur, c))
            cur = max(cur, d)
        if cur < b:
            result.append((cur, b))
    return result


def norm_word(w: str) -> str:
    return _TOKEN.sub("", w.lower())


def filler_ranges(t: Transcript, fillers: list[str]) -> list[Range]:
    fs = {norm_word(f) for f in fillers}
    return [(float(w["start"]), float(w["end"]))
            for s in t.get("segments", []) for w in (s.get("words") or [])
            if norm_word(w["word"]) in fs]


def retake_ranges(t: Transcript, threshold: float = 0.75) -> list[Range]:
    """A segment that is (mostly) repeated by the next one is a retake: drop
    the earlier take and keep the last, which is usually the good one."""
    segs = t.get("segments", [])
    out: list[Range] = []
    for cur, nxt in zip(segs, segs[1:]):
        a = [norm_word(x) for x in cur["text"].split() if norm_word(x)]
        b = [norm_word(x) for x in nxt["text"].split() if norm_word(x)]
        if len(a) < 2 or not b:
            continue
        ratio = difflib.SequenceMatcher(None, a, b[: len(a)]).ratio()
        if ratio >= threshold:
            out.append((float(cur["start"]), float(nxt["start"])))
    return out


def keep_ranges(duration: float, *, silences: list[Range], fillers: list[Range] = (),
                retakes: list[Range] = (), pad: float = 0.12, min_segment: float = 0.5) -> list[Range]:
    cuts: list[Range] = []
    for s, e in silences:
        e = min(e, duration)
        a = s + pad if s > EPS else 0.0          # no pad needed at the very start
        b = e - pad if e < duration - EPS else duration
        if b - a > EPS:
            cuts.append((a, b))
    cuts += list(fillers) + list(retakes)
    keeps = subtract([(0.0, duration)], cuts)
    return [(round(a, 3), round(b, 3)) for a, b in keeps if b - a >= min_segment - EPS]


# ------------------------------------------------------------- the edit

def chunk(ranges: list[Range], max_len: float | None, min_len: float) -> list[Range]:
    if not max_len:
        return list(ranges)
    out: list[Range] = []
    for a, b in ranges:
        cur = a
        while b - cur > max_len + EPS:
            out.append((cur, cur + max_len))
            cur += max_len
        if b - cur >= min_len - EPS:
            out.append((cur, b))
    return out


def build_edit(clip_order: list[str], keeps: dict[str, list[Range]], *, target: float,
               end_card: float = 0.0, hook: tuple[str, float, float] | None = None,
               max_segment: float | None = None, min_segment: float = 0.5) -> tuple[list[Segment], list[str]]:
    """Return (segments, warnings). Hook first, then body in clip order, each
    clip getting a share of the time proportional to its usable footage."""
    warnings: list[str] = []
    keeps = {cid: list(r) for cid, r in keeps.items()}
    segments: list[Segment] = []
    budget = target - end_card
    if hook:
        cid, a, b = hook
        b = min(b, a + budget)
        segments.append(Segment(cid, a, b, role="hook"))
        # drop leftovers shorter than 1 s around the hook: they would replay
        # a half-sentence of the hook moment
        keeps[cid] = [r for r in subtract(keeps.get(cid, []), [(a, b)])
                      if r[1] - r[0] >= max(min_segment, 1.0) - EPS or (r[1] < a - EPS and r[1] < a - 0.5)
                      or r[0] > b + 0.5]
        budget -= b - a

    pools = {cid: chunk(keeps.get(cid, []), max_segment, min_segment) for cid in clip_order}
    usable = {cid: sum(b - a for a, b in pools[cid]) for cid in clip_order}
    total_usable = sum(usable.values())
    if total_usable < budget - EPS:
        warnings.append(f"only {total_usable + (target - end_card - budget):.1f}s of usable footage "
                        f"for a {target:.0f}s edit — the reel will run short")
    share = {cid: (budget * usable[cid] / total_usable if total_usable else 0.0) for cid in clip_order}

    remaining = max(budget, 0.0)
    for cid in clip_order:
        allot = min(share[cid], remaining)
        for a, b in pools[cid]:
            if allot < min_segment - EPS or remaining < min_segment - EPS:
                break
            take = min(b - a, allot, remaining)
            if take < min_segment - EPS:
                break
            segments.append(Segment(cid, a, a + take))
            allot -= take
            remaining -= take
    # rounding leftovers: top up from any pool with room
    if remaining >= min_segment:
        used = {(s.clip_id, round(s.src_in, 3)) for s in segments}
        for cid in clip_order:
            for a, b in pools[cid]:
                if remaining < min_segment - EPS:
                    break
                if (cid, round(a, 3)) in used:
                    continue
                take = min(b - a, remaining)
                if take >= min_segment - EPS:
                    segments.append(Segment(cid, a, a + take))
                    remaining -= take

    # keep body in source order per clip (natural continuity), hook stays first
    head = [s for s in segments if s.role == "hook"]
    body = sorted((s for s in segments if s.role != "hook"),
                  key=lambda s: (clip_order.index(s.clip_id), s.src_in))
    rec = 0.0
    out = []
    for s in head + body:
        s.rec_in = round(rec, 3)
        rec += s.length
        out.append(s)
    return out, warnings


def snap_to_beats(segments: list[Segment], beat: float, durations: dict[str, float]) -> list[Segment]:
    """Make every shot a whole number of beats so cuts land on the music's beat.
    Rounds against the running error so the total length stays where it was;
    never runs past the clip or into another shot from the same clip."""
    if not beat or beat <= 0:
        return segments
    limits: dict[int, float] = {}
    for i, s in enumerate(segments):
        nxt = [o.src_in for o in segments if o.clip_id == s.clip_id and o.src_in >= s.src_out - EPS and o is not s]
        limits[i] = min([durations.get(s.clip_id, s.src_out)] + nxt)
    out: list[Segment] = []
    want = done = 0.0
    for i, s in enumerate(segments):
        want += s.length
        n = max(1, round((want - done) / beat))
        while n > 0 and s.src_in + n * beat > limits[i] + EPS:
            n -= 1
        if n == 0:
            continue
        out.append(Segment(s.clip_id, s.src_in, min(round(s.src_in + n * beat, 3), limits[i]), role=s.role))
        done += n * beat
    rec = 0.0
    for s in out:
        s.rec_in = round(rec, 3)
        rec += s.length
    return out


def _repack(segments: list[Segment]) -> list[Segment]:
    rec = 0.0
    for s in segments:
        s.rec_in = round(rec, 3)
        rec += s.length
    return segments


def hold_shots(segments: list[Segment], *, first: float = 0.0, last: float = 0.0,
               cap: float = 1.6) -> list[Segment]:
    """Let the opening shot breathe and the closing hero shot stay on screen:
    merge back-to-back shots cut from one continuous stretch of the same clip
    until the shot lasts `first` / `last` seconds (never longer than cap x).
    Only joins footage that was already in the edit, so the length is unchanged."""
    segs = [Segment(s.clip_id, s.src_in, s.src_out, role=s.role, speed=s.speed) for s in segments]

    def joinable(a: Segment, b: Segment, limit: float) -> bool:
        return (a.clip_id == b.clip_id and abs(a.src_out - b.src_in) < 1e-3 and a.speed == b.speed == 1.0
                and a.length + b.length <= limit + EPS)

    if first > 0 and segs and segs[0].role != "hook":
        while len(segs) > 1 and segs[0].length < first - EPS and joinable(segs[0], segs[1], first * cap):
            segs[0].src_out = segs.pop(1).src_out
    if last > 0 and len(segs) > 1:
        while len(segs) > 2 and segs[-1].length < last - EPS and joinable(segs[-2], segs[-1], last * cap):
            prev = segs.pop(-2)
            segs[-1].src_in = prev.src_in
    return _repack(segs)


STORY = (("hook", 0.15), ("reveal", 0.35), ("desire", 0.70), ("proof", 0.90), ("cta", 1.01))


def story_beat(t: float, total: float) -> str:
    """Hook 0-15% / Reveal 15-35% / Desire 35-70% / Proof 70-90% / CTA 90-100%
    (the 20 s template: 0-3 / 3-7 / 7-14 / 14-18 / 18-20)."""
    f = t / total if total else 0.0
    return next(name for name, edge in STORY if f < edge)


def apply_slowmo(segments: list[Segment], *, fast_clips: set[str], total: float,
                 speed: float = 0.5, max_shots: int = 1) -> list[Segment]:
    """Turn the best 'desire' shot into real slow motion. Only clips filmed at
    50 fps+ and without speech qualify: slowing 30 fps footage looks choppy."""
    segs = [Segment(s.clip_id, s.src_in, s.src_out, s.rec_in, s.role, s.speed) for s in segments]
    def beat_of(s: Segment) -> str:
        return story_beat(s.rec_in + s.length / 2, total)
    # the 'desire' part of the story first; else any middle shot (never the hook or the closing shot)
    pool = [s for i, s in enumerate(segs) if s.clip_id in fast_clips and s.role != "hook"
            and 0 < i < len(segs) - 1 and s.length >= 0.9]
    picks = sorted(pool, key=lambda s: (beat_of(s) != "desire", -s.length))[:max_shots]
    for s in picks:
        keep = s.length
        s.speed = speed
        s.src_out = round(s.src_in + keep * speed, 3)
    return _repack(segs)


def check(segments: list[Segment], durations: dict[str, float]) -> list[str]:
    """Return a list of problems (empty = valid)."""
    problems: list[str] = []
    rec = 0.0
    for s in segments:
        if s.length <= 0:
            problems.append(f"empty segment {s}")
        if s.src_in < -EPS or s.src_out > durations.get(s.clip_id, 0) + EPS:
            problems.append(f"segment outside clip bounds: {s}")
        if abs(s.rec_in - rec) > 0.01:
            problems.append(f"gap/overlap on the timeline at {rec:.3f}s: {s}")
        rec = s.rec_in + s.length
    by_clip: dict[str, list[Segment]] = {}
    for s in segments:
        by_clip.setdefault(s.clip_id, []).append(s)
    for cid, segs in by_clip.items():
        segs = sorted(segs, key=lambda x: x.src_in)
        for x, y in zip(segs, segs[1:]):
            if y.src_in < x.src_out - EPS:
                problems.append(f"source overlap in {cid}: {x.src_in}-{x.src_out} and {y.src_in}-{y.src_out}")
    return problems
