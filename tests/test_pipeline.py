"""Section 9 tests 2 and 4 (dry run + failure handling), plus a full
non-Resolve end-to-end with a fake Resolve that 'renders' via ffmpeg."""

import csv
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from tygflow import config, plan as plan_mod
from tygflow.pipeline import run

from .fakes import FakeResolve


def opts(clips, runs, **kw):
    d = dict(brand="sb", clips_dir=Path(clips), out_dir=runs)
    d.update(kw)
    return config.RunOptions(**d)


def log_rows(runs):
    return list(csv.DictReader(open(runs / "flow_log.csv", encoding="utf-8")))


@pytest.mark.parametrize("length", [15, 30])
def test_dry_run_on_sb_samples(sb_samples, runs, length):
    res = run(opts(sb_samples, runs, length=length), dry_run=True)
    assert res["status"] == "dry-run", res.get("error")
    plan = json.loads(Path(res["plan_path"]).read_text())
    assert plan_mod.validate_plan(plan) == []
    # hook makes sense: a price / COD / drop moment, opening the edit
    assert plan["timeline"][0]["role"] == "hook"
    assert any(r.startswith(("price", "keyword")) for r in plan["hook"]["reasons"])
    # length within ±10%, end card last, no overlaps
    assert plan["length"]["within_tolerance"], plan["length"]
    assert plan["timeline"][-1]["role"] == "endcard"
    # retake + filler removed from what is said
    assert plan["captions"]["enabled"] and plan["captions"]["cues"] > 3
    srt = Path(plan["captions"]["srt"]).read_text().lower()
    assert " um " not in f" {srt} " and "\num " not in srt
    rows = log_rows(runs)
    assert rows[-1]["status"] == "dry-run" and rows[-1]["brand"] == "sb"


def test_dry_run_is_brand_isolated(sb_samples, runs):
    res = run(opts(sb_samples, runs, brand="tgb"), dry_run=True)
    plan = json.loads(Path(res["plan_path"]).read_text())
    assert plan["brand"]["id"] == "tgb" and plan["brand"]["cta"] == "10% monthly, pwede na!"
    assert "/sb/" not in res["plan_path"]


def test_missing_lut_fails_cleanly_with_logged_step(sb_samples, runs):
    fake = FakeResolve()
    res = run(opts(sb_samples, runs, grade="brand"), dry_run=False, bridge_factory=lambda: None,
              log_to_sheet=False)
    assert res["status"] == "failed" and res["error"]["step"] == "config"
    assert "grade" in res["error"]["hint"] or "LUT" in res["error"]["message"]
    row = log_rows(runs)[-1]
    assert row["status"] == "failed" and row["step"] == "config"
    assert fake.pm.projects == {}                    # Resolve never touched


def test_corrupt_clip_fails_cleanly(sb_samples, runs, tmp_path):
    bad = tmp_path / "clips"
    shutil.copytree(sb_samples, bad)
    (bad / "sb_99_corrupt.mp4").write_bytes(b"\x00garbage" * 500)
    fake = FakeResolve()
    from tygflow.resolve_bridge import ResolveBridge
    res = run(opts(bad, runs), dry_run=False, bridge_factory=lambda: ResolveBridge(fake), log_to_sheet=False)
    assert res["status"] == "failed" and res["error"]["step"] == "ingest"
    assert "sb_99_corrupt.mp4" in res["error"]["message"]
    assert log_rows(runs)[-1]["step"] == "ingest"
    assert fake.pm.projects == {}


def test_resolve_failure_mid_build_cleans_project_and_logs(sb_samples, runs):
    fake = FakeResolve(fail={"AppendToTimeline"})
    from tygflow.resolve_bridge import ResolveBridge
    res = run(opts(sb_samples, runs), dry_run=False,
              bridge_factory=lambda: ResolveBridge(fake, sleep=lambda s: None), log_to_sheet=False)
    assert res["status"] == "failed" and res["error"]["step"] == "append_timeline"
    assert fake.pm.projects == {} and fake.pm.open == set()
    assert log_rows(runs)[-1]["step"] == "append_timeline"


def test_full_run_with_fake_resolve_renders_captions_and_verifies(sb_samples, runs):
    """Everything except Resolve itself: plan → bridge calls → (ffmpeg stands
    in for Resolve's render) → caption burn-in → ffprobe verify → log row."""
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg needed")

    def fake_render(settings):
        out = Path(settings["TargetDir"]) / f"{settings['CustomName']}.mp4"
        plan = json.loads((Path(settings["TargetDir"]) / "plan.json").read_text())
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
                        f"testsrc2=size={settings['FormatWidth']}x{settings['FormatHeight']}:"
                        f"rate={settings['FrameRate']}:duration={plan['length']['actual']}",
                        "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-shortest",
                        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(out)], check=True)

    fake = FakeResolve(render_hook=fake_render)
    from tygflow.resolve_bridge import ResolveBridge
    sent = []
    res = run(opts(sb_samples, runs, length=15), dry_run=False,
              bridge_factory=lambda: ResolveBridge(fake, sleep=lambda s: None),
              sheet_appender=lambda sid, row, creds: sent.append(row), log_to_sheet=True)
    assert res["status"] == "success", res.get("error")
    v = res["verify"]
    assert (v["width"], v["height"], v["fps"]) == (1080, 1920, 30.0)
    assert abs(v["duration"] - 15) <= 1.5
    assert res["output"].endswith("_final.mp4") and Path(res["output"]).exists()
    assert Path(res["output"]).parent.joinpath("endcard.mp4").exists()
    assert log_rows(runs)[-1]["status"] == "success"
    # Sheet row attempted only when a Sheet ID is configured
    assert res["log"]["sheet_error"] or sent
