"""Generate 3 SYNTHETIC SoleBlessing-style test clips (test pattern + robot
voice via ffmpeg's flite) with matching sidecar transcripts.

They exercise every Phase 1 path: a price/COD hook, an "um" filler, a retake,
long dead air, mixed orientation and frame rates. Pia's real clips replace
them for the live test.

    python scripts/make_samples.py samples/sb_synthetic
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

# (text or None for silence, seconds of silence)
CLIPS = {
    "sb_01_intro": {"size": "1920x1080", "fps": 30, "hue": 0, "script": [
        ("hey guys welcome back to sole blessing", 0.3),
        (None, 1.6),
        ("um so today we have something special", 0.3),
        ("we got the new dunk low in stock", 0.3),
        (None, 2.0),
        ("all sizes are available this week", 0.4),
        ("from size seven up to size eleven", 0.3),
        ("and yes we ship nationwide with cash on delivery", 0.5),
    ]},
    "sb_02_price": {"size": "1920x1080", "fps": 30, "hue": 120, "script": [
        ("look at this colorway", 0.3),
        ("the price is only four thousand five hundred pesos", 0.2),
        ("the price is only four thousand five hundred pesos and cod is available", 0.4),
        (None, 1.8),
        ("legit and fresh from the box", 0.4),
        ("every pair comes with the original receipt", 0.3),
        (None, 1.0),
        ("grabe the quality is solid", 0.4),
    ]},
    "sb_03_detail": {"size": "1080x1920", "fps": 60, "hue": 240, "script": [
        (None, 1.2),
        ("check the stitching on the side", 0.3),
        ("uh the suede is super soft", 0.3),
        (None, 1.5),
        ("the sole is clean and comfortable all day", 0.3),
        ("message us now to reserve your pair", 0.5),
    ]},
}


def sh(cmd: list[str]) -> None:
    subprocess.run(cmd, check=True, capture_output=True)


def duration(p: Path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of",
                          "default=nw=1:nk=1", str(p)], capture_output=True, text=True, check=True)
    return float(out.stdout.strip())


def make(out_dir: Path) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    made = []
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        for name, spec in CLIPS.items():
            parts, segments, t = [], [], 0.0
            for i, (text, gap) in enumerate(spec["script"]):
                if text:
                    tf = tmp / f"{name}_{i}.txt"
                    tf.write_text(text)
                    wav = tmp / f"{name}_{i}.wav"
                    sh(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
                        f"flite=textfile={tf.as_posix()}:voice=slt", "-ar", "48000", "-ac", "1", str(wav)])
                    d = duration(wav)
                    words = text.split()
                    total_chars = sum(len(w) for w in words)
                    cur, wl = t, []
                    for w in words:
                        wd = d * len(w) / total_chars
                        wl.append({"start": round(cur, 3), "end": round(cur + wd * 0.92, 3), "word": w})
                        cur += wd
                    segments.append({"start": round(t, 3), "end": round(t + d, 3), "text": text, "words": wl})
                    parts.append(wav)
                    t += d
                if gap:
                    sil = tmp / f"{name}_{i}_sil.wav"
                    sh(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
                        "anullsrc=r=48000:cl=mono", "-t", str(gap), str(sil)])
                    parts.append(sil)
                    t += gap
            lst = tmp / f"{name}.txt"
            lst.write_text("".join(f"file '{p.as_posix()}'\n" for p in parts))
            audio = tmp / f"{name}.wav"
            sh(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(audio)])
            dur = duration(audio)
            out = out_dir / f"{name}.mp4"
            sh(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
                f"testsrc2=size={spec['size']}:rate={spec['fps']}:duration={dur}",
                "-i", str(audio), "-vf", f"hue=h={spec['hue']}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "34",
                "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(out)])
            (out_dir / f"{name}.transcript.json").write_text(
                json.dumps({"language": "en", "synthetic": True, "segments": segments}, indent=1))
            made.append(out)
    return made


if __name__ == "__main__":
    target = Path(sys.argv[1] if len(sys.argv) > 1 else "samples/sb_synthetic")
    for p in make(target):
        print(p)
