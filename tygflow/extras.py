"""Licensed music bed + brand intro, applied after the render (engine-independent).

Music: only tracks listed in brands/<id>/music/licenses.yaml with a source,
licence and proof are ever used. A file in the folder without a licence
entry is ignored and reported, so unlicensed audio never reaches a post.

  tracks:
    - file: chill-01.mp3
      title: Chill Groove
      source: Epidemic Sound          # or Artlist, YouTube Audio Library, own
      license: Epidemic Personal plan
      proof: invoice 12345 / URL

The bed sits under the voice and ducks while people talk (sidechain
compression), fades in/out, and never extends the reel.

Intro: brands/<id>/intro.mp4 (key `intro` in brand.yaml). It is prepended
after captions are burned, and its length comes out of the reel's time
budget so the total still hits the target length. Outro = the end card
(end_card.template in brand.yaml for a designed one).
"""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path
from typing import Any

import yaml

from . import media
from .config import Brand
from .errors import FlowError

AUDIO_EXT = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg"}
REQUIRED = ("file", "source", "license", "proof")
INTRO_MAX = 3.0


def music_dir(brand: Brand) -> Path:
    return brand.dir / (brand.raw.get("music_dir") or "music")


def licensed_files(d: Path) -> tuple[list[dict[str, Any]], list[str]]:
    """(usable entries, problems) for a folder with a licenses.yaml. Each entry gets an absolute 'path'.
    Files in the folder without a complete licence entry are skipped and reported."""
    problems: list[str] = []
    files = sorted(p for p in d.glob("*") if p.suffix.lower() in AUDIO_EXT) if d.is_dir() else []
    lic_path = d / "licenses.yaml"
    entries = []
    if lic_path.exists():
        entries = (yaml.safe_load(lic_path.read_text(encoding="utf-8")) or {}).get("tracks") or []
    ok: list[dict[str, Any]] = []
    listed = set()
    for e in entries:
        missing = [k for k in REQUIRED if not str(e.get(k) or "").strip()]
        name = e.get("file", "?")
        listed.add(name)
        if missing:
            problems.append(f"{name}: licence entry missing {', '.join(missing)}")
            continue
        p = d / e["file"]
        if not p.exists():
            problems.append(f"{name}: listed in licenses.yaml but the file is missing")
            continue
        ok.append({**e, "path": str(p)})
    for f in files:
        if f.name not in listed:
            problems.append(f"{f.name}: no licence entry, skipped")
    return ok, problems


def licensed_tracks(brand: Brand) -> tuple[list[dict[str, Any]], list[str]]:
    """(usable tracks, problems). Each track dict gets an absolute 'path'."""
    return licensed_files(music_dir(brand))


def pick_track(tracks: list[dict[str, Any]], run_id: str, wanted: str | None = None) -> dict[str, Any]:
    if not tracks:
        raise FlowError("music", "no licensed music for this brand",
                        hint="add tracks + brands/<id>/music/licenses.yaml, or turn music off")
    if wanted:
        for t in tracks:
            if wanted in (t["file"], t.get("title")):
                return t
        raise FlowError("music", f"track {wanted!r} is not in this brand's licensed list")
    h = int(hashlib.sha1(run_id.encode()).hexdigest(), 16)
    return tracks[h % len(tracks)]


def music_cmd(src: Path, track: Path, dst: Path, duration: float, *, music_db: float = -16.0,
              has_voice: bool = True) -> list[str]:
    fade_out = max(duration - 1.5, 0.0)
    bed = (f"[1:a]aresample=48000,aformat=channel_layouts=stereo,volume={music_db}dB,"
           f"atrim=0:{duration:.3f},afade=t=in:d=0.5,afade=t=out:st={fade_out:.3f}:d=1.5[m]")
    if has_voice:
        graph = (bed + ";[0:a]aresample=48000,aformat=channel_layouts=stereo,asplit=2[v1][v2];"
                 "[m][v1]sidechaincompress=threshold=0.03:ratio=8:attack=20:release=400[md];"
                 "[v2][md]amix=inputs=2:duration=first:normalize=0[a]")
    else:
        graph = bed.replace("[m]", "[a]")
    return ["ffmpeg", "-y", "-hide_banner", "-v", "error", "-i", str(src), "-stream_loop", "-1",
            "-i", str(track), "-filter_complex", graph, "-map", "0:v", "-map", "[a]",
            "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-t", f"{duration:.3f}",
            "-movflags", "+faststart", str(dst)]


def add_music(src: Path, track: Path, dst: Path, *, probe=media.ffprobe) -> Path:
    info = probe(src)
    duration = float(info["format"]["duration"])
    has_audio = any(s.get("codec_type") == "audio" for s in info.get("streams", []))
    proc = subprocess.run(media.fix(music_cmd(src, track, dst, duration, has_voice=has_audio)),
                          capture_output=True, timeout=1800)
    if proc.returncode != 0 or not dst.exists():
        dst.unlink(missing_ok=True)
        raise FlowError("music", proc.stderr.decode("utf-8", "replace").strip()[-300:])
    return dst


def intro_path(brand: Brand) -> Path | None:
    rel = brand.raw.get("intro")
    return (brand.dir / rel) if rel else None


def intro_seconds(brand: Brand, *, probe=media.ffprobe) -> float:
    p = intro_path(brand)
    if not p or not p.exists():
        raise FlowError("intro", f"{brand.name} has no intro clip",
                        hint=f"add brands/{brand.id}/intro.mp4 and `intro: intro.mp4` in brand.yaml")
    secs = float(probe(p)["format"]["duration"])
    if secs > INTRO_MAX:
        raise FlowError("intro", f"intro is {secs:.1f}s, keep it under {INTRO_MAX:.0f}s so the hook still lands early")
    return secs


def intro_cmd(intro: Path, src: Path, dst: Path, width: int, height: int, fps: float,
              intro_has_audio: bool, intro_secs: float) -> list[str]:
    cmd = ["ffmpeg", "-y", "-hide_banner", "-v", "error", "-i", str(intro), "-i", str(src)]
    v = (f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},"
         f"fps={fps},setsar=1,format=yuv420p")
    a = "aresample=48000,aformat=channel_layouts=stereo"
    if intro_has_audio:
        ia = f"[0:a]{a}[ia]"
    else:
        cmd += ["-f", "lavfi", "-t", f"{intro_secs:.3f}", "-i", "anullsrc=r=48000:cl=stereo"]
        ia = f"[2:a]{a}[ia]"
    graph = (f"[0:v]{v}[iv];{ia};[1:v]{v}[mv];[1:a]{a}[ma];"
             "[iv][ia][mv][ma]concat=n=2:v=1:a=1[v][a]")
    return cmd + ["-filter_complex", graph, "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-crf", "18",
                  "-preset", "medium", "-pix_fmt", "yuv420p", "-r", str(fps), "-c:a", "aac", "-b:a", "192k",
                  "-movflags", "+faststart", str(dst)]


def add_intro(brand: Brand, src: Path, dst: Path, width: int, height: int, fps: float,
              *, probe=media.ffprobe) -> Path:
    p = intro_path(brand)
    secs = intro_seconds(brand, probe=probe)
    has_audio = any(s.get("codec_type") == "audio" for s in probe(p).get("streams", []))
    proc = subprocess.run(media.fix(intro_cmd(p, src, dst, width, height, fps, has_audio, secs)),
                          capture_output=True, timeout=1800)
    if proc.returncode != 0 or not dst.exists():
        dst.unlink(missing_ok=True)
        raise FlowError("intro", proc.stderr.decode("utf-8", "replace").strip()[-300:])
    return dst


def beat_period(track: Path, *, sr: int = 11025, lo_bpm: float = 60.0, hi_bpm: float = 180.0) -> float | None:
    """Seconds per beat of a music track (spectral-flux autocorrelation), or None."""
    import numpy as np
    proc = subprocess.run(media.fix(["ffmpeg", "-v", "error", "-i", str(track), "-t", "60", "-ac", "1",
                                     "-ar", str(sr), "-f", "f32le", "-"]), capture_output=True, timeout=300)
    x = np.frombuffer(proc.stdout, dtype=np.float32)
    hop, win = 256, 1024
    if proc.returncode != 0 or len(x) < sr * 3:
        return None
    frames = np.lib.stride_tricks.sliding_window_view(x, win)[::hop] * np.hanning(win)
    spec = np.abs(np.fft.rfft(frames, axis=1))
    flux = np.maximum(np.diff(np.log1p(spec), axis=0), 0).sum(1)
    if flux.std() == 0:
        return None
    flux = (flux - flux.mean()) / flux.std()
    fps = sr / hop
    ac = np.correlate(flux, flux, "full")[len(flux) - 1:]
    lo, hi = int(fps * 60 / hi_bpm), int(fps * 60 / lo_bpm) + 1
    if hi >= len(ac) or ac[1] <= 0:
        return None
    seg = ac[lo:hi]
    best = float(seg.max())
    if best / ac[1] < 0.05:                 # no clear pulse (ambient pad, speech)
        return None
    # shortest lag whose peak is nearly as strong as the best: avoids picking half tempo
    peaks = [i for i in range(1, len(seg) - 1) if seg[i] >= seg[i - 1] and seg[i] >= seg[i + 1]
             and seg[i] >= 0.8 * best]
    lag = lo + (peaks[0] if peaks else int(np.argmax(seg)))
    return round(lag / fps, 4)


def beat_shot_length(max_segment: float, beat: float) -> float:
    """Longest whole number of beats that fits in max_segment (at least one beat)."""
    n = max(1, int(max_segment / beat + 1e-6))
    return round(n * beat, 4)
