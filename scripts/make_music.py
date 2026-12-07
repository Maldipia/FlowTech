"""Compose the bundled starter music beds (one per brand) from scratch.

Every sound is synthesised here (sine/saw oscillators, filtered noise), with
no samples, loops or melodies taken from anywhere else, so the tracks are
TYG-owned originals and safe for commercial posts on FB/IG/TikTok/YouTube.

    python scripts/make_music.py            # writes brands/<id>/music/*.m4a + licenses.yaml

Each track is 64 bars at a fixed tempo and loops seamlessly (the music step
loops it under longer reels). Tempi are chosen so the beat detector reads
them cleanly (no off-beat hits on the slow tracks).
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import wave
from pathlib import Path

import numpy as np

SR = 44100
ROOT = Path(__file__).resolve().parent.parent
rng = np.random.default_rng(7)


def midi(n: float) -> float:
    return 440.0 * 2 ** ((n - 69) / 12)


def env(n: int, a: float, r: float) -> np.ndarray:
    t = np.arange(n) / SR
    e = np.minimum(1.0, t / max(a, 1e-4)) * np.exp(-t / max(r, 1e-4))
    return e


def add(buf: np.ndarray, at: float, sig: np.ndarray, gain: float = 1.0) -> None:
    i = int(at * SR) % len(buf)
    end = i + len(sig)
    if end <= len(buf):
        buf[i:end] += sig * gain
    else:  # wrap so the loop point is seamless
        k = len(buf) - i
        buf[i:] += sig[:k] * gain
        buf[: end - len(buf)] += sig[k:] * gain


def tone(freq: float, dur: float, *, kind: str = "sine", a: float = 0.01, r: float = 0.5,
         detune: float = 0.0) -> np.ndarray:
    n = int(dur * SR)
    t = np.arange(n) / SR
    out = np.zeros(n)
    for d in ((0.0,) if not detune else (-detune, 0.0, detune)):
        f = freq * (1 + d)
        if kind == "sine":
            out += np.sin(2 * np.pi * f * t)
        elif kind == "saw":  # band-limited-ish: few harmonics
            for h in range(1, 9):
                out += np.sin(2 * np.pi * f * h * t) / h
        elif kind == "tri":
            for h in (1, 3, 5, 7):
                out += ((-1) ** ((h - 1) // 2)) * np.sin(2 * np.pi * f * h * t) / (h * h)
        elif kind == "keys":  # soft electric-piano partials
            out += np.sin(2 * np.pi * f * t) + 0.35 * np.sin(2 * np.pi * 2 * f * t) * np.exp(-t * 3) \
                + 0.15 * np.sin(2 * np.pi * 3 * f * t) * np.exp(-t * 6)
    return out * env(n, a, r)


def lowpass(x: np.ndarray, cutoff: float) -> np.ndarray:
    a = np.exp(-2 * np.pi * cutoff / SR)
    y = np.empty_like(x)
    acc = 0.0
    for i, v in enumerate(x):  # simple one-pole, fine for short buffers
        acc = (1 - a) * v + a * acc
        y[i] = acc
    return y


def kick(dur: float = 0.45, punch: float = 1.0) -> np.ndarray:
    n = int(dur * SR)
    t = np.arange(n) / SR
    f = 45 + 90 * np.exp(-t * 30) * punch
    ph = 2 * np.pi * np.cumsum(f) / SR
    return np.sin(ph) * np.exp(-t * 7)


def noise_hit(dur: float, cutoff: float, decay: float, hp: bool = False) -> np.ndarray:
    n = int(dur * SR)
    x = rng.standard_normal(n)
    lp = lowpass(x, cutoff)
    x = x - lp if hp else lp
    return x * np.exp(-np.arange(n) / SR * decay)


def snare() -> np.ndarray:
    n = int(0.25 * SR)
    t = np.arange(n) / SR
    return 0.6 * noise_hit(0.25, 6000, 18, hp=True) + 0.5 * np.sin(2 * np.pi * 190 * t) * np.exp(-t * 25)


def hat() -> np.ndarray:
    return noise_hit(0.06, 7000, 60, hp=True)


def chord(root: int, quality: str) -> list[int]:
    return [root, root + (3 if quality == "m" else 4), root + 7, root + (10 if quality == "m" else 11)]


# --- per-brand arrangements -------------------------------------------------------

def compose(spec: dict) -> np.ndarray:
    bpm, bars = spec["bpm"], spec.get("bars", 16)
    beat = 60.0 / bpm
    length = bars * 4 * beat
    buf = np.zeros(int(round(length * SR)))
    prog = spec["prog"]
    k = kick(punch=spec.get("kick_punch", 1.0))
    sn, hh = snare(), hat()
    for bar in range(bars):
        t0 = bar * 4 * beat
        root, q = prog[bar % len(prog)]
        notes = chord(root, q)
        # pad / chord bed
        if spec.get("pad"):
            for n in notes:
                add(buf, t0, tone(midi(n), 4 * beat + 0.5, kind=spec["pad"], a=0.4 * beat, r=6 * beat,
                                  detune=0.003), spec.get("pad_gain", 0.05))
        # rhythmic chord stabs
        for pos in spec.get("stabs", []):
            for n in notes:
                add(buf, t0 + pos * beat, tone(midi(n + 12), 0.6 * beat, kind=spec.get("stab_kind", "keys"),
                                               a=0.005, r=0.35 * beat), spec.get("stab_gain", 0.05))
        # bass
        for pos in spec.get("bass", [0]):
            add(buf, t0 + pos * beat, tone(midi(root - 24), beat * 0.95, kind="tri", a=0.01, r=beat), 0.32)
        # melody (simple arpeggio of chord tones)
        for i, pos in enumerate(spec.get("arp", [])):
            n = notes[i % len(notes)] + 12
            add(buf, t0 + pos * beat, tone(midi(n), beat, kind="sine", a=0.01, r=0.5 * beat), spec.get("arp_gain", 0.05))
        # drums
        for b in range(4):
            if b in spec.get("kicks", [0, 1, 2, 3]):
                add(buf, t0 + b * beat, k, spec.get("kick_gain", 0.7))
            if b in spec.get("snares", []):
                add(buf, t0 + b * beat, sn, spec.get("snare_gain", 0.35))
        for h in spec.get("hats", []):
            add(buf, t0 + h * beat, hh, spec.get("hat_gain", 0.12))
    if spec.get("air"):
        air = lowpass(rng.standard_normal(len(buf)), 900) * 0.04
        buf += air * (0.6 + 0.4 * np.sin(2 * np.pi * np.arange(len(buf)) / len(buf)))
    buf = np.tanh(buf * 1.4)
    return buf / (np.max(np.abs(buf)) + 1e-9) * 0.89


A, C, D, E, F, G = 57, 60, 62, 64, 53, 55
TRACKS = {
    "luntian": {"file": "luntian-pine-light.m4a", "title": "Pine Light (cinematic, 62 BPM)", "bpm": 62,
                "prog": [(A, "m"), (F, ""), (C, ""), (G, "")], "pad": "saw", "pad_gain": 0.035,
                "kicks": [0, 1, 2, 3], "kick_gain": 0.8, "kick_punch": 0.6, "arp": [0, 1, 2, 3],
                "arp_gain": 0.035, "air": True, "bars": 16},
    "sb": {"file": "sb-fresh-drop.m4a", "title": "Fresh Drop (hype, 100 BPM)", "bpm": 100,
           "prog": [(A, "m"), (A, "m"), (F, ""), (G, "")], "kicks": [0, 2], "snares": [1, 3], "snare_gain": 0.4,
           "hats": [x / 2 for x in range(8)], "hat_gain": 0.1, "bass": [0, 1.5, 2, 3.5], "stabs": [0, 2.5],
           "stab_kind": "saw", "stab_gain": 0.035, "bars": 32},
    "tgb": {"file": "tgb-golden-hour.m4a", "title": "Golden Hour (elegant, 84 BPM)", "bpm": 84,
            "prog": [(F, ""), (G, ""), (E, "m"), (A, "m")], "pad": "sine", "pad_gain": 0.05,
            "kicks": [0, 2], "kick_gain": 0.55, "snares": [1, 3], "snare_gain": 0.18, "stabs": [0, 1, 2, 3],
            "stab_gain": 0.04, "bars": 16},
    "mhc": {"file": "mhc-sunny-market.m4a", "title": "Sunny Market (warm, 96 BPM)", "bpm": 96,
            "prog": [(C, ""), (G, ""), (A, "m"), (F, "")], "kicks": [0, 1, 2, 3], "kick_gain": 0.55,
            "snares": [1, 3], "snare_gain": 0.25, "stabs": [0.5, 1.5, 2.5, 3.5], "stab_kind": "tri",
            "stab_gain": 0.05, "bass": [0, 2], "bars": 24},
    "yani": {"file": "yani-slow-morning.m4a", "title": "Slow Morning (lofi, 76 BPM)", "bpm": 76,
             "prog": [(D, "m"), (G, ""), (C, ""), (A, "m")], "pad": "keys", "pad_gain": 0.06,
             "kicks": [0, 2], "kick_gain": 0.6, "snares": [1, 3], "snare_gain": 0.22, "air": True, "bars": 16},
    "aster": {"file": "aster-mirror-check.m4a", "title": "Mirror Check (pop, 118 BPM)", "bpm": 118,
              "prog": [(A, "m"), (F, ""), (C, ""), (G, "")], "kicks": [0, 1, 2, 3], "kick_gain": 0.7,
              "snares": [1, 3], "hats": [0.5, 1.5, 2.5, 3.5], "hat_gain": 0.12, "stabs": [0.5, 1.5, 2.5, 3.5],
              "stab_kind": "saw", "stab_gain": 0.03, "bass": [0, 0.5, 1, 1.5, 2, 2.5, 3, 3.5], "bars": 32},
}

LICENSE = {"source": "Original composition, synthesised by TYG Flow (scripts/make_music.py)",
           "license": "Owned by TYG Services. No third-party samples or melodies. Free for commercial use on all platforms.",
           "proof": "Generated from source in this repo: scripts/make_music.py"}


def write(brand: str, spec: dict, ffmpeg: str = "ffmpeg") -> Path:
    audio = compose(spec)
    stereo = np.stack([audio, np.roll(audio, int(0.012 * SR))], axis=1)  # slight width
    pcm = (stereo * 32767).astype("<i2")
    out = ROOT / "brands" / brand / "music" / spec["file"]
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as td:
        wav = Path(td) / "t.wav"
        with wave.open(str(wav), "wb") as w:
            w.setnchannels(2)
            w.setsampwidth(2)
            w.setframerate(SR)
            w.writeframes(pcm.tobytes())
        subprocess.run([ffmpeg, "-y", "-loglevel", "error", "-i", str(wav), "-c:a", "aac", "-b:a", "128k", str(out)],
                       check=True)
    lic = out.parent / "licenses.yaml"
    lic.write_text(
        "# Bundled starter track: an original TYG-owned composition (see scripts/make_music.py).\n"
        "# Add your own licensed tracks below it; each needs file, source, license and proof.\n"
        "tracks:\n"
        f"  - file: {spec['file']}\n"
        f"    title: \"{spec['title']}\"\n"
        f"    bpm: {spec['bpm']}\n"
        f"    source: \"{LICENSE['source']}\"\n"
        f"    license: \"{LICENSE['license']}\"\n"
        f"    proof: \"{LICENSE['proof']}\"\n",
        encoding="utf-8")
    return out


if __name__ == "__main__":
    only = sys.argv[1:] or list(TRACKS)
    for b in only:
        print(write(b, TRACKS[b]))
