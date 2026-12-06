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

AUDIO_RATE = 48000


def _gains(cdl: dict[str, str]) -> tuple[float, float, float]:
    r, g, b = (float(x) for x in cdl["Slope"].split())
    return r, g, b


def video_chain(idx: int, plan: dict[str, Any], clip_id: str | None, lut_name: str | None) -> str:
    f = plan["frame"]
    w, h, fps = f["width"], f["height"], f["fps"]
    parts = []
    g = plan["grade"]
    if clip_id is not None:            # footage, not the end card
        if g["mode"] == "natural":
            r, gg, b = _gains(g["cdl"][clip_id])
            parts.append(f"colorchannelmixer=rr={r}:gg={gg}:bb={b}")
        elif g["mode"] == "brand" and lut_name:
            parts.append(f"lut3d=file={lut_name}")
    parts += [f"scale={w}:{h}:force_original_aspect_ratio=increase", f"crop={w}:{h}",
              f"fps={fps}", "setsar=1", "format=yuv420p"]
    return f"[{idx}:v]" + ",".join(parts) + f"[v{idx}]"


def build_cmd(plan: dict[str, Any], endcard_path: Path | None, out: Path,
              lut_name: str | None = None) -> list[str]:
    clips = {c["id"]: c for c in plan["clips"]}
    cmd = ["ffmpeg", "-y", "-hide_banner", "-v", "error"]
    chains, labels, n = [], [], 0
    for seg in plan["timeline"]:
        if seg["role"] == "endcard":
            continue
        c = clips[seg["clip_id"]]
        length = seg["src_out"] - seg["src_in"]
        cmd += ["-ss", f"{seg['src_in']:.3f}", "-t", f"{length:.3f}", "-i", c["path"]]
        v = n
        n += 1
        chains.append(video_chain(v, plan, seg["clip_id"], lut_name))
        if c.get("has_audio", True):
            a = f"[{v}:a]"
        else:
            cmd += ["-f", "lavfi", "-t", f"{length:.3f}", "-i", f"anullsrc=r={AUDIO_RATE}:cl=stereo"]
            a = f"[{n}:a]"
            n += 1
        chains.append(f"{a}aresample={AUDIO_RATE},aformat=channel_layouts=stereo,"
                      f"atrim=0:{length:.3f},apad=whole_dur={length:.3f}[a{v}]")
        labels.append(f"[v{v}][a{v}]")
    if endcard_path is not None:
        secs = float(plan["end_card"]["seconds"])
        cmd += ["-t", f"{secs:.3f}", "-i", str(endcard_path)]
        v = n
        n += 1
        chains.append(video_chain(v, plan, None, None))
        chains.append(f"[{v}:a]aresample={AUDIO_RATE},aformat=channel_layouts=stereo,"
                      f"apad=whole_dur={secs:.3f},atrim=0:{secs:.3f}[a{v}]")
        labels.append(f"[v{v}][a{v}]")
    graph = ";".join(chains) + ";" + "".join(labels) + f"concat=n={len(labels)}:v=1:a=1[vout][aout]"
    cmd += ["-filter_complex", graph, "-map", "[vout]", "-map", "[aout]",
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
