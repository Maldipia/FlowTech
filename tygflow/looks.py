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
