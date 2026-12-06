"""End-to-end run (render engine: free ffmpeg by default, or Resolve Studio) with the error handler: every run logs a row, success or
fail, with the step name; failures leave Resolve clean."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from . import endcard, plan as plan_mod, render, sheets_log
from .config import RunOptions, load_brand, load_platforms, project_root, validate_run
from .errors import FlowError, step


def run(opts: RunOptions, *, dry_run: bool, analyzers: plan_mod.Analyzers | None = None,
        bridge_factory: Callable[[], Any] | None = None, sheet_appender=None,
        log_to_sheet: bool | None = None, progress: Callable[[str], None] | None = None) -> dict[str, Any]:
    say = progress or (lambda msg: None)
    runs_root = opts.out_dir or (project_root() / "runs")
    run_id = plan_mod.new_run_id(opts.brand, runs_root)
    brand = None
    the_plan: dict[str, Any] | None = None
    result: dict[str, Any] = {"run_id": run_id, "status": "failed", "dry_run": dry_run}
    status, failed_step, err, output = "failed", "", "", ""
    try:
        with step("config"):
            rules = load_platforms()
            brand = load_brand(opts.brand)
            validate_run(opts, brand, rules)
        say("Checking settings")
        the_plan = plan_mod.build(opts, brand, rules, analyzers=analyzers, dry_run=dry_run, run_id=run_id,
                                  progress=say)
        problems = plan_mod.validate_plan(the_plan)
        if problems:
            raise FlowError("plan", "; ".join(problems))
        result["plan_path"] = str(Path(the_plan["out_dir"]) / "plan.json")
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
            result["project"] = built["project"]
            rendered = Path(built["render_path"])
            final = rendered
            if the_plan["captions"]["enabled"]:
                say("Burning in captions")
                final = render.burn_captions(rendered, Path(the_plan["captions"]["ass"]),
                                             Path(the_plan["render"]["final"]))
            say("Checking the final file")
            result["verify"] = render.verify(final, width=f["width"], height=f["height"], fps=f["fps"],
                                             target=float(opts.length),
                                             tolerance=rules.cut["length_tolerance"])
            output = str(final)
            status = "success"
    except FlowError as exc:
        failed_step, err = exc.step, str(exc)
        result["error"] = {"step": exc.step, "message": exc.message, "hint": exc.hint}
    except Exception as exc:  # noqa: BLE001 — the error handler must catch everything
        failed_step, err = "unknown", f"{type(exc).__name__}: {exc}"
        result["error"] = {"step": "unknown", "message": err, "hint": None}
    finally:
        say("Logging the run")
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
