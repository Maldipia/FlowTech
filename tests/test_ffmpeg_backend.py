"""The free render engine (Pia's default): unit checks of the ffmpeg graph,
plus a real end-to-end render of the synthetic SoleBlessing clips."""

import csv
import json
import subprocess
from pathlib import Path

import pytest

from tygflow import config, ffmpeg_backend as fb, media
from tygflow.errors import FlowError
from tygflow.pipeline import run


def _plan(tmp_path, grade=None, has_audio=True):
    return {
        "frame": {"width": 1080, "height": 1920, "fps": 30},
        "clips": [{"id": "c01", "path": "/c/1.mp4", "has_audio": has_audio},
                  {"id": "c02", "path": "/c/2.mp4", "has_audio": True}],
        "timeline": [
            {"clip_id": "c02", "role": "hook", "src_in": 1.0, "src_out": 4.0},
            {"clip_id": "c01", "role": "body", "src_in": 0.5, "src_out": 2.0},
            {"clip_id": "endcard", "role": "endcard", "src_in": 0, "src_out": 2.5}],
        "grade": grade or {"mode": "natural", "cdl": {"c01": {"Slope": "1.1 1.0 0.9"},
                                                     "c02": {"Slope": "1 1 1"}}},
        "end_card": {"seconds": 2.5},
        "render": {"path": str(tmp_path / "out.mp4")},
    }


def test_graph_hook_first_grade_crop_and_endcard(tmp_path):
    cmd = fb.build_cmd(_plan(tmp_path), Path("/e/endcard.mp4"), tmp_path / "out.mp4")
    inputs = [cmd[i + 1] for i, x in enumerate(cmd) if x == "-i"]
    assert inputs == ["/c/2.mp4", "/c/1.mp4", "/e/endcard.mp4"]           # hook, body, end card
    ss = [cmd[i + 1] for i, x in enumerate(cmd) if x == "-ss"]
    assert ss == ["1.000", "0.500"]
    graph = cmd[cmd.index("-filter_complex") + 1]
    assert "colorchannelmixer=rr=1.1:gg=1.0:bb=0.9" in graph
    assert graph.count("crop=1080:1920") == 3
    assert "concat=n=3:v=1:a=1" in graph
    # the end card is never colour graded
    assert "[2:v]colorchannelmixer" not in graph


def test_brand_lut_referenced_by_bare_name(tmp_path):
    cmd = fb.build_cmd(_plan(tmp_path, {"mode": "brand", "lut": "/x/grade.cube"}), None,
                       tmp_path / "o.mp4", lut_name="grade.cube")
    graph = cmd[cmd.index("-filter_complex") + 1]
    assert graph.count("lut3d=file=grade.cube") == 2 and "/x/" not in graph


def test_silent_clip_gets_generated_audio(tmp_path):
    cmd = fb.build_cmd(_plan(tmp_path, has_audio=False), None, tmp_path / "o.mp4")
    assert any("anullsrc" in x for x in cmd)


def test_missing_lut_and_failed_render_leave_nothing(tmp_path):
    with pytest.raises(FlowError) as e:
        fb.FFmpegBackend().build(_plan(tmp_path, {"mode": "brand", "lut": str(tmp_path / "no.cube")}), None)
    assert e.value.step == "grade"
    with pytest.raises(FlowError) as e:       # inputs don't exist → ffmpeg fails
        fb.FFmpegBackend().build(_plan(tmp_path), None)
    assert e.value.step == "render" and not (tmp_path / "out.mp4").exists()


def test_tool_prefers_env_dir(tmp_path, monkeypatch):
    (tmp_path / "ffmpeg").write_text("")
    monkeypatch.setenv("FLOW_FFMPEG_DIR", str(tmp_path))
    assert media.tool("ffmpeg") == str(tmp_path / "ffmpeg")
    assert media.fix(["ffmpeg", "-v"])[0] == str(tmp_path / "ffmpeg")


@pytest.mark.parametrize("length,grade", [(15, "natural"), (30, "leave")])
def test_real_render_on_sb_samples(sb_samples, runs, length, grade):
    """Section 9 test 3, on the free engine: real file, verified by ffprobe."""
    res = run(config.RunOptions(brand="sb", clips_dir=sb_samples, out_dir=runs, length=length, grade=grade),
              dry_run=False, log_to_sheet=False)
    assert res["status"] == "success", res.get("error")
    v = res["verify"]
    assert (v["width"], v["height"], v["fps"]) == (1080, 1920, 30.0)
    assert abs(v["duration"] - length) <= length * 0.10
    assert v["has_audio"]
    out = Path(res["output"])
    assert out.name.endswith("_final.mp4")
    plan = json.loads((out.parent / "plan.json").read_text())
    assert plan["captions"]["enabled"] and (out.parent / "captions.ass").exists()
    # end card at the end: last frame is the brand end-card background (#111111)
    end = plan["length"]["actual"] - 0.5
    rgb = media.mean_rgb(out, end)
    assert max(rgb) < 0.35            # dark SB card, not colourful test footage
    row = list(csv.DictReader(open(runs / "flow_log.csv")))[-1]
    assert row["status"] == "success" and row["output_path"] == str(out)
