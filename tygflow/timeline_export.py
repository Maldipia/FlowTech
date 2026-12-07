"""Export the edit as a timeline the FREE DaVinci Resolve can open by hand.

The free Resolve can't be driven by script, but it imports timelines:
  File > Import > Timeline… > timeline.fcpxml   (cuts, slow motion, story markers, music)
  timeline.edl                                   (plain cut list, video only, as a backup)
  captions .srt                                  (File > Import > Subtitle, then drag onto the timeline)

Clips are referenced at their original paths, so open it on the same Mac.
Flow's look, transitions and sound design are NOT in the timeline: they come
from the free engine. In Resolve you finish colour, transitions and sound
yourself, with Flow's cut as the starting point.
"""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path
from typing import Any
from urllib.parse import quote
from xml.sax.saxutils import escape, quoteattr

FCPXML_VERSION = "1.10"     # read by Resolve 18.6+ (Resolve 21 also reads Final Cut Pro 12 files)


def _t(seconds: float, fps: int) -> str:
    """Seconds → rational FCPXML time on the timeline frame grid, e.g. '45/30s'."""
    f = Fraction(round(seconds * fps), fps)
    return f"{f.numerator}/{f.denominator}s" if f.denominator != 1 else f"{f.numerator}s"


def _uri(path: str) -> str:
    return "file://" + quote(str(Path(path).resolve()))


def fcpxml(plan: dict[str, Any], music_path: str | None = None) -> str:
    fr = plan["frame"]
    fps, w, h = int(fr["fps"]), fr["width"], fr["height"]
    clips = {c["id"]: c for c in plan["clips"]}
    body = [t for t in plan["timeline"] if t["role"] != "endcard"]
    total = sum(t["length"] for t in body)
    res = [f'<format id="r0" name="FFVideoFormatRateUndefined" frameDuration="1/{fps}s" width="{w}" height="{h}"/>']
    ids = {}
    for i, c in enumerate(plan["clips"], 1):
        ids[c["id"]] = f"a{i}"
        cfps = max(int(round(float(c.get("fps") or fps))), 1)
        res.append(f'<format id="f{i}" frameDuration="1/{cfps}s" width="{c.get("width") or w}" height="{c.get("height") or h}"/>')
        res.append(f'<asset id="a{i}" name={quoteattr(Path(c["path"]).name)} start="0s" '
                   f'duration="{_t(c["duration"], fps)}" hasVideo="1" format="f{i}" '
                   f'hasAudio="{1 if c.get("has_audio", True) else 0}" audioSources="1" audioChannels="2" '
                   f'audioRate="48000"><media-rep kind="original-media" src={quoteattr(_uri(c["path"]))}/></asset>')
    if music_path:
        res.append(f'<asset id="m1" name={quoteattr(Path(music_path).name)} start="0s" duration="{_t(total, fps)}" '
                   f'hasAudio="1" audioSources="1" audioChannels="2" audioRate="48000">'
                   f'<media-rep kind="original-media" src={quoteattr(_uri(music_path))}/></asset>')
    spine = []
    prev_story = None
    for k, t in enumerate(body):
        c = clips[t["clip_id"]]
        speed = float(t.get("speed") or 1.0)
        src_len = t["src_out"] - t["src_in"]
        inner = []
        if speed != 1.0:   # slow motion: timeline length = source / speed
            inner.append(f'<timeMap><timept time="0s" value="0s" interp="linear"/>'
                         f'<timept time="{_t(t["length"], fps)}" value="{_t(src_len, fps)}" interp="linear"/></timeMap>')
        story = t.get("story")
        if story and story != prev_story:
            inner.append(f'<marker start="{_t(t["src_in"], fps)}" duration="1/{fps}s" value={quoteattr(story.upper())}/>')
        prev_story = story
        if k == 0 and music_path:
            inner.append(f'<asset-clip ref="m1" lane="-1" offset="{_t(t["src_in"], fps)}" name="Music" '
                         f'start="0s" duration="{_t(total, fps)}" audioRole="music"/>')
        spine.append(f'<asset-clip ref="{ids[t["clip_id"]]}" offset="{_t(t["rec_in"], fps)}" '
                     f'name={quoteattr(Path(c["path"]).stem)} start="{_t(t["src_in"], fps)}" '
                     f'duration="{_t(t["length"], fps)}" tcFormat="NDF">' + "".join(inner) + "</asset-clip>")
    name = escape(plan.get("run_id", "TYG Flow"))
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE fcpxml>\n'
            f'<fcpxml version="{FCPXML_VERSION}">\n<resources>\n' + "\n".join(res) + "\n</resources>\n"
            f'<library><event name="TYG Flow"><project name="{name}">'
            f'<sequence format="r0" duration="{_t(total, fps)}" tcStart="0s" tcFormat="NDF" audioLayout="stereo" '
            f'audioRate="48k"><spine>\n' + "\n".join(spine) + "\n</spine></sequence></project></event></library>\n"
            "</fcpxml>\n")


def _tc(seconds: float, fps: int) -> str:
    f = int(round(seconds * fps))
    return f"{f // (3600 * fps):02d}:{f // (60 * fps) % 60:02d}:{f // fps % 60:02d}:{f % fps:02d}"


def edl(plan: dict[str, Any]) -> str:
    fps = int(plan["frame"]["fps"])
    clips = {c["id"]: c for c in plan["clips"]}
    out = [f"TITLE: {plan.get('run_id', 'TYG Flow')}", "FCM: NON-DROP FRAME", ""]
    n = 0
    for t in plan["timeline"]:
        if t["role"] == "endcard":
            continue
        n += 1
        c = clips[t["clip_id"]]
        reel = Path(c["path"]).stem[:8].upper().replace(" ", "_") or "AX"
        out.append(f"{n:03d}  {reel:<8} V     C        {_tc(t['src_in'], fps)} {_tc(t['src_out'], fps)} "
                   f"{_tc(t['rec_in'], fps)} {_tc(t['rec_out'], fps)}")
        if float(t.get("speed") or 1.0) != 1.0:
            out.append(f"M2   {reel:<8}       {float(t['speed']) * fps:05.1f}                {_tc(t['src_in'], fps)}")
        out.append(f"* FROM CLIP NAME: {Path(c['path']).name}")
        if t.get("story"):
            out.append(f"* STORY: {t['story'].upper()}")
        out.append("")
    return "\n".join(out)


def export(plan: dict[str, Any], out_dir: Path, *, music_path: str | None = None) -> dict[str, str]:
    out_dir.mkdir(parents=True, exist_ok=True)
    fx = out_dir / "timeline.fcpxml"
    fx.write_text(fcpxml(plan, music_path), encoding="utf-8")
    ed = out_dir / "timeline.edl"
    ed.write_text(edl(plan), encoding="utf-8")
    files = {"fcpxml": str(fx), "edl": str(ed)}
    srt = (plan.get("captions") or {}).get("srt")
    if srt and Path(srt).exists():
        files["srt"] = srt
    return files
