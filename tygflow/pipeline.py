"""End-to-end run (render engine: free ffmpeg by default, or Resolve Studio) with the error handler: every run logs a row, success or
fail, with the step name; failures leave Resolve clean."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

import dataclasses
import json
import subprocess
import time

from . import endcard, extras, plan as plan_mod, postcopy, publish, qc, render, sheets_log, sound, timeline_export
from .config import RunOptions, load_brand, load_platforms, project_root, validate_run
from .errors import FlowError, step


def run(opts: RunOptions, *, dry_run: bool, analyzers: plan_mod.Analyzers | None = None,
        bridge_factory: Callable[[], Any] | None = None, sheet_appender=None,
        log_to_sheet: bool | None = None, progress: Callable[[str], None] | None = None,
        n8n_client_factory=None, broll_provider=None, broll_client=None,
        broll_use_claude: bool | None = None) -> dict[str, Any]:
    say = progress or (lambda msg: None)
    runs_root = opts.out_dir or (project_root() / "runs")
    run_id = plan_mod.new_run_id(opts.brand, runs_root)
    brand = None
    the_plan: dict[str, Any] | None = None
    result: dict[str, Any] = {"run_id": run_id, "status": "failed", "dry_run": dry_run}
    status, failed_step, err, output = "failed", "", "", ""
    t0 = time.time()
    timings: dict[str, float] = {}
    engine_used = None

    def tick(name: str) -> None:
        timings[name] = round(time.time() - t0, 2)
    try:
        with step("config"):
            rules = load_platforms()
            brand = load_brand(opts.brand)
            validate_run(opts, brand, rules)
        say("Checking settings")
        ai_note = None
        if opts.ai_broll:
            from . import broll, ingest
            try:
                with step("ai_broll"):
                    result["ai_broll"] = broll.run_step(
                        brand, count=opts.ai_broll, tier=opts.ai_broll_tier, seconds=opts.ai_broll_seconds,
                        idea=opts.ai_broll_idea, image_path=opts.ai_broll_image, budget_php=opts.ai_broll_budget,
                        dry_run=dry_run, shots=opts.ai_broll_shots, provider=broll_provider, client=broll_client,
                        use_claude=broll_use_claude, progress=say, probe=lambda p: ingest.probe(p, 1))
                ab = result["ai_broll"]
                opts = dataclasses.replace(opts, extra_clips=[Path(c["path"]) for c in ab["clips"]])
                if dry_run:
                    ai_note = (f"AI b-roll preview: {len(ab['shots'])} Wan 2.2 shot(s) would cost about "
                               f"₱{ab['estimate']['php_total']:.0f} (nothing spent on a dry run)")
                else:
                    ai_note = (f"AI b-roll: {len(ab['clips'])} Wan 2.2 clip(s) cut in, ₱{ab['spent_php']:.0f} spent"
                               + (f", {ab.get('reused')} reused" if ab.get("reused") else ""))
            except FlowError as exc:      # the edit still runs with her real footage
                result["ai_broll"] = {"error": {"message": exc.message, "hint": exc.hint}}
                ai_note = f"AI b-roll skipped: {exc.message}" + (f" ({exc.hint})" if exc.hint else "")
        the_plan = plan_mod.build(opts, brand, rules, analyzers=analyzers, dry_run=dry_run, run_id=run_id,
                                  progress=say)
        if ai_note:
            the_plan.setdefault("warnings", []).append(ai_note)
        problems = plan_mod.validate_plan(the_plan)
        if problems:
            raise FlowError("plan", "; ".join(problems))
        result["plan_path"] = str(Path(the_plan["out_dir"]) / "plan.json")
        tick("plan")
        with step("qc"):
            result["qc"] = qc.check(the_plan, opts, brand)
            bad = qc.failed(result["qc"])
            if bad:
                raise FlowError("qc", "; ".join(f"{b['check']}: {b['message']}" for b in bad),
                                hint="fix these before rendering")
        with step("timeline_export"):     # for the free DaVinci Resolve: File > Import > Timeline
            result["timeline_files"] = timeline_export.export(
                the_plan, Path(the_plan["out_dir"]), music_path=(the_plan.get("music") or {}).get("path"))
        if dry_run:
            status = "dry-run"
        else:
            f = the_plan["frame"]
            out_dir = Path(the_plan["out_dir"])
            ec_path = None
            if opts.end_card:
                say("Making the end card")
                ec_path = endcard.make(brand, out_dir, f["width"], f["height"], f["fps"])
            with step("engine"):
                if bridge_factory is not None:
                    bridge = bridge_factory()
                elif opts.engine == "resolve":
                    from .resolve_bridge import connect_bridge
                    bridge = connect_bridge()
                else:
                    from .ffmpeg_backend import FFmpegBackend
                    bridge = FFmpegBackend()
            say("Rendering the video")
            built = bridge.build(the_plan, ec_path)
            engine_used = getattr(bridge, "name", opts.engine)
            tick("render")
            result["project"] = built["project"]
            rendered = Path(built["render_path"])
            final = rendered
            if the_plan["captions"]["enabled"]:
                say("Burning in captions")
                final = render.burn_captions(rendered, Path(the_plan["captions"]["ass"]),
                                             Path(the_plan["render"]["final"]))
            snd = sound.settings(opts.sound)
            if sound.needed(opts.music, snd):
                say("Mixing music and sound design")
                with step("sound"):
                    track_path = None
                    if opts.music:
                        tracks, _ = extras.licensed_tracks(brand)
                        chosen = (the_plan.get("music") or {}).get("file") or opts.music_track
                        track = extras.pick_track(tracks, run_id, chosen)
                        result["music"] = {k: track.get(k) for k in ("file", "title", "source", "license", "proof")}
                        track_path = Path(track["path"])
                    final, result["sound"] = sound.apply(final, out_dir / f"{run_id}_mix.mp4", the_plan, brand,
                                                         snd, track_path)
            if opts.intro:
                say("Adding the brand intro")
                final = extras.add_intro(brand, final, out_dir / f"{run_id}_post.mp4",
                                         f["width"], f["height"], f["fps"])
            tick("finishing")
            say("Checking the final file")
            result["verify"] = render.verify(final, width=f["width"], height=f["height"], fps=f["fps"],
                                             target=float(the_plan["length"]["target"]),
                                             tolerance=rules.cut["length_tolerance"])
            output = str(final)
            status = "success"
        if opts.write_post:
            say("Writing the post caption")
            with step("post_copy"):
                slot = opts.slot or postcopy.slot_from_label(brand.raw.get("default_slot"))
                post = postcopy.compose(brand, rules, slot=slot, run_id=run_id,
                                        hook_text=(the_plan.get("hook") or {}).get("text"))
                result["post"] = {**postcopy.write(post, Path(the_plan["out_dir"])), "slot": slot,
                                  "problems": post["problems"]}
        if opts.queue_post and not dry_run:
            say("Queueing the post")
            copy = postcopy.load_copy(brand)
            result["queued"] = publish.queue_post(
                brand_id=brand.id, run_id=run_id, video=Path(output), post=post, runs_root=runs_root,
                post_time=str(copy.get("post_time", "19:00")), tz=copy.get("timezone", "Asia/Manila"),
                client_factory=n8n_client_factory)
    except FlowError as exc:
        status = "failed"
        failed_step, err = exc.step, str(exc)
        result["error"] = {"step": exc.step, "message": exc.message, "hint": exc.hint}
    except Exception as exc:  # noqa: BLE001 — the error handler must catch everything
        status = "failed"
        failed_step, err = "unknown", f"{type(exc).__name__}: {exc}"
        result["error"] = {"step": "unknown", "message": err, "hint": None}
    finally:
        say("Logging the run")
        tick("total")
        result["engine_used"] = engine_used
        result["output"] = output
        result["status"] = status
        if the_plan:
            _write_render_log(Path(the_plan["out_dir"]), opts=opts, run_id=run_id, status=status,
                              engine_used=engine_used, timings=timings, result=result, plan=the_plan)
        row = sheets_log.make_row(run_id=run_id, brand=opts.brand, status=status, step=failed_step,
                                  plan=the_plan, output_path=output, error=err)
        to_sheet = (not dry_run) if log_to_sheet is None else log_to_sheet
        result["log"] = sheets_log.log(row, sheet_id=brand.sheet_id if brand else None,
                                       runs_root=runs_root, to_sheet=to_sheet, appender=sheet_appender)
    result["status"] = status
    result["output"] = output
    if the_plan:
        result["warnings"] = the_plan.get("warnings", [])
        result["hook"] = the_plan.get("hook")
        result["length"] = the_plan.get("length")
    return result


def _ffmpeg_version() -> str:
    try:
        from . import media
        out = subprocess.run(media.fix(["ffmpeg", "-version"]), capture_output=True, text=True, timeout=10).stdout
        return out.splitlines()[0] if out else "unknown"
    except Exception:  # noqa: BLE001
        return "unknown"


def _write_render_log(out_dir: Path, *, opts: RunOptions, run_id: str, status: str, engine_used: str | None,
                      timings: dict[str, float], result: dict[str, Any], plan: dict[str, Any]) -> None:
    """render_log.json in the run folder: what really happened, never guessed.
    engine_used is the engine that actually rendered (None = nothing rendered)."""
    settings = {k: (str(v) if isinstance(v, Path) else v) for k, v in dataclasses.asdict(opts).items()}
    log = {"run_id": run_id, "status": status, "engine_requested": opts.engine,
           "engine_used": engine_used, "engine_label": {"ffmpeg": "Free engine (ffmpeg)",
                                                       "resolve": "DaVinci Resolve Studio"}.get(engine_used or "",
                                                                                                 "not rendered"),
           "ffmpeg": _ffmpeg_version(), "timings_s": timings, "settings": settings,
           "qc": result.get("qc"), "output": result.get("output") or None, "verify": result.get("verify"),
           "sound": result.get("sound"), "music": result.get("music"), "error": result.get("error"),
           "ai_broll": result.get("ai_broll"),
           "warnings": plan.get("warnings", [])}
    try:
        (out_dir / "render_log.json").write_text(json.dumps(log, indent=2, ensure_ascii=False, default=str),
                                                 encoding="utf-8")
        result["render_log"] = str(out_dir / "render_log.json")
    except OSError:
        pass
