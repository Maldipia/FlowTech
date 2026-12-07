"""Audio & sound design: one mix pass after the picture is finished.

Layers (each optional, each with its own volume, 0-150, 100 = normal):
  clip sound   the footage's own audio (ASMR mode: cleaner, closer, crisper)
  music        the licensed bed, ducked under voices when ducking is on
  ambience     a looping bed: garden, cafe, rain or wind (bundled, owned)
  whoosh       on every transition (or story change when there are none)
  impact       on the reveal
  voice-over   Pia's own recording, placed from the start; ducks music + clip sound

Bundled sounds live in sounds/ (scripts/make_sounds.py, TYG-owned). A brand
can swap in its own recordings via brands/<id>/sfx/licenses.yaml with a
`role:` of whoosh, impact or ambience_<name>; unlicensed files are ignored.
"""

from __future__ import annotations

import math
import subprocess
from pathlib import Path
from typing import Any

from . import media
from .config import Brand, project_root
from .errors import FlowError

AMBIENCES = ("garden", "cafe", "rain", "wind")
DEFAULTS = {"music_volume": 60, "clip_volume": 100, "ambience": None, "ambience_volume": 35,
            "whoosh": False, "impact": False, "asmr": False, "voiceover": None, "voiceover_volume": 100,
            "ducking": True}
SOUND_KEYS = tuple(DEFAULTS)
RATE = 48000


def settings(raw: dict[str, Any] | None) -> dict[str, Any]:
    s = dict(DEFAULTS)
    s.update({k: v for k, v in (raw or {}).items() if k in DEFAULTS})
    for k in ("music_volume", "clip_volume", "ambience_volume", "voiceover_volume"):
        s[k] = max(0, min(150, int(s[k])))
    if s["ambience"] in ("", "none"):
        s["ambience"] = None
    return s


def validate(raw: dict[str, Any] | None) -> list[str]:
    bad = [k for k in (raw or {}) if k not in DEFAULTS]
    probs = [f"unknown sound setting(s): {bad}"] if bad else []
    s = settings({k: v for k, v in (raw or {}).items() if k in DEFAULTS})
    if s["ambience"] and s["ambience"] not in AMBIENCES:
        probs.append(f"ambience must be one of {AMBIENCES}")
    if s["voiceover"] and not Path(str(s["voiceover"])).expanduser().is_file():
        probs.append(f"voice-over file not found: {s['voiceover']}")
    return probs


def db(volume: int, at_100: float) -> float | None:
    """Slider (0-150, 100 = normal) → gain in dB; None = muted."""
    if volume <= 0:
        return None
    return round(at_100 + 20 * math.log10(volume / 100), 2)


def library(brand: Brand | None = None) -> dict[str, Path]:
    """role → sound file. Brand-licensed recordings override the bundled ones."""
    base = project_root() / "sounds"
    lib = {"whoosh": base / "whoosh.wav", "impact": base / "impact.wav", "riser": base / "riser.wav"}
    lib.update({f"ambience_{a}": base / f"ambience_{a}.m4a" for a in AMBIENCES})
    if brand is not None:
        from .extras import licensed_files
        for e in licensed_files(brand.dir / "sfx")[0]:
            if e.get("role"):
                lib[str(e["role"])] = Path(e["path"])
    return lib


def events(plan: dict[str, Any], s: dict[str, Any]) -> list[tuple[str, float]]:
    """(role, time in seconds) for whooshes and the reveal impact."""
    out: list[tuple[str, float]] = []
    tl = [t for t in plan["timeline"] if t["role"] != "endcard"]
    if s["whoosh"]:
        from .ffmpeg_backend import handles
        tails = handles(plan)
        cuts = [tl[i]["rec_out"] - tails[i] / 2 for i in range(len(tl) - 1) if tails[i] > 0]
        if not cuts:      # hard-cut edit: whoosh where the story moves on (hook → reveal → …)
            cuts = [tl[i]["rec_out"] for i in range(len(tl) - 1) if tl[i].get("story") != tl[i + 1].get("story")]
        out += [("whoosh", max(0.0, round(c - 0.3, 3))) for c in cuts]   # swell peaks on the cut
    if s["impact"]:
        rev = next((t for t in tl if t.get("story") in ("reveal", "desire")), None)
        if rev:
            out.append(("impact", round(rev["rec_in"], 3)))
    return out


def mix_cmd(src: Path, dst: Path, duration: float, *, s: dict[str, Any], has_audio: bool,
            music: Path | None, lib: dict[str, Path], evts: list[tuple[str, float]]) -> list[str]:
    cmd = ["ffmpeg", "-y", "-hide_banner", "-v", "error", "-i", str(src)]
    chains: list[str] = []
    mix: list[str] = []
    keys: list[str] = []          # what ducks the music: speech, ASMR or voice-over
    n = 1
    fade_out = max(duration - 1.5, 0.0)

    def fmt(label: str) -> str:
        return f"{label}aresample={RATE},aformat=sample_fmts=fltp:channel_layouts=stereo,"

    g = db(s["clip_volume"], 0.0)
    if has_audio and g is not None:
        asmr = ("highpass=f=70,equalizer=f=180:t=q:w=1:g=-2,equalizer=f=5000:t=q:w=1.2:g=5,"
                "acompressor=threshold=0.08:ratio=3:attack=5:release=120:makeup=2,") if s["asmr"] else ""
        chains.append(fmt("[0:a]") + f"{asmr}volume={g}dB,asplit=2[clip][clipkey]")
        mix.append("[clip]")
        keys.append("[clipkey]")
    vo = Path(str(s["voiceover"])).expanduser() if s["voiceover"] else None
    if vo:
        cmd += ["-i", str(vo)]
        gv = db(s["voiceover_volume"], 0.0) or -60
        chains.append(fmt(f"[{n}:a]") + f"volume={gv}dB,atrim=0:{duration:.3f},asplit=2[vo][vokey]")
        n += 1
        mix.append("[vo]")
        keys.append("[vokey]")
    gm = db(s["music_volume"], -12.0)
    if music is not None and gm is not None:
        cmd += ["-stream_loop", "-1", "-i", str(music)]
        chains.append(fmt(f"[{n}:a]") + f"volume={gm}dB,atrim=0:{duration:.3f},"
                      f"afade=t=in:d=0.5,afade=t=out:st={fade_out:.3f}:d=1.5[mus]")
        n += 1
        if s["ducking"] and keys:
            if len(keys) > 1:
                chains.append("".join(keys) + f"amix=inputs={len(keys)}:normalize=0[key]")
                key = "[key]"
            else:
                key = keys[0]
            chains.append(f"[mus]{key}sidechaincompress=threshold=0.03:ratio=8:attack=20:release=400[musd]")
            mix.append("[musd]")
            keys = []
        else:
            mix.append("[mus]")
    for k in keys:                     # unused sidechain keys must still be consumed
        chains.append(f"{k}anullsink")
    ga = db(s["ambience_volume"], -20.0)
    if s["ambience"] and ga is not None:
        cmd += ["-stream_loop", "-1", "-i", str(lib[f"ambience_{s['ambience']}"])]
        chains.append(fmt(f"[{n}:a]") + f"volume={ga}dB,atrim=0:{duration:.3f},"
                      f"afade=t=in:d=1,afade=t=out:st={fade_out:.3f}:d=1.5[amb]")
        n += 1
        mix.append("[amb]")
    level = {"whoosh": -14.0, "impact": -10.0, "riser": -16.0}
    for j, (role, at) in enumerate(evts):
        if at >= duration:
            continue
        cmd += ["-i", str(lib[role])]
        ms = int(at * 1000)
        chains.append(fmt(f"[{n}:a]") + f"volume={level.get(role, -14.0)}dB,adelay={ms}|{ms}[fx{j}]")
        n += 1
        mix.append(f"[fx{j}]")
    if not mix:
        chains.append(f"anullsrc=r={RATE}:cl=stereo,atrim=0:{duration:.3f}[silent]")
        mix.append("[silent]")
    chains.append("".join(mix) + f"amix=inputs={len(mix)}:duration=longest:normalize=0,"
                  f"atrim=0:{duration:.3f},alimiter=limit=0.95[a]")
    return cmd + ["-filter_complex", ";".join(chains), "-map", "0:v", "-map", "[a]", "-c:v", "copy",
                  "-c:a", "aac", "-b:a", "192k", "-t", f"{duration:.3f}", "-movflags", "+faststart", str(dst)]


def needed(opts_music: bool, s: dict[str, Any]) -> bool:
    return bool(opts_music or s["ambience"] or s["whoosh"] or s["impact"] or s["asmr"] or s["voiceover"]
                or s["clip_volume"] != 100)


def apply(src: Path, dst: Path, plan: dict[str, Any], brand: Brand, s: dict[str, Any],
          music: Path | None, *, probe=media.ffprobe) -> tuple[Path, dict[str, Any]]:
    info = probe(src)
    duration = float(info["format"]["duration"])
    has_audio = any(x.get("codec_type") == "audio" for x in info.get("streams", []))
    lib = library(brand)
    evts = events(plan, s)
    cmd = mix_cmd(src, dst, duration, s=s, has_audio=has_audio, music=music, lib=lib, evts=evts)
    proc = subprocess.run(media.fix(cmd), capture_output=True, timeout=1800)
    if proc.returncode != 0 or not dst.exists():
        dst.unlink(missing_ok=True)
        raise FlowError("sound", proc.stderr.decode("utf-8", "replace").strip()[-300:])
    return dst, {"events": [{"sound": r, "at": t} for r, t in evts],
                 "ambience": s["ambience"], "asmr": s["asmr"], "voiceover": bool(s["voiceover"]),
                 "volumes": {k: s[k] for k in ("music_volume", "clip_volume", "ambience_volume", "voiceover_volume")}}
