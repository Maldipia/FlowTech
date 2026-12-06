"""Grade decisions. 'natural' = gray-world white balance + exposure normalize
per clip (also matches shots from different phones); 'brand' = brand LUT."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from . import media

TARGET_MID = 0.42
WB_CLAMP = (0.8, 1.25)
EXPO_CLAMP = (0.8, 1.3)


def _clamp(x: float, lo_hi: tuple[float, float]) -> float:
    return max(lo_hi[0], min(lo_hi[1], x))


def natural_cdl(rgb: tuple[float, float, float]) -> dict[str, str]:
    r, g, b = (max(c, 1e-3) for c in rgb)
    gray = (r + g + b) / 3
    expo = _clamp(TARGET_MID / gray, EXPO_CLAMP)
    slope = [round(_clamp(gray / c, WB_CLAMP) * expo, 4) for c in (r, g, b)]
    return {"NodeIndex": "1", "Slope": " ".join(map(str, slope)), "Offset": "0 0 0",
            "Power": "1 1 1", "Saturation": "1"}


def sample_rgb(path: Path, duration: float,
               sampler: Callable[[Path, float], tuple[float, float, float]] = media.mean_rgb
               ) -> tuple[float, float, float]:
    pts = [duration * f for f in (0.25, 0.5, 0.75)]
    samples = [sampler(path, t) for t in pts]
    return tuple(sum(s[i] for s in samples) / len(samples) for i in range(3))  # type: ignore[return-value]
