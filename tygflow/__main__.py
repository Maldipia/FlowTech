"""CLI: python -m tygflow {run,doctor,check-post,brands}"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

from . import config, copyrules, media
from .errors import FlowError


def _run(a) -> int:
    from .pipeline import run
    opts = config.RunOptions(
        brand=a.brand, clips_dir=Path(a.clips).resolve(), style=a.style, grade=a.grade, format=a.format,
        length=a.length, captions=not a.no_captions, end_card=not a.no_end_card,
        auto_hook=not a.no_auto_hook, cut_silence=not a.no_silence_cut, after_render=a.after_render,
        out_dir=Path(a.out).resolve() if a.out else None, engine=a.engine)
    res = run(opts, dry_run=a.dry_run, log_to_sheet=a.log_sheet)
    print(json.dumps(res, indent=2, ensure_ascii=False, default=str))
    return 0 if res["status"] in ("success", "dry-run") else 1


def _doctor(a) -> int:
    from . import env
    report = {"os": env.os_name(), "python": sys.version.split()[0],
              "ffmpeg": bool(shutil.which(media.tool("ffmpeg"))),
              "ffprobe": bool(shutil.which(media.tool("ffprobe"))), "ffmpeg_path": media.tool("ffmpeg")}
    try:
        import faster_whisper  # noqa: F401
        report["faster_whisper"] = True
    except ImportError:
        report["faster_whisper"] = False
    report["paths"] = env.resolve_paths()
    report["python_ok"] = sys.version_info >= (3, 10)
    report["engine"] = a.engine
    checks = [report["python_ok"], report["ffmpeg"], report["ffprobe"], report["faster_whisper"]]
    if a.engine == "resolve":
        try:
            from .resolve_bridge import ResolveBridge
            report["resolve"] = ResolveBridge(env.connect()).doctor()
        except FlowError as exc:
            report["resolve"] = {"ok": False, "error": str(exc)}
        checks.append(report["resolve"].get("ok"))
    else:
        report["ffmpeg_filters"] = _ffmpeg_filters()
        checks.append(all(report["ffmpeg_filters"].values()))
    ok = all(checks)
    report["ok"] = ok
    print(json.dumps(report, indent=2, default=str))
    return 0 if ok else 1


def _ffmpeg_filters() -> dict[str, bool]:
    import subprocess
    try:
        out = subprocess.run([media.tool("ffmpeg"), "-hide_banner", "-filters"], capture_output=True, text=True).stdout
    except FileNotFoundError:
        out = ""
    return {f: f" {f} " in out for f in ("ass", "lut3d", "colorchannelmixer", "drawtext", "silencedetect")}


def _check_post(a) -> int:
    rules = config.load_platforms().platforms
    text = Path(a.file).read_text(encoding="utf-8") if a.file else sys.stdin.read()
    problems = copyrules.check_post(a.platform, rules, text, title=a.title)
    print(json.dumps({"platform": a.platform, "ok": not problems, "problems": problems}, indent=2))
    return 0 if not problems else 1


def _brands(a) -> int:
    out = []
    for bid in config.BRAND_IDS:
        try:
            b = config.load_brand(bid)
            out.append({"id": bid, "name": b.name, "cta": b.cta, "lut": bool(b.lut_path and b.lut_path.exists()),
                        "sheet": bool(b.sheet_id), "grade_preset": b["grade"]["preset"]})
        except FlowError as exc:
            out.append({"id": bid, "error": str(exc)})
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0


def _ui(a) -> int:
    from .ui.server import serve
    serve(port=a.port, open_browser=not a.no_browser)
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="tygflow")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="edit a clip folder for a brand")
    r.add_argument("--brand", required=True, choices=config.BRAND_IDS)
    r.add_argument("--clips", required=True)
    r.add_argument("--style", default="hook_first", choices=["hook_first", "product_showcase", "talking_head"])
    r.add_argument("--grade", default="natural", choices=list(config.GRADE_MODES))
    r.add_argument("--format", default="9:16", choices=["9:16", "4:5", "1:1", "16:9"])
    r.add_argument("--length", type=int, default=30, choices=[15, 30, 45, 60])
    r.add_argument("--no-captions", action="store_true")
    r.add_argument("--no-end-card", action="store_true")
    r.add_argument("--no-auto-hook", action="store_true")
    r.add_argument("--no-silence-cut", action="store_true")
    r.add_argument("--after-render", default="export", choices=["export", "metricool"])
    r.add_argument("--engine", default="ffmpeg", choices=["ffmpeg", "resolve"],
                   help="ffmpeg = free, fully automatic (default); resolve = needs DaVinci Resolve Studio")
    r.add_argument("--out", help="runs folder (default tyg-flow/runs)")
    r.add_argument("--dry-run", action="store_true", help="build plan.json only, never touch Resolve")
    r.add_argument("--log-sheet", action="store_true", default=None,
                   help="also log dry runs to the brand Sheet (live runs always do)")
    r.set_defaults(fn=_run)
    d = sub.add_parser("doctor", help="check prerequisites and the Resolve API")
    d.add_argument("--engine", default="ffmpeg", choices=["ffmpeg", "resolve"])
    d.set_defaults(fn=_doctor)
    c = sub.add_parser("check-post", help="check post copy against platform limits")
    c.add_argument("--platform", required=True)
    c.add_argument("--file")
    c.add_argument("--title")
    c.set_defaults(fn=_check_post)
    b = sub.add_parser("brands", help="show brand config status")
    b.set_defaults(fn=_brands)
    u = sub.add_parser("ui", help="open the dashboard in your browser")
    u.add_argument("--port", type=int, default=8765)
    u.add_argument("--no-browser", action="store_true")
    u.set_defaults(fn=_ui)
    a = p.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
