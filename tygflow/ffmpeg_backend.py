"""Free render engine: executes plan.json with one ffmpeg pass, no editor app.

Same interface as ResolveBridge (`build(plan, endcard_path)`), so the pipeline
can use either. Per segment: accurate trim → grade (natural CDL as channel
gains, or the brand .cube via lut3d) → fill-and-centre-crop to the frame →
constant fps; then everything (end card last) is concatenated and encoded
once. Captions are burned in afterwards by render.burn_captions, as with
Resolve.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

from . import media
from .errors import FlowError
from .looks import FILM_LOOK, FILM_TEXTURE, adjust_filter, look_filter

AUDIO_RATE = 48000


def _gains(cdl: dict[str, str]) -> tuple[float, float, float]:
    r, g, b = (float(x) for x in cdl["Slope"].split())
    return r, g, b



LETTERBOX = 0.09            # each bar = 9% of the frame height
PUSH_IN = 0.06              # push-in travel: 6% over the shot, eased in and out
XFADE = {"crossfade": "fade", "whip": "smoothleft", "slide": "smoothup", "zoom": "zoomin"}


def video_chain(idx: int, plan: dict[str, Any], clip_id: str | None, lut_name: str | None,
                out_label: str | None = None, *, frames: int | None = None, speed: float = 1.0,
                shot: int = 0) -> str:
    f = plan["frame"]
    w, h, fps = f["width"], f["height"], f["fps"]
    parts = []
    g = plan["grade"]
    style = plan.get("style") or {}
    look = plan.get("look") or {}
    extra = ""                         # extra graph statements (soft glow needs its own labels)
    lab = out_label or f"v{idx}"
    if clip_id is not None:            # footage, not the end card
        if look.get("stabilize"):      # steady handheld shake before anything is cropped
            parts.append("deshake=rx=32:ry=32:edge=mirror")
        if speed != 1.0:               # real slow motion from high-frame-rate footage
            parts.append(f"setpts=PTS/{speed}")
        if g["mode"] in ("natural", "look", "cinematic"):
            r, gg, b = _gains(g["cdl"][clip_id])
            parts.append(f"colorchannelmixer=rr={r}:gg={gg}:bb={b}")
        elif g["mode"] == "brand" and lut_name:
            parts.append(f"lut3d=file={lut_name}")
    push = clip_id is not None and style.get("push_in")
    if push:                           # render the move at 2x so the push-in glides (no pixel stepping)
        parts += [f"scale={w * 2}:{h * 2}:force_original_aspect_ratio=increase", f"crop={w * 2}:{h * 2}",
                  f"fps={fps}", "setsar=1"]
        n = max(int(frames or fps * 3), 2)
        amt = float(style.get("zoom") or PUSH_IN)
        ease = f"(1-cos(PI*min(on/{n - 1},1)))/2"           # ease-in-out, not a linear crawl
        every = int(style.get("push_out_every") or 0)
        z = f"1+{amt}*(1-{ease})" if every and shot % every == every - 1 else f"1+{amt}*{ease}"
        x = "iw/2-(iw/zoom/2)"
        if style.get("drift"):                              # slow sideways drift, alternating direction
            x = f"(iw-iw/zoom)*{ease}" if shot % 2 == 0 else f"(iw-iw/zoom)*(1-{ease})"
        parts.append(f"zoompan=z='{z}':x='{x}':y='ih/2-(ih/zoom/2)':d=1:s={w}x{h}:fps={fps}")
    else:
        parts += [f"scale={w}:{h}:force_original_aspect_ratio=increase", f"crop={w}:{h}",
                  f"fps={fps}", "setsar=1"]
    if clip_id is not None:
        lf = look_filter(look.get("name"))
        if g["mode"] in ("look", "cinematic") and lf:
            parts.append(lf)
        if g["mode"] == "cinematic":
            parts.append(FILM_TEXTURE if lf else FILM_LOOK)
        af = adjust_filter(look.get("adjust"), protect=look.get("protect_colors", True))
        if af:
            parts.append(af)
        if look.get("letterbox"):
            bar = int(h * LETTERBOX)
            parts.append(f"drawbox=x=0:y=0:w=iw:h={bar}:color=black:t=fill,"
                         f"drawbox=x=0:y=ih-{bar}:w=iw:h={bar}:color=black:t=fill")
        if style.get("soft_look"):     # aesthetic: lifted blacks + light glow
            parts.append("eq=contrast=0.93:saturation=0.93:brightness=0.02")
            parts.append(f"split[{lab}sa][{lab}sb]")
            extra = (f";[{lab}sb]gblur=sigma=12[{lab}sg];[{lab}sa][{lab}sg]blend=all_mode=screen:all_opacity=0.18,"
                     f"format=yuv420p,settb=AVTB[{lab}]")
            return f"[{idx}:v]" + ",".join(parts) + extra
    parts += ["format=yuv420p", "settb=AVTB"]     # same timebase everywhere so dissolves line up
    return f"[{idx}:v]" + ",".join(parts) + f"[{lab}]"


def handles(plan: dict[str, Any]) -> list[float]:
    """Extra source seconds after each shot (timeline seconds), used to dissolve
    into the next one without shortening the timeline. 0 = hard cut. Only every
    Nth cut gets a transition (transition_every), so it never feels busy."""
    style = plan.get("style") or {}
    d = float(style.get("transition_seconds") or 0) if style.get("transition") in XFADE else 0.0
    every = max(int(style.get("transition_every") or 1), 1)
    segs = plan["timeline"]
    if d <= 0:
        return [0.0] * len(segs)
    durs = {c["id"]: float(c["duration"]) for c in plan["clips"]}
    out = []
    for i, seg in enumerate(segs):
        story_cut = style.get("story_only") and i < len(segs) - 1 and \
            seg.get("story") != segs[i + 1].get("story")
        if i == len(segs) - 1 or seg["role"] == "endcard" or \
                ((i + 1) % every if not style.get("story_only") else not story_cut):
            out.append(0.0)
            continue
        speed = float(seg.get("speed") or 1.0)
        spare = (durs.get(seg["clip_id"], 0.0) - seg["src_out"]) / speed
        t = round(min(d, spare, seg["length"] / 2, segs[i + 1]["length"] / 2), 3)
        out.append(t if t >= min(0.2, d) - 1e-9 and t > 0.05 else 0.0)
    return out


def build_cmd(plan: dict[str, Any], endcard_path: Path | None, out: Path,
              lut_name: str | None = None) -> list[str]:
    clips = {c["id"]: c for c in plan["clips"]}
    cmd = ["ffmpeg", "-y", "-hide_banner", "-v", "error"]
    chains, pieces, n = [], [], 0          # pieces: (vlabel, alabel, length incl. tail, tail)
    tails = handles(plan)
    for i, seg in enumerate(plan["timeline"]):
        if seg["role"] == "endcard":
            continue
        c = clips[seg["clip_id"]]
        tail = tails[i]
        speed = float(seg.get("speed") or 1.0)
        src_len = seg["src_out"] - seg["src_in"] + tail * speed
        length = src_len / speed                       # timeline seconds incl. the dissolve tail
        cmd += ["-ss", f"{seg['src_in']:.3f}", "-t", f"{src_len:.3f}", "-i", c["path"]]
        v = n
        n += 1
        chains.append(video_chain(v, plan, seg["clip_id"], lut_name,
                                  frames=int(round(length * plan["frame"]["fps"])), speed=speed, shot=i))
        if c.get("has_audio", True):
            a = f"[{v}:a]"
        else:
            cmd += ["-f", "lavfi", "-t", f"{src_len:.3f}", "-i", f"anullsrc=r={AUDIO_RATE}:cl=stereo"]
            a = f"[{n}:a]"
            n += 1
        slow = f"atempo={speed}," if speed != 1.0 else ""
        chains.append(f"{a}aresample={AUDIO_RATE},aformat=channel_layouts=stereo,{slow}"
                      f"atrim=0:{length:.3f},apad=whole_dur={length:.3f}[a{v}]")
        pieces.append((f"v{v}", f"a{v}", length, tail))
    if endcard_path is not None:
        secs = float(plan["end_card"]["seconds"])
        cmd += ["-t", f"{secs:.3f}", "-i", str(endcard_path)]
        v = n
        n += 1
        chains.append(video_chain(v, plan, None, None))
        chains.append(f"[{v}:a]aresample={AUDIO_RATE},aformat=channel_layouts=stereo,"
                      f"apad=whole_dur={secs:.3f},atrim=0:{secs:.3f}[a{v}]")
        pieces.append((f"v{v}", f"a{v}", secs, 0.0))
    if any(p[3] for p in pieces):
        # dissolve chain: each shot carries `tail` spare seconds that overlap the next shot
        kind = XFADE.get((plan.get("style") or {}).get("transition"), "fade")
        accv, acca, acc_len, prev_tail = pieces[0][0], pieces[0][1], pieces[0][2], pieces[0][3]
        for k, (vl, al, ln, tl) in enumerate(pieces[1:], 1):
            nv, na = f"xv{k}", f"xa{k}"
            if prev_tail > 0:
                off = acc_len - prev_tail
                chains.append(f"[{accv}][{vl}]xfade=transition={kind}:duration={prev_tail:.3f}:offset={off:.3f}[{nv}]")
                chains.append(f"[{acca}][{al}]acrossfade=d={prev_tail:.3f}:c1=tri:c2=tri[{na}]")
                acc_len = off + ln
            else:
                chains.append(f"[{accv}][{acca}][{vl}][{al}]concat=n=2:v=1:a=1[{nv}][{na}]")
                acc_len += ln
            accv, acca, prev_tail = nv, na, tl
        graph = ";".join(chains)
        vout, aout = accv, acca
    else:
        labels = "".join(f"[{p[0]}][{p[1]}]" for p in pieces)
        graph = ";".join(chains) + ";" + labels + f"concat=n={len(pieces)}:v=1:a=1[vout][aout]"
        vout, aout = "vout", "aout"
    cmd += ["-filter_complex", graph, "-map", f"[{vout}]", "-map", f"[{aout}]",
            "-c:v", "libx264", "-crf", "18", "-preset", "medium", "-pix_fmt", "yuv420p",
            "-r", str(plan["frame"]["fps"]), "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart",
            str(out)]
    return cmd


class FFmpegBackend:
    name = "ffmpeg"

    def __init__(self, timeout: int = 3600):
        self.timeout = timeout
        self.log: list[str] = []

    def build(self, plan: dict[str, Any], endcard_path: Path | None) -> dict[str, Any]:
        out = Path(plan["render"]["path"])
        out.parent.mkdir(parents=True, exist_ok=True)
        lut_name = None
        if plan["grade"]["mode"] == "brand":
            src = Path(plan["grade"]["lut"])
            if not src.exists():
                raise FlowError("grade", f"brand LUT missing: {src}", hint="add grade.cube or use --grade natural")
            lut_name = "grade.cube"
            if src.resolve() != (out.parent / lut_name).resolve():
                shutil.copyfile(src, out.parent / lut_name)
        cmd = build_cmd(plan, endcard_path, out, lut_name)
        # run inside the run folder so the LUT is referenced by bare name
        # (no drive-letter / colon escaping inside the filter graph)
        try:
            proc = subprocess.run(media.fix(cmd), capture_output=True, cwd=str(out.parent), timeout=self.timeout)
        except subprocess.TimeoutExpired as exc:
            raise FlowError("render", f"ffmpeg render timed out after {self.timeout}s") from exc
        if proc.returncode != 0 or not out.exists():
            out.unlink(missing_ok=True)          # never leave a half-written file behind
            tail = proc.stderr.decode("utf-8", "replace").strip()[-400:]
            raise FlowError("render", f"ffmpeg render failed: {tail}")
        self.log.append(f"render: {out}")
        return {"project": None, "render_path": str(out), "log": self.log}
