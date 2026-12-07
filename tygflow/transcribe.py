"""Local transcription with faster-whisper (word timestamps, no API cost).

A clip can ship a sidecar `<clip>.transcript.json` in the same shape; it is
used instead of running Whisper (handy for tests and re-runs).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from .errors import FlowError, PrereqError

Transcript = dict[str, Any]   # {"language": str, "segments": [{start,end,text,words:[{start,end,word}]}]}


def sidecar_path(clip_path: Path) -> Path:
    return clip_path.with_name(clip_path.stem + ".transcript.json")


def load_transcript(path: Path) -> Transcript:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise FlowError("transcribe", f"bad transcript file {path.name}: {exc}") from exc
    validate(data, path.name)
    return data


def validate(data: Transcript, name: str = "transcript") -> None:
    if not isinstance(data.get("segments"), list):
        raise FlowError("transcribe", f"{name}: 'segments' must be a list")
    for seg in data["segments"]:
        if not (0 <= float(seg["start"]) <= float(seg["end"])):
            raise FlowError("transcribe", f"{name}: segment times out of order: {seg}")
        for w in seg.get("words") or []:
            if float(w["start"]) > float(w["end"]):
                raise FlowError("transcribe", f"{name}: word times out of order: {w}")


def transcribe(clip_path: Path, cache_dir: Path | None = None) -> Transcript:
    side = sidecar_path(clip_path)
    if side.exists():
        return load_transcript(side)
    if cache_dir:
        cached = cache_dir / (clip_path.stem + ".json")
        if cached.exists() and cached.stat().st_mtime >= clip_path.stat().st_mtime:
            return load_transcript(cached)
    data = _whisper(clip_path)
    if cache_dir:
        cache_dir.mkdir(parents=True, exist_ok=True)
        (cache_dir / (clip_path.stem + ".json")).write_text(json.dumps(data, ensure_ascii=False, indent=1),
                                                            encoding="utf-8")
    return data


_MODEL = None


def _whisper(clip_path: Path) -> Transcript:
    global _MODEL
    try:
        from faster_whisper import WhisperModel  # type: ignore
    except ImportError as exc:
        raise PrereqError("faster-whisper is not installed",
                          hint="pip install faster-whisper (inside the tyg-flow venv)") from exc
    if _MODEL is None:
        _MODEL = WhisperModel(os.environ.get("FLOW_WHISPER_MODEL", "small"),
                              device=os.environ.get("FLOW_WHISPER_DEVICE", "auto"),
                              compute_type=os.environ.get("FLOW_WHISPER_COMPUTE", "int8"))
    lang = os.environ.get("FLOW_WHISPER_LANG") or None   # None = auto-detect (Taglish friendly)
    # Decode with our own ffmpeg instead of faster-whisper's PyAV path: newer
    # PyAV (15+) dropped open(metadata_errors=...), which faster-whisper 1.2.x
    # still passes, so its built-in decoder crashes.
    audio = decode_audio(clip_path)
    segments, info = _MODEL.transcribe(audio, word_timestamps=True, vad_filter=True, language=lang)
    out_segments = []
    for s in segments:
        out_segments.append({
            "start": round(s.start, 3), "end": round(s.end, 3), "text": s.text.strip(),
            "words": [{"start": round(w.start, 3), "end": round(w.end, 3), "word": w.word.strip()}
                      for w in (s.words or [])],
        })
    return {"language": info.language, "segments": out_segments}


NO_AUDIO_SIGNS = ("does not contain any stream", "matches no streams", "Output file is empty",
                  "Stream map '0:a' matches no streams")


def no_audio_error(exc: Exception) -> bool:
    """True when ffmpeg failed only because the clip has no (readable) audio track."""
    text = str(getattr(exc, "message", "") or exc)
    return any(sign in text for sign in NO_AUDIO_SIGNS)


def decode_audio(clip_path: Path, rate: int = 16000):
    """Mono float32 waveform at 16 kHz (what Whisper expects), via ffmpeg."""
    import numpy as np  # ships with faster-whisper / ctranslate2
    from . import media
    proc = media.run(["ffmpeg", "-hide_banner", "-nostats", "-v", "error", "-i", str(clip_path), "-vn",
                      "-ac", "1", "-ar", str(rate), "-f", "f32le", "-"], "transcribe")
    return np.frombuffer(proc.stdout, dtype=np.float32).copy()


def words(t: Transcript) -> list[dict[str, Any]]:
    return [w for s in t.get("segments", []) for w in (s.get("words") or [])]


def empty() -> Transcript:
    return {"language": None, "segments": []}
