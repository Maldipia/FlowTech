"""CLI: python -m tygflow {run,batch,watch,post,sheets-setup,doctor,check-post,brands,broll,ui}"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

from . import config, copyrules, media
from .errors import FlowError


def _sound_args(items: list[str]) -> dict:
    out = {}
    for x in items:
        k, v = x.split("=", 1)
        if k in ("whoosh", "impact", "asmr", "ducking"):
            out[k] = v.lower() in ("1", "true", "yes", "on")
        elif k.endswith("_volume"):
            out[k] = int(v)
        else:
            out[k] = v
    return out


def _run(a) -> int:
    from .pipeline import run
    opts = config.RunOptions(
        brand=a.brand, clips_dir=Path(a.clips).resolve(), style=a.style, grade=a.grade, format=a.format,
        length=a.length, captions=not a.no_captions, end_card=not a.no_end_card,
        auto_hook=not a.no_auto_hook, cut_silence=not a.no_silence_cut, after_render=a.after_render,
        out_dir=Path(a.out).resolve() if a.out else None, engine=a.engine, music=a.music,
        music_track=a.music_track, intro=a.intro, letterbox=a.letterbox, slot=a.slot, queue_post=a.queue_post,
        pacing=a.pacing, stabilize=a.stabilize, motion=a.motion, zoom=a.zoom, transition=a.transition,
        transition_intensity=a.transition_intensity, color_preset=a.color_preset,
        adjust={k: float(v) for k, v in (x.split("=", 1) for x in a.adjust)},
        protect_colors=not a.no_protect_colors, sound=_sound_args(a.sound),
        ai_broll=a.ai_broll, ai_broll_tier=a.ai_broll_tier, ai_broll_seconds=a.ai_broll_seconds,
        ai_broll_idea=a.ai_broll_idea, ai_broll_image=Path(a.ai_broll_image).expanduser() if a.ai_broll_image else None,
        ai_broll_budget=a.ai_broll_budget)
    res = run(opts, dry_run=a.dry_run, log_to_sheet=a.log_sheet)
    print(json.dumps(res, indent=2, ensure_ascii=False, default=str))
    return 0 if res["status"] in ("success", "dry-run") else 1


def _base(a) -> dict:
    return {"style": a.style, "grade": a.grade, "length": a.length, "engine": a.engine, "music": a.music,
            "intro": a.intro, "queue_post": a.queue_post, "captions": not a.no_captions,
            "end_card": not a.no_end_card}


def _batch(a) -> int:
    from .batch import batch
    res = batch(Path(a.root).resolve(), base=_base(a), brands=a.brands or None, dry_run=a.dry_run,
                progress=lambda m: print(m, file=sys.stderr))
    print(json.dumps(res, indent=2, ensure_ascii=False, default=str))
    return 0 if not res["failed"] else 1


def _watch(a) -> int:
    from .batch import Watcher, default_inbox, init_inbox
    inbox = Path(a.inbox).expanduser() if a.inbox else default_inbox()
    if not inbox:
        print("No inbox: pass --inbox or set FLOW_INBOX (Drive for desktop: My Drive/Flow Inbox)", file=sys.stderr)
        return 2
    init_inbox(inbox)
    w = Watcher(inbox, base=_base(a), settle=a.settle, progress=lambda m: print(m, file=sys.stderr))
    if a.once:
        w.ready_jobs()          # first look records each folder; the tick then sees it unchanged
        print(json.dumps(w.tick(), indent=2, default=str))
        return 0
    print(f"Watching {inbox} (Ctrl+C to stop)", file=sys.stderr)
    try:
        w.loop(interval=a.interval)
    except KeyboardInterrupt:
        pass
    return 0


def _post(a) -> int:
    from . import postcopy, publish
    from .config import load_brand, project_root
    runs_root = Path(a.out).resolve() if a.out else project_root() / "runs"
    run_dir = runs_root / a.brand / a.run_id
    post = json.loads((run_dir / "post.json").read_text(encoding="utf-8"))
    video = next((run_dir / n for n in (f"{a.run_id}_post.mp4", f"{a.run_id}_music.mp4",
                                        f"{a.run_id}_final.mp4", f"{a.run_id}.mp4") if (run_dir / n).exists()), None)
    if video is None:
        print(f"no rendered video in {run_dir}", file=sys.stderr)
        return 1
    copy = postcopy.load_copy(load_brand(a.brand))
    try:
        entry = publish.queue_post(brand_id=a.brand, run_id=a.run_id, video=video, post=post, runs_root=runs_root,
                                   post_time=str(copy.get("post_time", "19:00")),
                                   tz=copy.get("timezone", "Asia/Manila"), slot=a.slot)
    except FlowError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, indent=2))
        return 1
    print(json.dumps({"ok": True, **entry}, indent=2, ensure_ascii=False))
    return 0


def _sheets_setup(a) -> int:
    from . import sheets_log
    from .config import load_brand
    b = load_brand(a.brand)
    import os
    creds = os.environ.get("FLOW_GOOGLE_SA_JSON") or os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
    if not b.sheet_id or not creds:
        print(json.dumps({"ok": False, "error": "set FLOW_SHEET_ID_%s and FLOW_GOOGLE_SA_JSON" % a.brand.upper()}))
        return 1
    try:
        res = sheets_log.setup(b.sheet_id, creds)
        row = sheets_log.make_row(run_id="setup-check", brand=a.brand, status="dry-run")
        res["test_row"] = sheets_log.log(row, sheet_id=b.sheet_id, runs_root=config.project_root() / "runs")
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}))
        return 1
    print(json.dumps({"ok": not res["test_row"]["sheet_error"], **res}, indent=2))
    return 0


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
    from . import broll
    report["ai_broll_keys"] = {"fal": bool(broll.key_for("quality")), "replicate": bool(broll.key_for("replicate"))}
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


def _broll(a) -> int:
    """Preview (default) or make AI b-roll clips for one brand, without editing a reel."""
    from . import broll
    b = config.load_brand(a.brand)
    image = Path(a.image).expanduser() if a.image else None
    if image and not image.is_file():
        print(json.dumps({"ok": False, "error": f"photo not found: {image}"}))
        return 1
    try:
        res = broll.run_step(b, count=a.count, tier=a.tier, seconds=a.seconds, idea=a.idea, image_path=image,
                             budget_php=a.budget, dry_run=not a.go, seed=a.idea or "", resolution=a.resolution,
                             progress=lambda m: print(m, file=sys.stderr),
                             probe=lambda p: __import__("tygflow.ingest", fromlist=["probe"]).probe(p, 1))
    except FlowError as exc:
        print(json.dumps({"ok": False, "error": exc.message, "hint": exc.hint}, indent=2, ensure_ascii=False))
        return 1
    if not a.go:
        res["next"] = "Looks good? Run the same command with --go to make the clip(s)."
    print(json.dumps({"ok": True, **res}, indent=2, ensure_ascii=False, default=str))
    return 0


def _ui(a) -> int:
    from .ui.server import serve
    serve(port=a.port, open_browser=not a.no_browser)
    return 0


STYLES = ["hook_first", "product_showcase", "cinematic", "dynamic", "aesthetic", "talking_head"]


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="tygflow")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="edit a clip folder for a brand")
    r.add_argument("--brand", required=True, choices=config.BRAND_IDS)
    r.add_argument("--clips", required=True)
    r.add_argument("--style", default="hook_first", choices=STYLES)
    r.add_argument("--grade", default="natural", choices=list(config.GRADE_MODES))
    r.add_argument("--format", default="9:16", choices=["9:16", "4:5", "1:1", "16:9"])
    r.add_argument("--length", type=int, default=30, choices=[10, 15, 30, 45, 60])
    r.add_argument("--no-captions", action="store_true")
    r.add_argument("--no-end-card", action="store_true")
    r.add_argument("--no-auto-hook", action="store_true")
    r.add_argument("--no-silence-cut", action="store_true")
    r.add_argument("--after-render", default="export", choices=["export", "metricool"])
    r.add_argument("--engine", default="ffmpeg", choices=["ffmpeg", "resolve"],
                   help="ffmpeg = free, fully automatic (default); resolve = needs DaVinci Resolve Studio")
    r.add_argument("--letterbox", action="store_true", help="thin cinema bars top and bottom")
    r.add_argument("--pacing", default="style", choices=list(config.PACING),
                   help="smooth = calm, longer shots + dissolves; snappy = quick cuts; style = the style's own")
    r.add_argument("--stabilize", action="store_true", help="steady shaky handheld clips")
    r.add_argument("--motion", default="style", help="smooth_cinematic, dynamic_movement, luxury_slowmo, "
                   "cinematic_travel, fashion_film, natural_lifestyle, static_product (default: the style's)")
    r.add_argument("--zoom", default="style", choices=list(config.INTENSITY), help="push-in amount")
    r.add_argument("--transition", default="style", help="clean_cuts, cross_dissolve, smooth_motion, whip, "
                   "speed_ramp, minimal (default: the style's)")
    r.add_argument("--transition-intensity", default="style", choices=list(config.INTENSITY))
    r.add_argument("--color-preset", help="colour preset (default: the brand's own look)")
    r.add_argument("--adjust", action="append", default=[], metavar="NAME=VALUE",
                   help="fine-tune, -100..100: exposure contrast saturation temperature highlights shadows "
                        "vignette grain (repeatable)")
    r.add_argument("--no-protect-colors", action="store_true", help="allow strong colour shifts")
    r.add_argument("--sound", action="append", default=[], metavar="NAME=VALUE",
                   help="sound design (repeatable): music_volume=60 clip_volume=100 ambience=garden|cafe|rain|wind "
                        "ambience_volume=35 whoosh=1 impact=1 asmr=1 voiceover=/path/vo.m4a ducking=1")
    r.add_argument("--slot", choices=["product", "lifestyle", "promo", "community"],
                   help="post slot for the caption (default: the brand's own)")
    r.add_argument("--ai-broll", type=int, default=0, metavar="N",
                   help="make N AI b-roll clips (Wan 2.2) and cut them in (0-4, needs FAL_KEY)")
    r.add_argument("--ai-broll-tier", default="quality", choices=["quality", "fast", "replicate"])
    r.add_argument("--ai-broll-seconds", type=int, default=5, choices=[5, 6, 7, 8])
    r.add_argument("--ai-broll-idea", help="your words for the AI shots (Claude writes the prompts)")
    r.add_argument("--ai-broll-image", help="your product photo: animate the real product (image-to-video)")
    r.add_argument("--ai-broll-budget", type=float, default=150.0, help="max pesos for AI b-roll per reel")
    r.add_argument("--out", help="runs folder (default tyg-flow/runs)")
    r.add_argument("--dry-run", action="store_true", help="build plan.json only, never touch Resolve")
    r.add_argument("--log-sheet", action="store_true", default=None,
                   help="also log dry runs to the brand Sheet (live runs always do)")
    r.set_defaults(fn=_run)
    def common(x):
        x.add_argument("--style", default="hook_first", choices=STYLES)
        x.add_argument("--grade", default="natural", choices=list(config.GRADE_MODES))
        x.add_argument("--length", type=int, default=30, choices=[10, 15, 30, 45, 60])
        x.add_argument("--engine", default="ffmpeg", choices=["ffmpeg", "resolve"])
        x.add_argument("--music", action="store_true", help="add a licensed music bed")
        x.add_argument("--intro", action="store_true", help="prepend the brand intro clip")
        x.add_argument("--queue-post", action="store_true", help="send to the brand's n8n post queue")
        x.add_argument("--no-captions", action="store_true")
        x.add_argument("--no-end-card", action="store_true")
    for x in (r,):
        x.add_argument("--music", action="store_true", help="add a licensed music bed")
        x.add_argument("--music-track", help="track file or title from the brand's licenses.yaml")
        x.add_argument("--intro", action="store_true", help="prepend the brand intro clip")
        x.add_argument("--queue-post", action="store_true", help="send to the brand's n8n post queue")
    bt = sub.add_parser("batch", help="edit every brand folder under ROOT (ROOT/sb, ROOT/tgb, ...)")
    bt.add_argument("root")
    bt.add_argument("--brands", nargs="*", choices=config.BRAND_IDS)
    bt.add_argument("--dry-run", action="store_true")
    common(bt)
    bt.set_defaults(fn=_batch)
    w = sub.add_parser("watch", help="watch the Drive inbox and edit new clip folders")
    w.add_argument("--inbox", help="default: FLOW_INBOX or Google Drive 'My Drive/Flow Inbox'")
    w.add_argument("--settle", type=float, default=60.0, help="seconds a folder must be unchanged")
    w.add_argument("--interval", type=float, default=30.0)
    w.add_argument("--once", action="store_true", help="one pass, then exit")
    common(w)
    w.set_defaults(fn=_watch)
    po = sub.add_parser("post", help="queue a finished run to the brand's n8n auto-post flow")
    po.add_argument("--brand", required=True, choices=config.BRAND_IDS)
    po.add_argument("--run-id", required=True)
    po.add_argument("--slot", choices=["product", "lifestyle", "promo", "community"])
    po.add_argument("--out")
    po.set_defaults(fn=_post)
    ss = sub.add_parser("sheets-setup", help="create the log tabs in the brand Sheet and write a test row")
    ss.add_argument("--brand", required=True, choices=config.BRAND_IDS)
    ss.set_defaults(fn=_sheets_setup)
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
    ab = sub.add_parser("broll", help="preview or make AI b-roll clips (Wan 2.2) for a brand")
    ab.add_argument("--brand", required=True, choices=config.BRAND_IDS)
    ab.add_argument("--count", type=int, default=1, choices=[1, 2, 3, 4])
    ab.add_argument("--idea", help="your words for the shots")
    ab.add_argument("--image", help="product photo for image-to-video")
    ab.add_argument("--tier", default="quality", choices=["quality", "fast", "replicate"])
    ab.add_argument("--seconds", type=int, default=5, choices=[5, 6, 7, 8])
    ab.add_argument("--resolution", default="720p", choices=["480p", "580p", "720p"])
    ab.add_argument("--budget", type=float, default=150.0, help="max pesos")
    ab.add_argument("--go", action="store_true", help="really make the clips (costs money); default is a preview")
    ab.set_defaults(fn=_broll)
    u = sub.add_parser("ui", help="open the dashboard in your browser")
    u.add_argument("--port", type=int, default=8765)
    u.add_argument("--no-browser", action="store_true")
    u.set_defaults(fn=_ui)
    a = p.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
