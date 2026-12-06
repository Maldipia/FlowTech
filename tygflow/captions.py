"""On-screen captions: transcript words → output-timeline cues → SRT + styled ASS.

Positions are computed from the platform safe zones, so captions never sit
under the app's bottom caption area or right-side buttons.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .cutlist import Segment
from .transcribe import Transcript


@dataclass
class Cue:
    start: float
    end: float
    text: str


def map_words(segments: list[Segment], transcripts: dict[str, Transcript]) -> list[dict[str, Any]]:
    """Words that survive the cut, re-timed onto the output timeline."""
    out = []
    for seg in segments:
        if seg.role == "endcard":
            continue
        t = transcripts.get(seg.clip_id) or {}
        for s in t.get("segments", []):
            for w in s.get("words") or []:
                ws, we = float(w["start"]), float(w["end"])
                mid = (ws + we) / 2
                if seg.src_in <= mid < seg.src_out:
                    out.append({"word": w["word"].strip(),
                                "start": seg.rec_in + max(ws, seg.src_in) - seg.src_in,
                                "end": seg.rec_in + min(we, seg.src_out) - seg.src_in})
    out.sort(key=lambda w: w["start"])
    return out


def build_cues(words: list[dict[str, Any]], *, max_chars: int = 24, max_seconds: float = 2.5,
               gap: float = 0.6) -> list[Cue]:
    cues: list[Cue] = []
    cur: list[dict[str, Any]] = []

    def flush():
        if cur:
            cues.append(Cue(cur[0]["start"], cur[-1]["end"], " ".join(w["word"] for w in cur)))
            cur.clear()

    for w in words:
        if not w["word"]:
            continue
        if cur:
            text_len = len(" ".join(x["word"] for x in cur)) + 1 + len(w["word"])
            if (text_len > max_chars or w["end"] - cur[0]["start"] > max_seconds
                    or w["start"] - cur[-1]["end"] > gap):
                flush()
        cur.append(w)
    flush()
    # no overlaps, minimum readable duration
    for a, b in zip(cues, cues[1:]):
        a.end = min(max(a.end, a.start + 0.4), b.start)
    if cues:
        cues[-1].end = max(cues[-1].end, cues[-1].start + 0.4)
    return cues


def _ts_srt(t: float) -> str:
    ms = int(round(t * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _ts_ass(t: float) -> str:
    cs = int(round(t * 100))
    h, cs = divmod(cs, 360_000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h:d}:{m:02d}:{s:02d}.{cs:02d}"


def to_srt(cues: list[Cue]) -> str:
    return "".join(f"{i}\n{_ts_srt(c.start)} --> {_ts_srt(c.end)}\n{c.text}\n\n"
                   for i, c in enumerate(cues, 1))


def ass_color(hex_rgb: str, alpha: int = 0) -> str:
    h = hex_rgb.lstrip("#")
    r, g, b = h[0:2], h[2:4], h[4:6]
    return f"&H{alpha:02X}{b}{g}{r}".upper()


def safe_margins(platform_rules: dict[str, dict], platforms: list[str]) -> dict[str, int]:
    """Union (max) of the safe zones of every platform this render targets."""
    m = {"top": 0, "bottom": 0, "left": 0, "right": 0}
    for p in platforms:
        sz = platform_rules[p]["safe_zone"]
        for k in m:
            m[k] = max(m[k], int(sz[k]))
    return m


def caption_layout(style: dict[str, Any], width: int, height: int, margins: dict[str, int],
                   lines: int = 2) -> dict[str, int]:
    """Where the caption block sits: ASS alignment + margins and its box."""
    size = int(style["size"])
    block_h = int(size * 1.25 * lines)
    pad = 40
    ml, mr = margins["left"] + pad, margins["right"] + pad
    pos = style.get("position", "lower_third")
    if pos == "center":
        align, mv = 5, 0
        top = (height - block_h) // 2
    elif pos == "upper_third":
        align, mv = 8, max(margins["top"] + pad, int(height * 0.18))
        top = mv
    else:  # lower_third
        align, mv = 2, max(margins["bottom"] + pad, int(height * 0.25))
        top = height - mv - block_h
    return {"alignment": align, "margin_l": ml, "margin_r": mr, "margin_v": mv,
            "box_top": top, "box_bottom": top + block_h, "box_left": ml, "box_right": width - mr}


def violates_safe_zone(box: dict[str, int], width: int, height: int, sz: dict[str, int]) -> list[str]:
    problems = []
    if box["box_bottom"] > height - sz["bottom"]:
        problems.append("bottom")
    if box["box_top"] < sz["top"]:
        problems.append("top")
    if box["box_left"] < sz["left"]:
        problems.append("left")
    if box["box_right"] > width - sz["right"]:
        problems.append("right")
    return problems


def to_ass(cues: list[Cue], style: dict[str, Any], width: int, height: int, layout: dict[str, int]) -> str:
    bold = -1 if style.get("bold", True) else 0
    head = (
        "[Script Info]\nScriptType: v4.00+\nWrapStyle: 0\nScaledBorderAndShadow: yes\n"
        f"PlayResX: {width}\nPlayResY: {height}\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Flow,{style['font']},{int(style['size'])},{ass_color(style['color'])},"
        f"{ass_color(style['color'])},{ass_color(style.get('outline_color', '#000000'))},&H80000000,"
        f"{bold},0,0,0,100,100,0,0,1,{int(style.get('outline', 4))},0,"
        f"{layout['alignment']},{layout['margin_l']},{layout['margin_r']},{layout['margin_v']},1\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    body = "".join(f"Dialogue: 0,{_ts_ass(c.start)},{_ts_ass(c.end)},Flow,,0,0,0,,"
                   f"{c.text.replace(chr(10), ' ').replace('{', '(').replace('}', ')')}\n" for c in cues)
    return head + body


def write(cues: list[Cue], out_dir: Path, style: dict[str, Any], width: int, height: int,
          layout: dict[str, int]) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    srt, ass = out_dir / "captions.srt", out_dir / "captions.ass"
    srt.write_text(to_srt(cues), encoding="utf-8")
    ass.write_text(to_ass(cues, style, width, height, layout), encoding="utf-8")
    return srt, ass
