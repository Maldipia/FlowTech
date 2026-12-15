"""AI B-roll (Wan 2.2): brand prompts, prices, fal.ai + Replicate clients, reuse, budget, and the cut-in."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from tygflow import broll, config
from tygflow.errors import FlowError

ROOT = Path(__file__).resolve().parent.parent
HAS_FFMPEG = bool(shutil.which("ffmpeg"))


@pytest.fixture
def flow_root(tmp_path, monkeypatch):
    root = tmp_path / "root"
    shutil.copytree(ROOT / "brands", root / "brands")
    shutil.copy(ROOT / "platforms.yaml", root / "platforms.yaml")
    monkeypatch.setenv("FLOW_ROOT", str(root))
    for k in ("FAL_KEY", "REPLICATE_API_TOKEN", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(broll.secrets, "get", lambda name, **kw: None)
    return root


def _mp4(path: Path, seconds: float = 5.06, size: str = "720x1280", fps: int = 16) -> None:
    """What Wan returns: a silent vertical clip."""
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=size={size}:rate={fps}:duration={seconds}",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(path)], check=True)


# ------------------------------------------------------------ brand library

@pytest.mark.parametrize("bid", config.BRAND_IDS)
def test_every_brand_has_its_own_safe_shot_library(bid):
    b = config.load_brand(bid)
    lib = broll.library(b)
    assert len(lib["shots"]) >= 4 and lib["mood"] and lib["camera"] and lib["avoid"]
    for s in lib["shots"]:
        assert s["title"] and len(s["prompt"].split()) >= 15
        assert not broll._BANNED.search(s["prompt"]), s["prompt"]       # no logos / brand names


def test_brand_libraries_never_mix():
    prompts = {bid: {s["prompt"] for s in broll.library(config.load_brand(bid))["shots"]} for bid in config.BRAND_IDS}
    for a in config.BRAND_IDS:
        for b in config.BRAND_IDS:
            if a != b:
                assert not prompts[a] & prompts[b]
    # the offline writer for a brand only ever returns that brand's shots
    for bid in config.BRAND_IDS:
        got = broll.write_prompts(config.load_brand(bid), 4, use_claude=False)
        assert got["source"] == "library"
        for s in got["shots"]:
            assert any(s["prompt"].startswith(p.rstrip(".")) for p in prompts[bid])


def test_clean_strips_brand_names_and_asks_for_vertical():
    lib = broll.library(config.load_brand("sb"))
    p = broll.clean("Nike Jordan sneaker with a big swoosh logo on a wet street", lib)
    assert not broll._BANNED.search(p)
    assert p.endswith("vertical 9:16 framing")


# ------------------------------------------------------------------- prices

def test_prices_match_the_model_pages():
    # fal Wan 2.2 A14B: $0.08 per video second at 720p, billed at 16 fps; 81 frames = 5.06 s
    assert broll.frames_for("quality", 5) == 81 and broll.frames_for("quality", 8) == 129
    assert broll.cost_usd("quality", 5) == pytest.approx(0.405)
    assert broll.cost_usd("quality", 8) == pytest.approx(0.645)
    assert broll.cost_usd("quality", 5, "480p") == pytest.approx(0.2025)
    assert broll.cost_usd("fast", 8) == 0.025                    # FastWan: per video
    assert broll.frames_for("fast", 8) == 161                    # capped at the model's max
    assert broll.cost_usd("replicate", 5) == 0.10
    e = broll.estimate("quality", 2, 5)
    assert e["php_total"] == pytest.approx(0.81 * broll.USD_PHP)
    with pytest.raises(FlowError):
        broll.cost_usd("replicate", 5, "580p")
    assert broll.frames_for("quality", 99) == 129 and broll.frames_for("quality", 1) == 81   # kept to 5-8 s


def test_a_photo_always_goes_to_a_tier_with_image_to_video():
    assert broll.effective_tier("fast", True) == "quality"
    assert broll.effective_tier("fast", False) == "fast"
    assert broll.effective_tier("replicate", True) == "replicate"
    with pytest.raises(FlowError):
        broll.effective_tier("sora", False)


# ------------------------------------------------------------ Claude prompts

class FakeClaude:
    def __init__(self, shots=None, fail=False):
        self.calls, self.shots, self.fail = [], shots, fail
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self.create))

    def create(self, **kw):
        self.calls.append(kw)
        if self.fail:
            raise ConnectionError("offline")
        text = json.dumps({"shots": self.shots})
        return SimpleNamespace(stop_reason="end_turn", content=[SimpleNamespace(type="text", text=text)])


def test_claude_writes_brand_prompts_with_structured_output(flow_root):
    fc = FakeClaude([{"title": "Rain café", "prompt": "Rain on the window of a garden café, warm lamp light, Starbucks cup"}])
    got = broll.write_prompts(config.load_brand("yani"), 1, "rainy afternoon", client=fc)
    assert got["source"] == "claude"
    kw = fc.calls[0]
    assert kw["model"] == "claude-opus-5-5"
    schema = kw["output_config"]["format"]["schema"]
    assert schema["properties"]["shots"]["minItems"] == 1
    msg = kw["messages"][0]["content"]
    assert "YANI Garden Café" in msg and "rainy afternoon" in msg
    assert "SoleBlessing" not in msg and "sneaker" not in msg.lower()       # never another brand's world
    assert "Starbucks" not in got["shots"][0]["prompt"]                        # cleaned
    assert "menus with words" in got["shots"][0]["negative_prompt"]           # the brand's own avoid list


def test_prompt_writer_falls_back_to_the_library_when_claude_is_down(flow_root):
    got = broll.write_prompts(config.load_brand("luntian"), 2, client=FakeClaude(fail=True))
    assert got["source"] == "library" and "not reachable" in got["note"] and len(got["shots"]) == 2


def test_approved_shots_are_made_exactly_but_still_cleaned(flow_root):
    got = broll.approved(config.load_brand("sb"), [{"title": "x", "prompt": "Adidas box on a street"}, {"prompt": ""}])
    assert len(got["shots"]) == 1 and "Adidas" not in got["shots"][0]["prompt"]


# ---------------------------------------------------------------- providers

class FakeResp:
    def __init__(self, code=200, data=None, body=b""):
        self.status_code, self._data, self._body = code, data, body
        self.content = json.dumps(data).encode() if data is not None else body
        self.text = self.content.decode(errors="ignore")

    def json(self):
        return self._data

    def iter_content(self, n):
        yield self._body


class FakeSession:
    def __init__(self, script):
        self.script, self.calls = list(script), []

    def _next(self, method, url, **kw):
        self.calls.append((method, url, kw))
        return self.script.pop(0)

    def post(self, url, **kw):
        return self._next("POST", url, **kw)

    def get(self, url, **kw):
        return self._next("GET", url, **kw)


SHOT = {"title": "Coffee pour", "prompt": "Coffee pouring, vertical 9:16 framing", "negative_prompt": "logo"}


def test_fal_queue_submit_poll_result_download(tmp_path):
    s = FakeSession([
        FakeResp(200, {"request_id": "r1", "status_url": "https://queue.fal.run/fal-ai/wan/requests/r1/status",
                       "response_url": "https://queue.fal.run/fal-ai/wan/requests/r1"}),
        FakeResp(202, {"status": "IN_QUEUE"}), FakeResp(202, {"status": "IN_PROGRESS"}),
        FakeResp(200, {"status": "COMPLETED"}),
        FakeResp(200, {"video": {"url": "https://v3.fal.media/files/x.mp4"}, "seed": 42}),
        FakeResp(200, body=b"MP4DATA")])
    p = broll.FalProvider("k123", session=s, sleep=lambda x: None)
    body = p.body("quality", SHOT, 6, "720p", None)
    assert body["aspect_ratio"] == "9:16" and body["num_frames"] == 97 and body["resolution"] == "720p"
    assert body["frames_per_second"] == 16 and "image_url" not in body
    res = p.generate(broll.TIERS["quality"]["t2v"], body)
    assert res == {"url": "https://v3.fal.media/files/x.mp4", "seed": 42, "request_id": "r1"}
    method, url, kw = s.calls[0]
    assert url == "https://queue.fal.run/fal-ai/wan/v2.2-a14b/text-to-video"
    assert kw["headers"]["Authorization"] == "Key k123" and kw["json"]["prompt"] == SHOT["prompt"]
    assert s.calls[1][1].endswith("/status") and s.calls[4][1].endswith("/r1")    # URLs from the submit reply
    p.download(res["url"], tmp_path / "a.mp4")
    assert (tmp_path / "a.mp4").read_bytes() == b"MP4DATA"


def test_fal_failed_request_says_why():
    s = FakeSession([FakeResp(200, {"request_id": "r", "status_url": "s", "response_url": "r"}),
                     FakeResp(200, {"status": "COMPLETED"}), FakeResp(422, {"detail": "prompt was flagged"})])
    with pytest.raises(FlowError, match="flagged"):
        broll.FalProvider("k", session=s, sleep=lambda x: None).generate("m", {})
    with pytest.raises(FlowError, match="refused the key"):
        broll.FalProvider("bad", session=FakeSession([FakeResp(401, {"detail": "no"})])).generate("m", {})


def test_fal_image_to_video_sends_the_photo():
    p = broll.FalProvider("k", session=FakeSession([]))
    body = p.body("quality", SHOT, 5, "720p", "data:image/jpeg;base64,AAA")
    assert body["image_url"].startswith("data:image/jpeg")


def test_replicate_prediction_poll(tmp_path):
    s = FakeSession([
        FakeResp(201, {"id": "p1", "status": "starting", "urls": {"get": "https://api.replicate.com/v1/predictions/p1"}}),
        FakeResp(200, {"id": "p1", "status": "processing", "urls": {"get": "https://api.replicate.com/v1/predictions/p1"}}),
        FakeResp(200, {"id": "p1", "status": "succeeded", "output": "https://replicate.delivery/x.mp4",
                       "urls": {"get": "u"}})])
    p = broll.ReplicateProvider("t", session=s, sleep=lambda x: None)
    body = p.body("replicate", SHOT, 5, "720p", None)
    res = p.generate("wan-video/wan-2.2-t2v-fast", body)
    assert res["url"] == "https://replicate.delivery/x.mp4"
    _, url, kw = s.calls[0]
    assert url == "https://api.replicate.com/v1/models/wan-video/wan-2.2-t2v-fast/predictions"
    assert kw["headers"]["Authorization"] == "Bearer t" and kw["json"]["input"]["aspect_ratio"] == "9:16"


# ------------------------------------------------------------------ generate

class FakeWan:
    """Stands in for fal.ai: 'generates' a silent 720x1280 clip like Wan does."""
    name = "fal"

    def __init__(self):
        self.bodies, self.models = [], []

    def body(self, tier, shot, seconds, resolution, image):
        return broll.FalProvider("k", session=object()).body(tier, shot, seconds, resolution, image)

    def generate(self, model, body):
        self.bodies.append(body)
        self.models.append(model)
        return {"url": f"https://fake/{len(self.bodies)}.mp4", "seed": 7, "request_id": f"r{len(self.bodies)}"}

    def download(self, url, dest):
        _mp4(dest)


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg needed")
def test_generate_saves_sidecar_and_reuses_paid_clips(flow_root):
    b = config.load_brand("yani")
    shots = broll.write_prompts(b, 2, use_claude=False)["shots"]
    wan = FakeWan()
    from tygflow import ingest
    first = broll.generate(b, shots, provider=wan, probe=lambda p: ingest.probe(p, 1))
    assert len(wan.bodies) == 2 and first["reused"] == 0
    assert first["spent_usd"] == pytest.approx(0.81)
    c = first["clips"][0]
    assert Path(c["path"]).is_file() and Path(c["path"]).parent == flow_root / "runs" / "ai_broll" / "yani"
    meta = json.loads(Path(c["path"]).with_suffix(".json").read_text())
    assert meta["ai_generated"] and meta["model"] == "fal-ai/wan/v2.2-a14b/text-to-video" and meta["seed"] == 7
    again = broll.generate(b, shots, provider=wan)
    assert len(wan.bodies) == 2 and again["reused"] == 2 and again["spent_usd"] == 0      # never paid twice


def test_generate_refuses_to_go_over_budget(flow_root):
    b = config.load_brand("tgb")
    shots = broll.write_prompts(b, 4, use_claude=False)["shots"]
    with pytest.raises(FlowError, match="budget"):
        broll.generate(b, shots, seconds=8, budget_php=100, provider=FakeWan())


def test_generate_without_a_key_explains_how_to_add_it(flow_root):
    b = config.load_brand("sb")
    with pytest.raises(FlowError) as e:
        broll.generate(b, broll.write_prompts(b, 1, use_claude=False)["shots"])
    assert "FAL_KEY" in e.value.hint and "security add-generic-password" in e.value.hint


def test_dry_run_step_spends_nothing(flow_root):
    wan = FakeWan()
    res = broll.run_step(config.load_brand("luntian"), count=2, tier="quality", seconds=6, idea=None, image_path=None,
                         budget_php=150, dry_run=True, provider=wan, use_claude=False)
    assert not wan.bodies and res["spent_usd"] == 0 and len(res["shots"]) == 2
    assert res["estimate"]["seconds_each"] == pytest.approx(6.06)


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg needed")
def test_photo_is_shrunk_and_sent_as_image_to_video(flow_root, tmp_path):
    photo = tmp_path / "pair.png"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=3024x4032", "-frames:v", "1",
                    str(photo)], check=True)
    wan = FakeWan()
    broll.generate(config.load_brand("sb"), [dict(SHOT)], tier="fast", image_path=photo, provider=wan)
    assert wan.models == ["fal-ai/wan/v2.2-a14b/image-to-video"]          # fast tier hands photos to quality
    uri = wan.bodies[0]["image_url"]
    assert uri.startswith("data:image/jpeg;base64,") and len(uri) < 1_500_000


# ------------------------------------------------------- pipeline: the cut-in

@pytest.fixture
def scenery(tmp_path):
    d = tmp_path / "clips"
    d.mkdir()
    for i in range(3):
        f = d / f"scene_{i}.mov"
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=1080x1920:rate=30:duration=6",
                        "-f", "lavfi", "-i", "anoisesrc=d=6:a=0.002", "-c:v", "libx264", "-preset", "ultrafast",
                        "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(f)], check=True)
        (d / f"scene_{i}.transcript.json").write_text('{"language": "en", "segments": []}')
    return d


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg needed")
def test_interleave_puts_ai_shots_between_real_ones():
    from tygflow.plan import interleave
    assert interleave(list("RRRRRR"), ["a", "b"]) == list("RRaRRbRR")
    assert interleave(["R"], ["a"]) == ["R", "a"]


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg needed")
def test_dry_run_previews_ai_broll_without_spending(flow_root, scenery, tmp_path):
    from tygflow.pipeline import run
    wan = FakeWan()
    opts = config.RunOptions(brand="luntian", clips_dir=scenery, out_dir=tmp_path / "runs", length=15,
                             end_card=False, style="cinematic", ai_broll=2)
    res = run(opts, dry_run=True, broll_provider=wan, broll_use_claude=False)
    assert res["status"] == "dry-run", res.get("error")
    assert not wan.bodies and len(res["ai_broll"]["shots"]) == 2
    assert any("nothing spent" in w for w in res["warnings"])


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg needed")
def test_full_render_cuts_ai_broll_between_real_clips(flow_root, scenery, tmp_path):
    from tygflow.pipeline import run
    wan = FakeWan()
    opts = config.RunOptions(brand="luntian", clips_dir=scenery, out_dir=tmp_path / "runs", length=15,
                             end_card=False, captions=False, style="cinematic", grade="natural", ai_broll=2,
                             ai_broll_shots=[{"title": "Mist", "prompt": "Misty pine forest at sunrise"},
                                             {"title": "Fire", "prompt": "Campfire at dusk, sparks"}])
    res = run(opts, dry_run=False, broll_provider=wan, log_to_sheet=False)
    assert res["status"] == "success", res.get("error")
    assert [b["prompt"].split(",")[0] for b in wan.bodies] == ["Misty pine forest at sunrise", "Campfire at dusk"]
    plan = json.loads(Path(res["plan_path"]).read_text())
    ids = [c["id"] for c in plan["clips"]]
    assert ids[0].startswith("c") and {"ai01", "ai02"} <= set(ids)            # real footage opens the reel
    used = [s["clip_id"] for s in plan["timeline"]]
    assert "ai01" in used and "ai02" in used and used[0].startswith("c")
    assert plan["options"]["ai_broll"] == 2
    assert res["verify"]["width"] == 1080 and res["verify"]["height"] == 1920   # 720p AI clips scaled to the frame
    assert any("AI b-roll: 2 Wan 2.2 clip(s) cut in" in w for w in res["warnings"])
    log = json.loads(Path(res["render_log"]).read_text())
    assert log["ai_broll"]["spent_usd"] == pytest.approx(0.81)


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg needed")
def test_ai_broll_failure_never_blocks_the_edit(flow_root, scenery, tmp_path):
    from tygflow.pipeline import run
    opts = config.RunOptions(brand="luntian", clips_dir=scenery, out_dir=tmp_path / "runs", length=15,
                             end_card=False, ai_broll=1)
    res = run(opts, dry_run=False, broll_use_claude=False, log_to_sheet=False)     # no key at all
    assert res["status"] == "success", res.get("error")
    assert any("AI b-roll skipped: no fal key yet" in w for w in res["warnings"])


def test_run_options_validate_ai_broll(flow_root, scenery):
    b, rules = config.load_brand("sb"), config.load_platforms()
    for bad in (dict(ai_broll=5), dict(ai_broll=1, ai_broll_tier="sora"), dict(ai_broll=1, ai_broll_seconds=10),
                dict(ai_broll=1, ai_broll_image=Path("/nope.jpg"))):
        with pytest.raises(FlowError):
            config.validate_run(config.RunOptions(brand="sb", clips_dir=scenery, **bad), b, rules)


# --------------------------------------------------------------- dashboard + CLI

def test_dashboard_preview_and_options(flow_root):
    from tygflow.ui import server
    st = server.broll_state()
    assert st["tiers"]["quality"]["php"][5] == pytest.approx(0.405 * broll.USD_PHP)
    assert st["keys"] == {"fal": False, "replicate": False}
    code, data = server.broll_preview({"brand": "yani", "ai_broll": 2, "ai_broll_seconds": 6})
    assert code == 200 and len(data["shots"]) == 2 and data["estimate"]["clips"] == 2
    assert server.broll_options({"ai_broll": 0}) == {}
    o = server.broll_options({"ai_broll": 1, "ai_broll_shots": data["shots"]})
    assert o["ai_broll_shots"] == [{"title": data["shots"][0]["title"], "prompt": data["shots"][0]["prompt"]}]


def test_cli_preview_is_free(flow_root, capsys):
    from tygflow.__main__ import main
    assert main(["broll", "--brand", "aster", "--count", "2"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] and out["clips"] == [] and "--go" in out["next"]
    assert main(["broll", "--brand", "aster", "--go"]) == 1                  # no key: explains, spends nothing
    assert "FAL_KEY" in json.loads(capsys.readouterr().out)["hint"]
