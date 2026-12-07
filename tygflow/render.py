"""After Resolve renders: burn in the styled captions, then verify the file."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from . import media
from .errors import FlowError


def burn_captions(src: Path, ass: Path, dst: Path) -> Path:
    # run from the captions folder so the ass filter gets a bare filename
    # (avoids Windows drive-letter escaping problems in filter args)
    cmd = ["ffmpeg", "-y", "-hide_banner", "-v", "error", "-i", str(src.resolve()),
           "-vf", f"ass={ass.name}", "-c:v", "libx264", "-crf", "18", "-preset", "medium",
           "-pix_fmt", "yuv420p", "-c:a", "copy", "-movflags", "+faststart", str(dst.resolve())]
    import subprocess
    proc = subprocess.run(media.fix(cmd), capture_output=True, cwd=str(ass.parent), timeout=1800)
    if proc.returncode != 0:
        raise FlowError("captions_burn", proc.stderr.decode("utf-8", "replace").strip()[-300:])
    return dst


def verify(path: Path, *, width: int, height: int, fps: float, target: float,
           tolerance: float = 0.10, probe=media.ffprobe) -> dict[str, Any]:
    """ffprobe the output: frame size, fps and duration in range."""
    if not path.exists():
        raise FlowError("verify", f"render not found at {path}")
    info = probe(path)
    v = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), None)
    if v is None:
        raise FlowError("verify", "render has no video stream")
    got = {"width": int(v["width"]), "height": int(v["height"]),
           "fps": round(media.parse_rate(v.get("avg_frame_rate") or v.get("r_frame_rate")), 3),
           "duration": round(float(info["format"]["duration"]), 3),
           "has_audio": any(s.get("codec_type") == "audio" for s in info.get("streams", []))}
    problems = []
    if (got["width"], got["height"]) != (width, height):
        problems.append(f"frame {got['width']}x{got['height']}, expected {width}x{height}")
    if abs(got["fps"] - fps) > 0.05:
        problems.append(f"fps {got['fps']}, expected {fps}")
    if abs(got["duration"] - target) > target * tolerance:
        problems.append(f"duration {got['duration']}s, expected {target}s ±{int(tolerance * 100)}%")
    got["problems"] = problems
    got["ok"] = not problems
    if problems:
        raise FlowError("verify", "; ".join(problems))
    return got
