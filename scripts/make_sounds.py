"""Synthesise the bundled sound-design library (sounds/*.wav|m4a).

Everything is generated here from oscillators and filtered noise, so the
sounds are TYG-owned and safe for commercial posts. Brands can add their own
recorded sounds (coffee pour, box opening…) in brands/<id>/sfx/ with a
licenses.yaml, like music.

    python scripts/make_sounds.py
"""

from __future__ import annotations

import subprocess
import tempfile
import wave
from pathlib import Path

import numpy as np

SR = 44100
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "sounds"
rng = np.random.default_rng(11)


def onepole(x: np.ndarray, cutoff: np.ndarray | float) -> np.ndarray:
    c = np.broadcast_to(np.asarray(cutoff, dtype=float), x.shape)
    a = np.exp(-2 * np.pi * c / SR)
    y = np.empty_like(x)
    acc = 0.0
    for i in range(len(x)):
        acc = (1 - a[i]) * x[i] + a[i] * acc
        y[i] = acc
    return y


def norm(x: np.ndarray, peak: float = 0.89) -> np.ndarray:
    return x / (np.max(np.abs(x)) + 1e-9) * peak


def whoosh(dur: float = 0.55) -> np.ndarray:
    n = int(dur * SR)
    t = np.linspace(0, 1, n)
    env = np.sin(np.pi * t) ** 2 * (0.3 + 0.7 * t)          # swells, peaks late, cuts off
    cut = 300 + 5000 * np.sin(np.pi * t) ** 2               # filter sweep up and back
    x = rng.standard_normal(n)
    lp = onepole(x, cut)
    hp = lp - onepole(lp, 150)
    return norm(hp * env)


def impact(dur: float = 1.4) -> np.ndarray:
    n = int(dur * SR)
    t = np.arange(n) / SR
    f = 38 + 70 * np.exp(-t * 18)
    boom = np.sin(2 * np.pi * np.cumsum(f) / SR) * np.exp(-t * 3.2)
    thud = onepole(rng.standard_normal(n), 900) * np.exp(-t * 40) * 0.8
    return norm(np.tanh(1.6 * (boom + thud)))


def riser(dur: float = 1.6) -> np.ndarray:
    n = int(dur * SR)
    t = np.linspace(0, 1, n)
    x = onepole(rng.standard_normal(n), 400 + 7000 * t ** 2)
    tone = np.sin(2 * np.pi * np.cumsum(200 + 600 * t ** 2) / SR) * 0.25
    return norm((x + tone) * t ** 1.5 * (t < 0.98))


def wind(secs: float) -> np.ndarray:
    n = int(secs * SR)
    lfo = 0.6 + 0.4 * np.sin(2 * np.pi * np.arange(n) / SR / 7.0) * np.sin(2 * np.pi * np.arange(n) / SR / 3.1)
    return norm(onepole(rng.standard_normal(n), 380 + 250 * lfo) * lfo, 0.5)


def chirp(dur: float, f0: float, f1: float) -> np.ndarray:
    n = int(dur * SR)
    t = np.linspace(0, 1, n)
    f = f0 + (f1 - f0) * t + 300 * np.sin(2 * np.pi * 18 * t * dur)
    return np.sin(2 * np.pi * np.cumsum(f) / SR) * np.sin(np.pi * t) ** 2


def place(buf: np.ndarray, at: int, sig: np.ndarray, gain: float) -> None:
    end = min(len(buf), at + len(sig))
    buf[at:end] += sig[: end - at] * gain


def garden(secs: float) -> np.ndarray:
    buf = wind(secs) * 0.35
    t = 0.3
    while t < secs - 1:
        f0 = rng.uniform(2500, 4200)
        for k in range(int(rng.integers(2, 6))):            # a little phrase of chirps
            place(buf, int((t + k * 0.11) * SR), chirp(rng.uniform(0.05, 0.1), f0, f0 * rng.uniform(1.1, 1.5)),
                  rng.uniform(0.05, 0.12))
        t += rng.uniform(0.8, 3.0)
    return norm(buf, 0.6)


def cafe(secs: float) -> np.ndarray:
    n = int(secs * SR)
    murmur = onepole(rng.standard_normal(n), 900)
    murmur = murmur - onepole(murmur, 180)
    mod = 0.6 + 0.4 * np.abs(np.sin(2 * np.pi * np.arange(n) / SR * 0.7) * np.sin(2 * np.pi * np.arange(n) / SR * 1.9))
    buf = norm(murmur * mod, 0.35)
    t = 0.5
    while t < secs - 0.5:                                  # cups and spoons
        d = int(0.25 * SR)
        tt = np.arange(d) / SR
        f = rng.uniform(2200, 4800)
        place(buf, int(t * SR), (np.sin(2 * np.pi * f * tt) + 0.5 * np.sin(2 * np.pi * f * 2.7 * tt))
              * np.exp(-tt * 28), rng.uniform(0.04, 0.09))
        t += rng.uniform(1.0, 4.0)
    return norm(buf, 0.6)


def rain(secs: float) -> np.ndarray:
    n = int(secs * SR)
    x = rng.standard_normal(n)
    hiss = x - onepole(x, 1500)
    buf = norm(onepole(hiss, 7000), 0.3)
    drops = rng.random(n) < 0.0009
    taps = onepole(drops * rng.uniform(-1, 1, n), 3000) * 4
    return norm(buf + taps, 0.6)


def loopable(x: np.ndarray, fade: float = 1.0) -> np.ndarray:
    """Crossfade the tail into the head so the bed loops without a click."""
    k = int(fade * SR)
    head, tail = x[:k].copy(), x[-k:]
    w = np.linspace(0, 1, k)
    out = x[:-k].copy()
    out[:k] = head * w + tail * (1 - w)
    return out


def write(name: str, mono: np.ndarray, aac: bool = False) -> Path:
    OUT.mkdir(exist_ok=True)
    st = np.stack([mono, np.roll(mono, int(0.009 * SR))], axis=1)
    pcm = (np.clip(st, -1, 1) * 32767).astype("<i2")
    dst = OUT / (name + (".m4a" if aac else ".wav"))
    with tempfile.TemporaryDirectory() as td:
        wav = Path(td) / "x.wav" if aac else dst
        with wave.open(str(wav), "wb") as w:
            w.setnchannels(2)
            w.setsampwidth(2)
            w.setframerate(SR)
            w.writeframes(pcm.tobytes())
        if aac:
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(wav), "-c:a", "aac", "-b:a", "96k",
                            str(dst)], check=True)
    return dst


if __name__ == "__main__":
    for name, sig in (("whoosh", whoosh()), ("impact", impact()), ("riser", riser())):
        print(write(name, sig))
    for name, fn in (("ambience_garden", garden), ("ambience_cafe", cafe), ("ambience_rain", rain),
                     ("ambience_wind", wind)):
        print(write(name, loopable(fn(31.0)), aac=True))
    (OUT / "LICENSE.md").write_text(
        "# Bundled sounds\n\nOriginal sounds synthesised by `scripts/make_sounds.py` (no samples or recordings).\n"
        "Owned by TYG Services. Free for commercial use on every platform.\n", encoding="utf-8")
