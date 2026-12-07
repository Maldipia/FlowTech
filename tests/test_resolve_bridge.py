from pathlib import Path

import pytest

from tygflow import resolve_bridge as rb
from tygflow.errors import ResolveError

from .fakes import FakeResolve


def _plan(tmp_path, grade=None):
    return {
        "run_id": "Flow_sb_20261206_1",
        "brand": {"id": "sb"},
        "frame": {"width": 1080, "height": 1920, "fps": 30},
        "clips": [{"id": "c01", "path": "/c/1.mp4", "fps": 30.0, "width": 1920, "height": 1080},
                  {"id": "c02", "path": "/c/2.mp4", "fps": 60.0, "width": 1080, "height": 1920}],
        "timeline": [
            {"clip_id": "c02", "role": "hook", "src_in": 1.0, "src_out": 4.0, "rec_in": 0, "rec_out": 3},
            {"clip_id": "c01", "role": "body", "src_in": 0.0, "src_out": 2.0, "rec_in": 3, "rec_out": 5},
            {"clip_id": "endcard", "role": "endcard", "src_in": 0, "src_out": 2.5, "rec_in": 5, "rec_out": 7.5}],
        "grade": grade or {"mode": "natural", "cdl": {"c01": {"NodeIndex": "1"}, "c02": {"NodeIndex": "1"}}},
        "end_card": {"seconds": 2.5},
        "render": {"name": "Flow_sb_20261206_1", "format": "mp4", "codec": "H264",
                   "path": str(tmp_path / "Flow_sb_20261206_1.mp4")},
    }


def bridge(fake, **kw):
    return rb.ResolveBridge(fake, sleep=lambda s: None, **kw)


def test_frames_math():
    assert rb.frames(1.0, 4.0, 60) == (60, 239)
    assert rb.frames(0.0, 2.0, 29.97) == (0, 59)


def test_fill_zoom():
    assert rb.fill_zoom(1920, 1080, 1080, 1920) == pytest.approx(3.1605, abs=1e-3)
    assert rb.fill_zoom(1080, 1920, 1080, 1920) == 1.0


def test_build_happy_path_calls_api_in_order(tmp_path):
    fake = FakeResolve()
    out = bridge(fake).build(_plan(tmp_path), Path("/tmp/endcard.mp4"))
    names = [c[0] for c in fake.calls]
    order = ["CreateProject", "SetSetting", "ImportMedia", "CreateEmptyTimeline", "AppendToTimeline",
             "SetCDL", "SetProperty", "SetCurrentRenderFormatAndCodec", "SetRenderSettings",
             "AddRenderJob", "StartRendering", "SaveProject"]
    idx = [names.index(n) for n in order]
    assert idx == sorted(idx)
    settings = {c[1]: c[2] for c in fake.calls if c[0] == "SetSetting"}
    assert settings["timelineResolutionWidth"] == "1080" and settings["timelineResolutionHeight"] == "1920"
    first_append = next(c for c in fake.calls if c[0] == "AppendToTimeline")[1]
    assert first_append[0]["mediaPoolItem"] == "mpi:/c/2.mp4"          # hook first
    assert (first_append[0]["startFrame"], first_append[0]["endFrame"]) == (60, 239)   # 60 fps source
    appends = [c for c in fake.calls if c[0] == "AppendToTimeline"]
    assert appends[-1][1][0]["mediaPoolItem"] == "mpi:/tmp/endcard.mp4"  # end card last
    zooms = [c for c in fake.calls if c[0] == "SetProperty"]
    assert {c[1] for c in zooms} == {"ti1"}            # only the 16:9 clip is reframed
    rs = next(c for c in fake.calls if c[0] == "SetRenderSettings")[1]
    assert (rs["FormatWidth"], rs["FormatHeight"]) == (1080, 1920)
    assert out["render_path"].endswith("Flow_sb_20261206_1.mp4")
    assert "Flow_sb_20261206_1" in fake.pm.projects     # kept for Pia to tweak


def test_brand_lut_copied_and_applied(tmp_path):
    lut = tmp_path / "grade.cube"
    lut.write_text("LUT_3D_SIZE 2\n")
    fake = FakeResolve()
    bridge(fake, lut_dir=str(tmp_path / "LUT")).build(_plan(tmp_path, {"mode": "brand", "lut": str(lut)}), None)
    luts = [c for c in fake.calls if c[0] == "SetLUT"]
    assert len(luts) == 2 and luts[0][3].endswith("TYGFlow/sb.cube")
    assert (tmp_path / "LUT" / "TYGFlow" / "sb.cube").exists()


@pytest.mark.parametrize("fail,step", [
    ("ImportMedia", "import_media"), ("AppendToTimeline", "append_timeline"),
    ("SetCDL", "grade"), ("render", "render"),
])
def test_failure_leaves_resolve_clean(tmp_path, fail, step):
    fake = FakeResolve(fail={fail})
    with pytest.raises(ResolveError) as e:
        bridge(fake).build(_plan(tmp_path), None)
    assert e.value.step == step
    assert fake.pm.projects == {} and fake.pm.open == set()   # project closed + deleted


def test_missing_lut_is_clean_grade_error(tmp_path):
    fake = FakeResolve()
    with pytest.raises(ResolveError) as e:
        bridge(fake).build(_plan(tmp_path, {"mode": "brand", "lut": str(tmp_path / "nope.cube")}), None)
    assert e.value.step == "grade" and fake.pm.projects == {}


def test_existing_project_name_refused_and_not_deleted(tmp_path):
    fake = FakeResolve()
    fake.pm.CreateProject("Flow_sb_20261206_1")
    with pytest.raises(ResolveError) as e:
        bridge(fake).build(_plan(tmp_path), None)
    assert e.value.step == "create_project"
    assert "Flow_sb_20261206_1" in fake.pm.projects    # never delete someone else's project


def test_doctor_reports_studio_and_cleans_up():
    fake = FakeResolve()
    rep = bridge(fake).doctor()
    assert rep["ok"] and rep["studio"] and rep["missing"] == []
    assert fake.pm.projects == {}
    free = bridge(FakeResolve(product="DaVinci Resolve")).doctor()
    assert not free["ok"] and not free["studio"]
