"""Thin ffmpeg/ffprobe helpers. All subprocess calls to ffmpeg go through here."""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import struct
import subprocess
from pathlib import Path

from .errors import FlowError, PrereqError

_SILENCE_START = re.compile(r"silence_start:\s*(-?[\d.]+)")
_SILENCE_END = re.compile(r"silence_end:\s*(-?[\d.]+)")


_BREW_FULL = ("/opt/homebrew/opt/ffmpeg-full/bin", "/usr/local/opt/ffmpeg-full/bin")


def tool(name: str) -> str:
    """Path to ffmpeg/ffprobe. Order: $FLOW_FFMPEG_DIR, Homebrew's ffmpeg-full
    (keg-only on macOS; has libass + freetype which plain `ffmpeg` lacks), PATH."""
    dirs = [os.environ.get("FLOW_FFMPEG_DIR", "")] + list(_BREW_FULL)
    for d in dirs:
        if d:
            for cand in (Path(d) / name, Path(d) / f"{name}.exe"):
                if cand.exists():
                    return str(cand)
    return shutil.which(name) or name


def fix(cmd: list[str]) -> list[str]:
    """Swap a bare 'ffmpeg'/'ffprobe' in cmd[0] for the resolved binary."""
    if cmd and cmd[0] in ("ffmpeg", "ffprobe"):
        return [tool(cmd[0])] + cmd[1:]
    return cmd


def require_tools() -> None:
    for t in ("ffmpeg", "ffprobe"):
        if not Path(tool(t)).exists() and not shutil.which(tool(t)):
            tool_name = t
            raise PrereqError(f"{tool_name} not found",
                              hint="macOS: brew install ffmpeg-full · Windows: winget install Gyan.FFmpeg")


def run(cmd: list[str], step: str, *, timeout: int = 600) -> subprocess.CompletedProcess:
    try:
        proc = subprocess.run(fix(cmd), capture_output=True, timeout=timeout)
    except FileNotFoundError as exc:
        raise PrereqError(f"{cmd[0]} not found", hint="install ffmpeg") from exc
    except subprocess.TimeoutExpired as exc:
        raise FlowError(step, f"{cmd[0]} timed out after {timeout}s") from exc
    if proc.returncode != 0:
        tail = proc.stderr.decode("utf-8", "replace").strip().splitlines()[-3:]
        raise FlowError(step, f"{cmd[0]} failed: {' | '.join(tail)}")
    return proc


def ffprobe(path: Path) -> dict:
    proc = run(["ffprobe", "-v", "error", "-print_format", "json",
                "-show_format", "-show_streams", str(path)], "ingest", timeout=60)
    return json.loads(proc.stdout or b"{}")


def parse_rate(rate: str | None) -> float:
    if not rate or rate in ("0/0", "0"):
        return 0.0
    if "/" in rate:
        n, d = rate.split("/", 1)
        return float(n) / float(d) if float(d) else 0.0
    return float(rate)


def silences(path: Path, noise_db: float, min_dur: float) -> list[tuple[float, float]]:
    """Return [(start, end)] of quiet stretches via ffmpeg silencedetect."""
    proc = run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-vn",
                "-af", f"silencedetect=noise={noise_db}dB:d={min_dur}", "-f", "null", "-"],
               "cutlist")
    return parse_silencedetect(proc.stderr.decode("utf-8", "replace"))


def parse_silencedetect(log: str) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    start: float | None = None
    for line in log.splitlines():
        m = _SILENCE_START.search(line)
        if m:
            start = max(0.0, float(m.group(1)))
            continue
        m = _SILENCE_END.search(line)
        if m and start is not None:
            out.append((start, float(m.group(1))))
            start = None
    if start is not None:  # trailing silence runs to end of file
        out.append((start, math.inf))
    return out


def audio_energy(path: Path, window: float = 0.5, rate: int = 8000) -> list[float]:
    """RMS energy per `window` seconds, mono 8 kHz. Empty list if no audio."""
    proc = subprocess.run(fix(["ffmpeg", "-hide_banner", "-nostats", "-v", "error", "-i", str(path),
                           "-vn", "-ac", "1", "-ar", str(rate), "-f", "s16le", "-"]),
                          capture_output=True, timeout=600)
    if proc.returncode != 0 or not proc.stdout:
        return []
    data = proc.stdout
    n = len(data) // 2
    samples = struct.unpack(f"<{n}h", data[: n * 2])
    per = max(1, int(window * rate))
    out = []
    for i in range(0, n, per):
        chunk = samples[i:i + per]
        out.append(math.sqrt(sum(s * s for s in chunk) / len(chunk)) / 32768.0)
    return out


def mean_rgb(path: Path, at: float) -> tuple[float, float, float]:
    """Average R,G,B (0..1) of one frame at `at` seconds, by scaling to 1x1."""
    proc = run(["ffmpeg", "-hide_banner", "-v", "error", "-ss", f"{at:.3f}", "-i", str(path),
                "-frames:v", "1", "-vf", "scale=1:1:flags=area", "-f", "rawvideo",
                "-pix_fmt", "rgb24", "-"], "grade", timeout=60)
    if len(proc.stdout) < 3:
        raise FlowError("grade", f"could not sample a frame from {path.name}")
    r, g, b = proc.stdout[:3]
    return r / 255.0, g / 255.0, b / 255.0
