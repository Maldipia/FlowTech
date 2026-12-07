from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))


def _has_flite() -> bool:
    if not shutil.which("ffmpeg"):
        return False
    out = subprocess.run(["ffmpeg", "-hide_banner", "-filters"], capture_output=True, text=True).stdout
    return " flite " in out


@pytest.fixture(scope="session")
def sb_samples(tmp_path_factory) -> Path:
    """Synthetic SoleBlessing clips. Pia's real clips in samples/sb/ are used
    instead when present (FLOW_REAL_SAMPLES=1)."""
    import os
    real = ROOT / "samples" / "sb"
    if os.environ.get("FLOW_REAL_SAMPLES") and (any(real.glob("*.mp4")) or any(real.glob("*.mov"))):
        return real
    if not _has_flite():
        pytest.skip("ffmpeg with flite is needed to synthesize sample clips")
    import make_samples
    d = tmp_path_factory.mktemp("sb_synthetic")
    make_samples.make(d)
    return d


@pytest.fixture
def runs(tmp_path) -> Path:
    return tmp_path / "runs"
