"""Quality checks before render. Each check is pass / warn / fail; any fail stops
the render (nothing is rendered, the run is logged with step "qc")."""

from __future__ import annotations

from typing import Any

from .config import Brand, RunOptions


def check(plan: dict[str, Any], opts: RunOptions, brand: Brand) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []

    def add(level: str, name: str, msg: str) -> None:
        out.append({"level": level, "check": name, "message": msg})

    clips = plan.get("clips") or []
    frame = plan["frame"]
    if not clips:
        add("fail", "footage", "No clips found in the folder.")
        return out
    body = [t for t in plan["timeline"] if t["role"] != "endcard"]
    if sum(t["length"] for t in body) < 3:
        add("fail", "footage", "Less than 3 seconds of usable footage after cutting dead air.")
    else:
        add("pass", "footage", f"{len(clips)} clip(s), {sum(t['length'] for t in body):.1f}s used.")
    short = min(frame["width"], frame["height"])
    soft = [c["id"] for c in clips if min(c["width"], c["height"]) < short * 0.95]
    if soft:
        add("warn", "resolution", f"{len(soft)} clip(s) are below {short}p and will be upscaled (can look soft).")
    else:
        add("pass", "resolution", f"All clips are at least {short}p.")
    rates = sorted({round(float(c["fps"])) for c in clips})
    style = plan.get("style") or {}
    if style.get("slowmo"):
        add("pass", "slow motion", f"{len(style['slowmo'])} hero shot(s) in real slow motion from 60fps footage.")
    elif max(rates) < 50 and opts.style in ("cinematic", "dynamic", "aesthetic"):
        add("warn", "slow motion", "No 60fps clips, so no slow motion (it would look choppy). Film at 60fps for it.")
    if len(rates) > 1:
        add("warn", "frame rate", f"Mixed frame rates {rates}: everything is conformed to {frame['fps']}fps.")
    music = plan.get("music") or {}
    if opts.music and not music.get("file"):
        add("fail", "music licence", "Music is on but this brand has no licensed track.")
    elif opts.music:
        add("pass", "music licence", f"Licensed track: {music['file']}.")
    if (opts.sound or {}).get("asmr") and not any(c.get("has_audio") for c in clips):
        add("warn", "sound", "ASMR is on but the clips have no sound.")
    if opts.end_card:
        add("pass" if brand.cta else "fail", "end card", f"CTA: {brand.cta}" if brand.cta else "No CTA set.")
    if not opts.protect_colors and opts.adjust:
        add("warn", "product colours", "Product-colour protection is off: check sneakers, clothes and gold "
                                       "still look like the real thing.")
    big = [k for k, v in (opts.adjust or {}).items() if k in ("saturation", "temperature") and abs(float(v)) > 40]
    if big:
        add("warn", "product colours", f"Strong {', '.join(big)} change can shift real product colours.")
    if opts.engine == "resolve":
        add("warn", "engine", "DaVinci Resolve renders only with Resolve Studio (scripting); the free version "
                              "cannot be driven. Looks, transitions and sound are still added by the free engine.")
    else:
        add("pass", "engine", "Free engine (ffmpeg) renders this reel.")
    lg = plan.get("length") or {}
    if lg and not lg.get("within_tolerance", True):
        add("warn", "length", f"Edit is {lg.get('actual')}s vs {lg.get('target')}s target.")
    return out


def failed(results: list[dict[str, str]]) -> list[dict[str, str]]:
    return [r for r in results if r["level"] == "fail"]
