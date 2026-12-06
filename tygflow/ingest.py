"""Scan a clip folder and read metadata with ffprobe."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path

from . import media
from .errors import FlowError

VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".mkv", ".avi", ".mts", ".mxf"}


@dataclass
class Clip:
    id: str
    path: str
    duration: float
    fps: float
    width: int          # display width (rotation applied)
    height: int         # display height (rotation applied)
    has_audio: bool
    rotation: int = 0

    def to_dict(self) -> dict:
        return asdict(self)


def scan(folder: Path) -> list[Clip]:
    files = sorted(p for p in folder.iterdir()
                   if p.is_file() and p.suffix.lower() in VIDEO_EXTS and not p.name.startswith("."))
    if not files:
        raise FlowError("ingest", f"no video clips in {folder}",
                        hint=f"supported: {', '.join(sorted(VIDEO_EXTS))}")
    return [probe(p, i + 1) for i, p in enumerate(files)]


def probe(path: Path, index: int) -> Clip:
    try:
        info = media.ffprobe(path)
    except FlowError as exc:
        raise FlowError("ingest", f"{path.name} is unreadable or corrupt ({exc.message})",
                        hint="re-export or remove that clip") from exc
    return clip_from_probe(path, index, info)


def clip_from_probe(path: Path, index: int, info: dict) -> Clip:
    streams = info.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"
                  and not (s.get("disposition") or {}).get("attached_pic")), None)
    if video is None:
        raise FlowError("ingest", f"{path.name} has no video stream", hint="remove that file")
    has_audio = any(s.get("codec_type") == "audio" for s in streams)
    duration = float((info.get("format") or {}).get("duration") or video.get("duration") or 0)
    if duration <= 0:
        raise FlowError("ingest", f"{path.name} has no duration (corrupt?)", hint="re-export or remove it")
    fps = media.parse_rate(video.get("avg_frame_rate")) or media.parse_rate(video.get("r_frame_rate"))
    if fps <= 0:
        raise FlowError("ingest", f"{path.name} has no frame rate")
    rotation = _rotation(video)
    w, h = int(video.get("width") or 0), int(video.get("height") or 0)
    if rotation in (90, 270):
        w, h = h, w
    return Clip(id=f"c{index:02d}", path=str(path.resolve()), duration=round(duration, 3),
                fps=round(fps, 3), width=w, height=h, has_audio=has_audio, rotation=rotation)


def _rotation(video: dict) -> int:
    rot = (video.get("tags") or {}).get("rotate")
    for sd in video.get("side_data_list") or []:
        if "rotation" in sd:
            rot = sd["rotation"]
    try:
        return int(float(rot)) % 360 if rot is not None else 0
    except (TypeError, ValueError):
        return 0
