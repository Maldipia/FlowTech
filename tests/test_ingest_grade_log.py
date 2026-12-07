import csv
import datetime as dt
import subprocess

import pytest

from tygflow import grade, ingest, media, sheets_log
from tygflow.errors import FlowError


def test_clip_from_probe_rotation_swaps_dims(tmp_path):
    info = {"format": {"duration": "12.5"}, "streams": [
        {"codec_type": "video", "width": 1920, "height": 1080, "avg_frame_rate": "30000/1001",
         "side_data_list": [{"rotation": -90}]},
        {"codec_type": "audio"}]}
    c = ingest.clip_from_probe(tmp_path / "a.mov", 1, info)
    assert (c.width, c.height) == (1080, 1920)
    assert c.fps == pytest.approx(29.97, abs=0.01) and c.has_audio and c.id == "c01"


def test_no_video_stream_is_clean_error(tmp_path):
    with pytest.raises(FlowError) as e:
        ingest.clip_from_probe(tmp_path / "a.mp4", 1, {"format": {"duration": "3"},
                                                      "streams": [{"codec_type": "audio"}]})
    assert e.value.step == "ingest"


def test_corrupt_file_is_clean_ingest_error(tmp_path):
    (tmp_path / "broken.mp4").write_bytes(b"not a video at all" * 100)
    with pytest.raises(FlowError) as e:
        ingest.scan(tmp_path)
    assert e.value.step == "ingest" and "broken.mp4" in e.value.message


def test_empty_folder(tmp_path):
    with pytest.raises(FlowError, match="no video clips"):
        ingest.scan(tmp_path)


def test_silencedetect_parser():
    log = ("[silencedetect @ 0x1] silence_start: 1.5\n[silencedetect @ 0x1] silence_end: 3.25 | "
           "silence_duration: 1.75\n[silencedetect @ 0x1] silence_start: 9.0\n")
    out = media.parse_silencedetect(log)
    assert out[0] == (1.5, 3.25) and out[1][0] == 9.0


def test_natural_cdl_white_balance_and_exposure():
    cdl = grade.natural_cdl((0.30, 0.25, 0.20))      # warm, dark shot
    r, g, b = map(float, cdl["Slope"].split())
    assert b > g > r                                   # pulls blue up, red down
    assert (r + g + b) / 3 > 1.0                       # brightens
    neutral = grade.natural_cdl((0.42, 0.42, 0.42))
    assert neutral["Slope"] == "1.0 1.0 1.0"


def test_sheets_row_shape():
    plan = {"options": {"style": "hook_first", "grade": "natural", "format": "9:16", "length": 30},
            "length": {"actual": 29.8}, "hook": {"text": "the price", "score": 8.2},
            "clips": [{}, {}, {}], "warnings": ["w1", "w2"]}
    row = sheets_log.make_row(run_id="Flow_sb_1", brand="sb", status="success", plan=plan,
                              output_path="/x.mp4", now=dt.datetime(2026, 12, 6, 9, 0))
    assert len(row) == len(sheets_log.COLUMNS)
    d = dict(zip(sheets_log.COLUMNS, row))
    assert d["status"] == "success" and d["clips"] == "3" and d["warnings"] == "w1 | w2"
    fail = sheets_log.make_row(run_id="r", brand="sb", status="failed", step="grade", error="boom")
    assert dict(zip(sheets_log.COLUMNS, fail))["step"] == "grade"
    with pytest.raises(ValueError):
        sheets_log.make_row(run_id="r", brand="sb", status="ok")


def test_log_always_writes_locally_and_never_raises(tmp_path, monkeypatch):
    monkeypatch.delenv("FLOW_GOOGLE_SA_JSON", raising=False)
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS", raising=False)
    row = sheets_log.make_row(run_id="r1", brand="sb", status="failed", step="ingest", error="bad")
    res = sheets_log.log(row, sheet_id="abc", runs_root=tmp_path)
    assert "service account" in res["sheet_error"]
    sent = []
    res = sheets_log.log(row, sheet_id="abc", runs_root=tmp_path, appender=lambda *a: sent.append(a))
    assert res["sheet"] == "abc" and sent[0][0] == "abc"

    def boom(*a):
        raise RuntimeError("403")
    res = sheets_log.log(row, sheet_id="abc", runs_root=tmp_path, appender=boom)
    assert "403" in res["sheet_error"]
    rows = list(csv.reader(open(tmp_path / "flow_log.csv")))
    assert rows[0] == sheets_log.COLUMNS and len(rows) == 4


def test_whisper_audio_decoded_by_ffmpeg_not_pyav(sb_samples):
    """faster-whisper 1.2.x + PyAV 15+ crashes in its own decoder; we hand it a
    16 kHz float32 waveform decoded by ffmpeg instead."""
    np = pytest.importorskip("numpy")
    from tygflow import transcribe
    clip = sorted(sb_samples.glob("*.mp4"))[0]
    a = transcribe.decode_audio(clip)
    assert a.dtype == np.float32 and a.ndim == 1
    dur = float(media.ffprobe(clip)["format"]["duration"])
    assert abs(len(a) / 16000 - dur) < 0.2
    assert 0 < float(abs(a).max()) <= 1.0


def test_whisper_gets_waveform(sb_samples, monkeypatch):
    np = pytest.importorskip("numpy")
    fw = pytest.importorskip("faster_whisper")
    from types import SimpleNamespace
    from tygflow import transcribe
    seen = {}

    class FakeModel:
        def __init__(self, *a, **k):
            pass

        def transcribe(self, audio, **kw):
            seen["type"] = type(audio)
            w = SimpleNamespace(start=0.1, end=0.4, word=" legit")
            seg = SimpleNamespace(start=0.1, end=0.4, text=" legit", words=[w])
            return iter([seg]), SimpleNamespace(language="en")

    monkeypatch.setattr(fw, "WhisperModel", FakeModel)
    monkeypatch.setattr(transcribe, "_MODEL", None)
    clip = sorted(sb_samples.glob("*.mp4"))[0]
    out = transcribe._whisper(clip)
    assert seen["type"] is np.ndarray
    assert out["segments"][0]["words"][0]["word"] == "legit"
