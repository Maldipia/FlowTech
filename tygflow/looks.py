"""Per-brand colour looks (ffmpeg filters, applied after the shot-matching CDL).

Each brand sells through a different feeling, so each gets its own grade
instead of one universal look. These are starting points; a real brand LUT
(grade: brand) still overrides them when Pia drops one in.
"""

from __future__ import annotations

LOOKS: dict[str, dict[str, str]] = {
    "bold_street": {          # SoleBlessing: bold contrast, rich blacks, crisp product detail
        "label": "Bold street",
        "filter": "eq=contrast=1.14:saturation=1.08:gamma=0.96,"
                  "colorbalance=rs=-0.02:bs=0.03,"
                  "unsharp=5:5:0.55:5:5:0",
    },
    "champagne": {            # The Gold Blessing: warm highlights, champagne tones, soft
        "label": "Champagne",
        "filter": "eq=contrast=1.04:saturation=0.94:brightness=0.015,"
                  "colorbalance=rm=0.03:gm=0.015:bm=-0.03:rh=0.06:gh=0.03:bh=-0.05",
    },
    "garden_warm": {          # YANI: natural greens, warm sunlight, inviting food and skin tones
        "label": "Garden warm",
        "filter": "eq=contrast=1.03:saturation=1.07:gamma=1.02,"
                  "colorbalance=rs=0.01:gs=0.02:bs=-0.02:rm=0.04:gm=0.02:bm=-0.04:rh=0.04:bh=-0.04",
    },
    "editorial": {            # AST3R: editorial contrast, fashion-forward muted colour
        "label": "Editorial",
        "filter": "eq=contrast=1.12:saturation=0.84:gamma=0.98,"
                  "colorbalance=rs=-0.02:bs=0.04:rh=0.03:bh=-0.02",
    },
    "bright_clean": {         # Must Have Corner: bright, clean, accurate product colour
        "label": "Bright & clean",
        "filter": "eq=contrast=1.03:saturation=1.04:brightness=0.025:gamma=1.04,"
                  "unsharp=5:5:0.35:5:5:0",
    },
    "earthy": {               # Luntian: earthy greens, warm wood, natural cinematic tones
        "label": "Earthy",
        "filter": "eq=contrast=1.05:saturation=0.92,"
                  "colorbalance=rs=0.02:gs=0.02:bs=-0.03:rm=0.04:gm=0.02:bm=-0.05:rh=0.03:bh=-0.03",
    },
}

# Pia's general-purpose presets (any brand can use them; brand looks above stay the default)
LOOKS.update({
    "natural_commercial": {"label": "Natural commercial",
                           "filter": "eq=contrast=1.04:saturation=1.02"},
    "warm_cinematic": {"label": "Warm cinematic",
                       "filter": "eq=contrast=1.07:saturation=0.95:gamma=0.98,"
                                 "colorbalance=rs=-0.02:bs=0.03:rm=0.04:bm=-0.03:rh=0.06:bh=-0.05"},
    "luxury_champagne": {"label": "Luxury champagne", "filter": LOOKS["champagne"]["filter"]},
    "forest_green": {"label": "Forest green",
                     "filter": "eq=contrast=1.06:saturation=0.95,"
                               "colorbalance=rs=-0.01:gs=0.03:bs=-0.01:gm=0.03:rh=0.03:bh=-0.03"},
    "moody_dark": {"label": "Moody dark",
                   "filter": "eq=contrast=1.15:saturation=0.82:brightness=-0.035:gamma=0.93,"
                             "colorbalance=rs=-0.03:bs=0.05:rh=0.03"},
    "clean_editorial": {"label": "Clean editorial",
                        "filter": "eq=contrast=1.08:saturation=0.9:brightness=0.01,colorbalance=bs=0.02"},
    "film_inspired": {"label": "Film inspired",
                      "filter": "eq=contrast=1.06:saturation=0.86:gamma=0.98,"
                                "colorbalance=rs=-0.03:bs=0.05:rh=0.05:bh=-0.04"},
})
BRAND_LOOKS = ("bold_street", "champagne", "garden_warm", "editorial", "bright_clean", "earthy")
PRESETS = tuple(k for k in LOOKS if k not in BRAND_LOOKS)

# Fine-tune sliders, each -100..100 (0 = untouched)
ADJUSTMENTS = ("exposure", "contrast", "saturation", "temperature", "highlights", "shadows", "vignette", "grain")


def adjust_filter(adjust: dict[str, float] | None, *, protect: bool = True) -> str | None:
    """Slider values → one ffmpeg chain. With protect on (default), colour moves
    are gentle: saturation uses vibrance (leaves already-strong product colours
    alone) and temperature is limited and half-mixed, so sneakers, clothes and
    gold keep their real colour."""
    a = {k: max(-100.0, min(100.0, float(v))) for k, v in (adjust or {}).items() if k in ADJUSTMENTS and v}
    if not a:
        return None
    out = []
    eq = []
    if a.get("exposure"):
        eq.append(f"brightness={a['exposure'] * 0.0015:.4f}")
    if a.get("contrast"):
        eq.append(f"contrast={1 + a['contrast'] * 0.003:.4f}")
    if a.get("saturation") and not protect:
        eq.append(f"saturation={1 + a['saturation'] * 0.006:.4f}")
    if eq:
        out.append("eq=" + ":".join(eq))
    if a.get("saturation") and protect:
        out.append(f"vibrance=intensity={a['saturation'] * 0.006:.4f}")
    if a.get("temperature"):              # + = warmer (lower Kelvin light)
        span, mix = (1200, 0.5) if protect else (2500, 1.0)
        out.append(f"colortemperature=temperature={6500 - a['temperature'] / 100 * span:.0f}:mix={mix}:pl=1")
    if a.get("highlights") or a.get("shadows"):
        sh = 0.25 + a.get("shadows", 0) * 0.0008
        hi = 0.75 + a.get("highlights", 0) * 0.0008
        out.append(f"curves=all='0/0 0.25/{sh:.4f} 0.75/{hi:.4f} 1/1'")
    if a.get("vignette", 0) > 0:
        out.append(f"vignette=angle={0.15 + a['vignette'] / 100 * 0.55:.3f}")
    if a.get("grain", 0) > 0:
        out.append(f"noise=alls={a['grain'] * 0.12:.1f}:allf=t+u")
    return ",".join(out)


# film texture on top of a look for the cinematic grade
FILM_TEXTURE = "vignette=angle=PI/5,noise=alls=4:allf=t+u"
# used by the cinematic grade when a brand has no look of its own
FILM_LOOK = ("eq=contrast=1.06:saturation=0.86:gamma=0.98,"
             "colorbalance=rs=-0.03:bs=0.05:rh=0.05:bh=-0.04,"   # cool shadows, warm highlights
             + FILM_TEXTURE)
# aesthetic style: lifted blacks, gentle contrast, light glow
SOFT_LOOK = ("eq=contrast=0.93:saturation=0.93:brightness=0.02,"
             "split[sa][sb];[sb]gblur=sigma=12[sg];[sa][sg]blend=all_mode=screen:all_opacity=0.18")


def look_filter(name: str | None) -> str | None:
    return LOOKS[name]["filter"] if name in LOOKS else None


def label(name: str | None) -> str | None:
    return LOOKS[name]["label"] if name in LOOKS else None
