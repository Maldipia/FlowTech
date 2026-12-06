"""End card: the brand's own template if present, else a generated clip
(brand colour + CTA + optional logo) rendered with ffmpeg."""

from __future__ import annotations

from pathlib import Path

from . import media
from .config import Brand


def build_cmd(brand: Brand, out: Path, width: int, height: int, fps: float, seconds: float,
              text_file: Path) -> list[str]:
    ec = brand["end_card"]
    bg = ec.get("background", brand["accent"]).lstrip("#")
    fg = ec.get("text_color", "#FFFFFF").lstrip("#")
    font = brand.caption_style.get("font", "Sans")
    text = brand.cta or brand.name
    # fit the longest line into 85% of the width (~0.55 em per char)
    longest = max((len(x) for x in text.splitlines()), default=1)
    size = max(36, min(width // 12, int(width * 0.85 / (0.55 * longest))))
    cmd = ["ffmpeg", "-y", "-hide_banner", "-v", "error",
           "-f", "lavfi", "-i", f"color=c=0x{bg}:s={width}x{height}:r={fps}:d={seconds}",
           "-f", "lavfi", "-i", f"anullsrc=r=48000:cl=stereo:d={seconds}"]
    logo = brand.logo_path
    draw = (f"drawtext=font='{font}':textfile='{text_file.as_posix()}':fontcolor=0x{fg}:"
            f"fontsize={size}:x=(w-text_w)/2:y=(h-text_h)/2:line_spacing=12")
    if logo and logo.exists():
        cmd += ["-i", str(logo)]
        vf = (f"[2:v]scale={width // 3}:-1[lg];[0:v][lg]overlay=(W-w)/2:H*0.22[bg];"
              f"[bg]{draw}[v]")
    else:
        vf = f"[0:v]{draw}[v]"
    cmd += ["-filter_complex", vf, "-map", "[v]", "-map", "1:a", "-t", f"{seconds}",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(out)]
    return cmd


def make(brand: Brand, out_dir: Path, width: int, height: int, fps: float) -> Path:
    tpl = brand.end_card_template
    if tpl and tpl.exists():
        return tpl
    out_dir.mkdir(parents=True, exist_ok=True)
    text_file = out_dir / "endcard.txt"
    text_file.write_text(brand.cta or brand.name, encoding="utf-8")
    out = out_dir / "endcard.mp4"
    media.run(build_cmd(brand, out, width, height, fps, float(brand["end_card"].get("seconds", 2.5)),
                        text_file), "endcard")
    return out
