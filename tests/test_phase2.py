"""Post copy, music + intro, auto-post queue, batch, watch folder, Sheets setup, n8n flows."""

from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
import yaml

from tygflow import batch as batch_mod, config, copyrules, extras, postcopy, publish, sheets_log
from tygflow.errors import ConfigError, FlowError

ROOT = Path(__file__).resolve().parent.parent
MNL = ZoneInfo("Asia/Manila")
HAS_FFMPEG = bool(shutil.which("ffmpeg"))


@pytest.fixture
def flow_root(tmp_path, monkeypatch):
    """A private copy of the brand config, so tests can add music/intros."""
    root = tmp_path / "root"
    shutil.copytree(ROOT / "brands", root / "brands")
    shutil.copy(ROOT / "platforms.yaml", root / "platforms.yaml")
    monkeypatch.setenv("FLOW_ROOT", str(root))
    return root


# ------------------------------------------------------------- post copy

@pytest.mark.parametrize("brand", config.BRAND_IDS)
@pytest.mark.parametrize("slot", postcopy.SLOTS)
def test_every_brand_slot_passes_platform_rules(brand, slot):
    b = config.load_brand(brand)
    rules = config.load_platforms()
    post = postcopy.compose(b, rules, slot=slot, run_id=f"Flow_{brand}_20261207_1",
                            hook_text="Legit pair, 4500 pesos lang")
    assert post["problems"] == {}, post["problems"]
    # structure: Hook -> Body (2-3 lines) -> CTA -> hashtags
    parts = post["master"].split("\n\n")
    assert parts[0] == post["hook"]
    assert 2 <= len(parts[1].splitlines()) <= 3
    assert parts[2] == post["cta"]
    assert len(copyrules.hashtags(parts[3])) == 3                  # Pia: 3 hashtags per post
    for pid, e in post["platforms"].items():
        assert copyrules.check_post(pid, rules.platforms, e["caption"], title=e.get("title")) == []


def test_brand_voices_never_mix():
    """No brand's hashtags or CTA show up in another brand's copy."""
    rules = config.load_platforms()
    own = {b: postcopy.load_copy(config.load_brand(b)) for b in config.BRAND_IDS}
    for b in config.BRAND_IDS:
        post = postcopy.compose(config.load_brand(b), rules, slot="promo", run_id="x")
        text = json.dumps(post, ensure_ascii=False)
        for other in config.BRAND_IDS:
            if other == b:
                continue
            for tag in own[other]["hashtags"]["core"][:1]:
                assert tag not in text, f"{other} hashtag {tag} leaked into {b}"


def test_slot_from_cadence_label():
    assert postcopy.slot_from_label("Mon · Product") == "product"
    assert postcopy.slot_from_label("Wed · Lifestyle") == "lifestyle"
    assert postcopy.slot_from_label("Fri · Promo") == "promo"
    assert postcopy.slot_from_label(None) == "product"


def test_bad_copy_is_refused():
    with pytest.raises(ConfigError, match="question"):
        postcopy.validate_copy("sb", {"slots": {s: {"hooks": ["h"], "body": ["a", "b"], "cta": "c",
                                                    "question": "no question mark"} for s in postcopy.SLOTS},
                                      "hashtags": {"core": ["#a", "#b", "#c", "#d", "#e"]}})


def test_threads_and_youtube_versions():
    b, rules = config.load_brand("sb"), config.load_platforms()
    post = postcopy.compose(b, rules, slot="product", run_id="Flow_sb_1")
    th = post["platforms"]["threads"]["caption"]
    assert len(th) <= 500 and copyrules.HASHTAG.sub("", th).rstrip().endswith("?")
    assert len(copyrules.hashtags(th)) <= 1
    yt = post["platforms"]["youtube_shorts"]
    assert yt["title"] and len(yt["title"]) <= 100 and len(copyrules.hashtags(yt["caption"])) <= 3
    for pid, e in post["platforms"].items():
        assert len(copyrules.hashtags(e["caption"])) == (1 if pid == "threads" else 3), pid


def test_post_files_written(tmp_path):
    post = postcopy.compose(config.load_brand("tgb"), config.load_platforms(), slot="promo", run_id="r")
    out = postcopy.write(post, tmp_path)
    assert "10% monthly" in Path(out["txt"]).read_text() or "pwede na" in Path(out["txt"]).read_text()
    assert json.loads(Path(out["json"]).read_text())["brand"] == "tgb"


# -------------------------------------------------------------- schedule

def test_next_slot_follows_cadence_and_skips_taken():
    mon = dt.datetime(2026, 12, 7, 9, 0, tzinfo=MNL)          # a Monday
    assert publish.next_slot("product", post_time="19:00", now=mon).isoformat() == "2026-12-07T19:00:00+08:00"
    assert publish.next_slot("lifestyle", now=mon).date().isoformat() == "2026-12-09"
    assert publish.next_slot("promo", now=mon).date().isoformat() == "2026-12-11"
    assert publish.next_slot("community", now=mon).date().isoformat() == "2026-12-13"
    late = dt.datetime(2026, 12, 7, 18, 45, tzinfo=MNL)       # too close to 19:00
    assert publish.next_slot("product", post_time="19:00", now=late).date().isoformat() == "2026-12-14"
    assert publish.next_slot("product", now=mon, taken={"2026-12-07"}).date().isoformat() == "2026-12-14"


# ------------------------------------------------------------ queue (n8n)

class FakeN8n:
    def __init__(self, url, secret, *, fail_upload=False, ok=True):
        self.url, self.secret, self.calls, self.uploads = url, secret, [], []
        self.fail_upload, self.ok = fail_upload, ok

    def call(self, body):
        self.calls.append(body)
        if body["action"] == "sign":
            return {"upload_url": "https://x.supabase.co/storage/v1/object/upload/sign/flow-reels/sb/a.mp4?token=t",
                    "video_url": "https://x.supabase.co/storage/v1/object/public/flow-reels/sb/a.mp4"}
        return {"ok": self.ok}

    def upload(self, url, video):
        if self.fail_upload:
            raise FlowError("post_upload", "upload failed 500")
        self.uploads.append((url, video))


def _post():
    return postcopy.compose(config.load_brand("sb"), config.load_platforms(), slot="product", run_id="Flow_sb_1")


def test_queue_post_signs_uploads_and_queues(tmp_path, monkeypatch):
    monkeypatch.setenv("FLOW_N8N_URL_SB", "https://n8n.example/webhook/flow-sb-intake")
    monkeypatch.setenv("FLOW_N8N_SECRET_SB", "s3cret")
    video = tmp_path / "v.mp4"
    video.write_bytes(b"x")
    made = []

    def factory(url, secret):
        made.append(FakeN8n(url, secret))
        return made[-1]

    entry = publish.queue_post(brand_id="sb", run_id="Flow_sb_1", video=video, post=_post(), runs_root=tmp_path,
                               post_time="19:00", tz="Asia/Manila", client_factory=factory)
    f = made[0]
    assert f.secret == "s3cret" and [c["action"] for c in f.calls] == ["sign", "queue"]
    q = f.calls[1]
    assert q["brand"] == "sb" and set(q["captions"]) == {"instagram_reels", "facebook_reels"}
    assert q["video_url"].endswith("/sb/a.mp4") and entry["status"] == "queued"
    assert dt.datetime.fromisoformat(q["scheduled_at"]).weekday() == 0          # product -> Monday
    # the same run can't be queued twice; a second reel takes the next free Monday
    with pytest.raises(FlowError, match="already queued"):
        publish.queue_post(brand_id="sb", run_id="Flow_sb_1", video=video, post=_post(), runs_root=tmp_path,
                           post_time="19:00", tz="Asia/Manila", client_factory=factory)
    e2 = publish.queue_post(brand_id="sb", run_id="Flow_sb_2", video=video, post=_post(), runs_root=tmp_path,
                            post_time="19:00", tz="Asia/Manila", client_factory=factory)
    assert e2["scheduled_at"][:10] != entry["scheduled_at"][:10]


def test_queue_post_failures_are_recorded(tmp_path, monkeypatch):
    video = tmp_path / "v.mp4"
    video.write_bytes(b"x")
    monkeypatch.delenv("FLOW_N8N_URL_SB", raising=False)
    monkeypatch.setattr(publish.secrets, "get", lambda name, **k: None)
    with pytest.raises(FlowError, match="no n8n flow"):
        publish.queue_post(brand_id="sb", run_id="r1", video=video, post=_post(), runs_root=tmp_path,
                           post_time="19:00", tz="Asia/Manila")
    monkeypatch.setattr(publish.secrets, "get", lambda name, **k: "set")
    with pytest.raises(FlowError) as e:
        publish.queue_post(brand_id="sb", run_id="r2", video=video, post=_post(), runs_root=tmp_path,
                           post_time="19:00", tz="Asia/Manila",
                           client_factory=lambda u, s: FakeN8n(u, s, fail_upload=True))
    assert e.value.step == "post_upload"
    q = publish.load_queue(tmp_path, "sb")
    assert q[-1]["status"] == "failed" and "upload failed" in q[-1]["error"]
    # a failed attempt doesn't block that day
    assert publish.taken_days(q) == set()


def test_n8n_client_sends_secret_header():
    class S:
        def __init__(self):
            self.sent = []

        def post(self, url, json, headers, timeout):
            self.sent.append((url, json, headers))

            class R:
                status_code = 200
                text = "{}"

                def json(self):
                    return {"ok": True}
            return R()

    s = S()
    c = publish.N8nClient("https://n8n/webhook/x", "abc", session=s)
    assert c.call({"action": "queue"}) == {"ok": True}
    assert s.sent[0][2] == {"X-Flow-Secret": "abc"}


# --------------------------------------------------------- music + intro

def _tone(path: Path, secs: float = 4.0):
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"sine=frequency=330:duration={secs}",
                    str(path)], check=True)


def test_only_licensed_tracks_are_used(flow_root):
    b = config.load_brand("sb")
    d = extras.music_dir(b)
    d.mkdir(exist_ok=True)
    (d / "ok.mp3").write_bytes(b"x")
    (d / "nolicence.mp3").write_bytes(b"x")
    (d / "half.mp3").write_bytes(b"x")
    (d / "licenses.yaml").write_text(yaml.safe_dump({"tracks": [
        {"file": "ok.mp3", "title": "OK", "source": "Epidemic Sound", "license": "Personal", "proof": "inv 1"},
        {"file": "half.mp3", "source": "?", "license": "", "proof": ""},
        {"file": "gone.mp3", "source": "a", "license": "b", "proof": "c"}]}))
    tracks, problems = extras.licensed_tracks(b)
    assert [t["file"] for t in tracks] == ["ok.mp3"]
    joined = " ".join(problems)
    assert "nolicence.mp3: no licence entry" in joined and "half.mp3" in joined and "gone.mp3" in joined
    assert extras.pick_track(tracks, "r")["file"] == "ok.mp3"
    with pytest.raises(FlowError, match="not in this brand"):
        extras.pick_track(tracks, "r", "nolicence.mp3")
    with pytest.raises(FlowError, match="no licensed music"):
        extras.pick_track([], "r")


def test_music_graph_ducks_under_voice(tmp_path):
    cmd = extras.music_cmd(tmp_path / "in.mp4", tmp_path / "m.mp3", tmp_path / "o.mp4", 30.0)
    g = cmd[cmd.index("-filter_complex") + 1]
    assert "sidechaincompress" in g and "afade=t=out:st=28.500" in g and "-stream_loop" in cmd
    assert cmd[cmd.index("-t") + 1] == "30.000" and "copy" in cmd


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg needed")
def test_add_music_and_intro_real_files(flow_root, tmp_path):
    b = config.load_brand("sb")
    src = tmp_path / "reel.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=1080x1920:rate=30:duration=5",
                    "-f", "lavfi", "-i", "sine=frequency=800:duration=5", "-c:v", "libx264", "-preset", "ultrafast",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", str(src)], check=True)
    track = tmp_path / "bed.mp3"
    _tone(track, 2.0)                       # shorter than the reel: must loop
    out = extras.add_music(src, track, tmp_path / "music.mp4")
    from tygflow import media
    info = media.ffprobe(out)
    assert abs(float(info["format"]["duration"]) - 5.0) < 0.2
    intro = b.dir / "intro.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=c=red:size=720x1280:rate=25:duration=1.5",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(intro)], check=True)   # no audio, other size/fps
    raw = yaml.safe_load((b.dir / "brand.yaml").read_text())
    raw["intro"] = "intro.mp4"
    (b.dir / "brand.yaml").write_text(yaml.safe_dump(raw, allow_unicode=True))
    b = config.load_brand("sb")
    assert abs(extras.intro_seconds(b) - 1.5) < 0.05
    final = extras.add_intro(b, out, tmp_path / "post.mp4", 1080, 1920, 30)
    info = media.ffprobe(final)
    v = next(s for s in info["streams"] if s["codec_type"] == "video")
    assert (v["width"], v["height"]) == (1080, 1920)
    assert abs(float(info["format"]["duration"]) - 6.5) < 0.25


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg needed")
def test_long_intro_refused(flow_root, tmp_path):
    b = config.load_brand("sb")
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=c=red:size=320x568:rate=30:duration=4",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(b.dir / "intro.mp4")], check=True)
    raw = yaml.safe_load((b.dir / "brand.yaml").read_text())
    raw["intro"] = "intro.mp4"
    (b.dir / "brand.yaml").write_text(yaml.safe_dump(raw, allow_unicode=True))
    with pytest.raises(FlowError, match="under 3s"):
        extras.intro_seconds(config.load_brand("sb"))


# ------------------------------------------------- full run: music + post

@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg needed")
def test_full_run_with_music_intro_caption_and_queue(sb_samples, flow_root, tmp_path, monkeypatch):
    from tygflow import media
    from tygflow.pipeline import run
    b = config.load_brand("sb")
    d = extras.music_dir(b)
    d.mkdir(exist_ok=True)
    _tone(d / "bed.mp3", 3.0)
    (d / "licenses.yaml").write_text(yaml.safe_dump({"tracks": [
        {"file": "bed.mp3", "title": "Test bed", "source": "own", "license": "made in-house", "proof": "test"}]}))
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=c=orange:size=1080x1920:rate=30:duration=1",
                    "-f", "lavfi", "-i", "sine=frequency=500:duration=1", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-shortest", str(b.dir / "intro.mp4")], check=True)
    raw = yaml.safe_load((b.dir / "brand.yaml").read_text())
    raw["intro"] = "intro.mp4"
    (b.dir / "brand.yaml").write_text(yaml.safe_dump(raw, allow_unicode=True))
    monkeypatch.setenv("FLOW_N8N_URL_SB", "https://n8n.example/webhook/flow-sb-intake")
    monkeypatch.setenv("FLOW_N8N_SECRET_SB", "s")
    fakes = []
    runs = tmp_path / "runs"
    opts = config.RunOptions(brand="sb", clips_dir=sb_samples, out_dir=runs, length=15, music=True, intro=True,
                             queue_post=True)
    res = run(opts, dry_run=False, log_to_sheet=False,
              n8n_client_factory=lambda u, s: fakes.append(FakeN8n(u, s)) or fakes[-1])
    assert res["status"] == "success", res.get("error")
    assert res["output"].endswith("_post.mp4")
    assert abs(res["verify"]["duration"] - 15) <= 1.5          # intro came out of the budget
    assert res["music"]["file"] == "bed.mp3"
    assert Path(res["post"]["txt"]).exists() and res["post"]["problems"] == {}
    assert res["queued"]["status"] == "queued" and fakes[0].uploads[0][1] == Path(res["output"])
    info = media.ffprobe(Path(res["output"]))
    assert any(s["codec_type"] == "audio" for s in info["streams"])


def test_dry_run_writes_post_copy(sb_samples, tmp_path):
    from tygflow.pipeline import run
    res = run(config.RunOptions(brand="sb", clips_dir=sb_samples, out_dir=tmp_path / "runs", slot="promo"),
              dry_run=True)
    assert res["status"] == "dry-run" and res["post"]["slot"] == "promo"
    assert "queued" not in res


# ------------------------------------------------------- batch + watch

def _fake_runner(calls, fail=()):
    def run(opts, dry_run, progress=None, **kw):
        calls.append((opts.brand, opts.clips_dir, opts.length, opts.music))
        if opts.brand in fail:
            return {"status": "failed", "run_id": "x", "error": {"step": "render", "message": "boom"}}
        return {"status": "dry-run" if dry_run else "success", "run_id": f"Flow_{opts.brand}_1", "output": "o.mp4"}
    return run


def test_batch_runs_each_brand_on_its_own_folder(tmp_path):
    for b in ("sb", "tgb", "yani"):
        (tmp_path / b).mkdir()
    (tmp_path / "sb" / "a.mp4").write_bytes(b"x")
    (tmp_path / "tgb" / "b.MOV").write_bytes(b"x")
    (tmp_path / "yani" / "notes.txt").write_text("no clips")
    calls = []
    res = batch_mod.batch(tmp_path, base={"length": 15, "music": True, "bogus": 1},
                          runner=_fake_runner(calls, fail={"tgb"}))
    assert [(c[0], c[1].name) for c in calls] == [("tgb", "tgb"), ("sb", "sb")] or \
        sorted((c[0], c[1].name) for c in calls) == [("sb", "sb"), ("tgb", "tgb")]
    assert all(c[1].name == c[0] for c in calls)                # brand isolation
    assert all(c[2] == 15 and c[3] is True for c in calls)
    assert res["done"] == ["sb"] and res["failed"] == ["tgb"]
    assert set(res["skipped"]) == {"mhc", "yani", "luntian", "aster"}


def test_watch_waits_for_folder_to_settle_then_moves_it(tmp_path):
    inbox = tmp_path / "Flow Inbox"
    batch_mod.init_inbox(inbox)
    job = inbox / "sb" / "drop-1"
    job.mkdir()
    (job / "clip.mp4").write_bytes(b"x")
    (job / "flow.yaml").write_text("length: 45\nslot: promo\n")
    now = [job.joinpath("clip.mp4").stat().st_mtime + 5]
    calls = []
    w = batch_mod.Watcher(inbox, settle=60, runner=_fake_runner(calls), clock=lambda: now[0])
    assert w.tick() == []                        # first look
    assert w.tick() == []                        # unchanged but too recent
    now[0] += 120
    (job / "clip2.mp4").write_bytes(b"xx")       # still syncing: changed -> wait
    assert w.tick() == []
    now[0] += 120
    done = w.tick()
    assert len(done) == 1 and calls[0][0] == "sb" and calls[0][2] == 45
    assert not job.exists()
    moved = inbox / "_done" / "sb" / "drop-1"
    assert json.loads((moved / "flow_result.json").read_text())["status"] == "success"


def test_watch_moves_failures_and_bad_options_aside(tmp_path):
    inbox = tmp_path / "in"
    batch_mod.init_inbox(inbox)
    for name, cfg in (("bad-opts", "colour: pink\n"), ("boom", "")):
        j = inbox / "tgb" / name
        j.mkdir()
        (j / "c.mp4").write_bytes(b"x")
        (j / "flow.yaml").write_text(cfg)
    t = [1e12]
    w = batch_mod.Watcher(inbox, settle=0, runner=_fake_runner([], fail={"tgb"}), clock=lambda: t[0])
    w.tick()
    out = w.tick()
    assert {e["job"] for e in out} == {"bad-opts", "boom"}
    for name in ("bad-opts", "boom"):
        r = json.loads((inbox / "_failed" / "tgb" / name / "flow_result.json").read_text())
        assert r["status"] == "failed"
    assert "unknown option" in json.dumps(json.loads(
        (inbox / "_failed" / "tgb" / "bad-opts" / "flow_result.json").read_text()))


# -------------------------------------------------------------- sheets

def test_sheets_setup_plan():
    add, headers = sheets_log.plan_setup({})
    assert add == ["Flow Log", "Post Queue", "Flow Errors"] and set(headers) == set(add)
    add, headers = sheets_log.plan_setup({"Flow Log": sheets_log.COLUMNS, "Post Queue": []})
    assert add == ["Flow Errors"] and set(headers) == {"Post Queue", "Flow Errors"}
    with pytest.raises(ValueError, match="different header"):
        sheets_log.plan_setup({"Flow Log": ["Name", "Phone"]})


def test_sheets_setup_calls_api():
    class R:
        def __init__(self, data=None):
            self.data = data or {}

        def raise_for_status(self):
            pass

        def json(self):
            return self.data

    class S:
        def __init__(self):
            self.calls = []

        def get(self, url, timeout):
            self.calls.append(("GET", url))
            if "fields=sheets" in url:
                return R({"sheets": [{"properties": {"title": "Flow Log"}}]})
            return R({"values": [sheets_log.COLUMNS]})

        def post(self, url, json, timeout):
            self.calls.append(("POST", url, json))
            return R()

        def put(self, url, json, timeout):
            self.calls.append(("PUT", url, json))
            return R()

    s = S()
    res = sheets_log.setup("SHEET", "creds.json", session=s)
    assert res["added_tabs"] == ["Post Queue", "Flow Errors"]
    adds = [c for c in s.calls if c[0] == "POST"][0][2]["requests"]
    assert [a["addSheet"]["properties"]["title"] for a in adds] == ["Post Queue", "Flow Errors"]
    puts = [c for c in s.calls if c[0] == "PUT"]
    assert len(puts) == 2 and puts[0][2]["values"][0] == sheets_log.QUEUE_COLUMNS


# ---------------------------------------------------------------- n8n

N8N = ROOT / "n8n"


def _flows():
    sys.path.insert(0, str(ROOT / "scripts"))
    import make_n8n
    return make_n8n


def test_n8n_files_are_up_to_date(tmp_path):
    m = _flows()
    m.build_all(tmp_path)
    for p in tmp_path.rglob("*.json"):
        committed = N8N / p.relative_to(tmp_path)
        assert committed.exists() and committed.read_text() == p.read_text(), \
            f"{committed} is stale: run python scripts/make_n8n.py"


@pytest.mark.parametrize("brand", config.BRAND_IDS)
def test_n8n_flows_are_brand_isolated_and_wired(brand):
    files = sorted((N8N / brand).glob("*.json"))
    assert [f.name for f in files] == [f"flow-{brand}-{k}.json" for k in ("errors", "intake", "publisher")]
    for f in files:
        text = f.read_text()
        wf = json.loads(text)
        names = {n["name"] for n in wf["nodes"]}
        assert len(names) == len(wf["nodes"])
        for src, c in wf["connections"].items():
            assert src in names
            for outs in c["main"]:
                for t in outs:
                    assert t["node"] in names
        # every node except the trigger is reachable
        targets = {t["node"] for c in wf["connections"].values() for outs in c["main"] for t in outs}
        triggers = {n["name"] for n in wf["nodes"] if n["type"].endswith(("webhook", "scheduleTrigger", "errorTrigger"))}
        assert names - targets == triggers
        # no tokens; credentials only by this brand's name
        assert "EAA" not in text and "access_token" not in text
        for n in wf["nodes"]:
            for cred in (n.get("credentials") or {}).values():
                assert cred["name"] == "Flow Supabase" or brand.upper() in cred["name"]
        for other in config.BRAND_IDS:
            if other != brand:
                assert f"flow-{other}-" not in text
        # error handler on every flow
        if "errors" not in f.name:
            assert wf["settings"]["errorWorkflow"].endswith(brand.upper())
            for n in wf["nodes"]:
                if n["type"].endswith(("httpRequest",)) or n["name"].startswith("Add to"):
                    assert n.get("onError") == "continueErrorOutput", n["name"]
                    assert len(wf["connections"][n["name"]]["main"]) == 2


def test_publisher_uses_graph_v27_reels_flow():
    wf = json.loads((N8N / "sb" / "flow-sb-publisher.json").read_text())
    text = json.dumps(wf)
    for must in ("v27.0", "media_type", "REELS", "media_publish", "video_reels", "upload_phase", "file_url",
                 "PUBLISHED", "status_code"):
        assert must in text
    order = [n["name"] for n in wf["nodes"]]
    assert order.index("IG container") < order.index("IG publish") < order.index("FB start") < order.index("FB publish")


# ---------------------------------------- Luntian fix: b-roll + short footage

@pytest.fixture
def quiet_broll(tmp_path):
    """3 x 6 s scenery clips with near-silent ambience and no speech (like Luntian)."""
    d = tmp_path / "broll"
    d.mkdir()
    for i in range(3):
        f = d / f"cabin_{i}.mov"
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
                        "testsrc2=size=1920x1080:rate=30:duration=6", "-f", "lavfi", "-i",
                        "anoisesrc=d=6:a=0.002", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                        "-c:a", "aac", "-shortest", str(f)], check=True)
        (d / f"cabin_{i}.transcript.json").write_text('{"language": "en", "segments": []}')
    return d


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg needed")
def test_broll_is_not_silence_cut_and_short_footage_fits_length(quiet_broll, tmp_path):
    from tygflow.pipeline import run
    opts = config.RunOptions(brand="luntian", clips_dir=quiet_broll, out_dir=tmp_path / "runs", length=30,
                             end_card=False)
    res = run(opts, dry_run=True)
    assert res["status"] == "dry-run", res.get("error")
    plan = json.loads(Path(res["plan_path"]).read_text())
    # quiet scenery kept whole: 3 x 6 s = 18 s usable, not cut down as "dead air"
    kept = sum(b - a for r in plan["keep_ranges"].values() for a, b in r)
    assert kept > 17.5
    # 18 s of footage can't make 30 s: the reel is fitted to 15 s and says so
    assert plan["length"]["requested"] == 30 and plan["length"]["target"] == 15
    assert plan["length"]["within_tolerance"]
    assert any("instead of 30s" in w for w in res["warnings"])
    assert any("no speech" in w for w in res["warnings"])


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg needed")
def test_short_footage_renders_and_passes_verify(quiet_broll, tmp_path):
    from tygflow.pipeline import run
    opts = config.RunOptions(brand="luntian", clips_dir=quiet_broll, out_dir=tmp_path / "runs", length=30,
                             end_card=False)
    res = run(opts, dry_run=False, log_to_sheet=False)
    assert res["status"] == "success", res.get("error")
    assert abs(res["verify"]["duration"] - 15) <= 1.5


def test_tiny_footage_uses_what_there_is(quiet_broll, tmp_path):
    from tygflow import plan as plan_mod
    an = plan_mod.Analyzers()
    real_probe = an.probe
    an.probe = lambda d: real_probe(d)[:1]           # one 6 s clip only
    opts = config.RunOptions(brand="luntian", clips_dir=quiet_broll, out_dir=tmp_path / "runs", length=15,
                             end_card=False)
    p = plan_mod.build(opts, config.load_brand("luntian"), config.load_platforms(), analyzers=an, dry_run=True)
    assert p["length"]["target"] == pytest.approx(6.0, abs=0.2) and p["length"]["within_tolerance"]


# ------------------------------------------------------------ cinematic

def _cine_plan(tmp_path, durations=(9.0, 9.0, 9.0), lengths=(4.0, 4.0, 4.0)):
    clips, timeline, rec = [], [], 0.0
    for i, (d, ln) in enumerate(zip(durations, lengths)):
        clips.append({"id": f"c{i}", "path": f"/x/c{i}.mov", "duration": d, "has_audio": True})
        timeline.append({"clip_id": f"c{i}", "role": "body", "src_in": 1.0, "src_out": 1.0 + ln,
                         "rec_in": rec, "rec_out": rec + ln, "length": ln})
        rec += ln
    return {"frame": {"width": 1080, "height": 1920, "fps": 30}, "clips": clips, "timeline": timeline,
            "grade": {"mode": "cinematic", "cdl": {c["id"]: {"Slope": "1 1 1"} for c in clips}},
            "style": {"id": "cinematic", "transition": "crossfade", "transition_seconds": 0.6, "push_in": True},
            "look": {"letterbox": True}, "end_card": {"seconds": 2.5}, "render": {"path": str(tmp_path / "o.mp4")}}


def test_cinematic_graph_dissolves_without_changing_length(tmp_path):
    from tygflow import ffmpeg_backend as fb
    plan = _cine_plan(tmp_path)
    assert fb.handles(plan) == [0.6, 0.6, 0.0]
    cmd = fb.build_cmd(plan, None, tmp_path / "o.mp4")
    g = cmd[cmd.index("-filter_complex") + 1]
    assert g.count("xfade=transition=fade") == 2 and g.count("acrossfade") == 2
    assert "offset=4.000" in g and "offset=8.000" in g          # dissolves land on the planned cut points
    assert "zoompan" in g and "vignette" in g and "noise=" in g and "drawbox" in g
    # each shot reads 0.6 s of spare footage past its out-point for the dissolve
    assert cmd[cmd.index("/x/c0.mov") - 2] == "4.600"


def test_no_spare_footage_means_hard_cut(tmp_path):
    from tygflow import ffmpeg_backend as fb
    plan = _cine_plan(tmp_path, durations=(5.0, 9.0, 9.0))      # c0 ends at 5.0: no handle
    assert fb.handles(plan)[0] == 0.0
    g = fb.build_cmd(plan, None, tmp_path / "o.mp4")
    g = g[g.index("-filter_complex") + 1]
    assert "concat=n=2" in g and g.count("xfade") == 1


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg needed")
def test_cinematic_luntian_real_render(quiet_broll, tmp_path):
    from tygflow import media
    from tygflow.pipeline import run
    opts = config.RunOptions(brand="luntian", clips_dir=quiet_broll, out_dir=tmp_path / "runs", length=15,
                             style="cinematic", grade="cinematic", letterbox=True, end_card=False)
    res = run(opts, dry_run=False, log_to_sheet=False)
    assert res["status"] == "success", res.get("error")
    assert abs(res["verify"]["duration"] - 15) <= 1.5
    plan = json.loads(Path(res["plan_path"]).read_text())
    assert plan["style"]["transition"] == "crossfade" and plan["look"]["letterbox"]
    # bars really are black at the top and bottom
    out = Path(res["output"])
    raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", "3", "-i", str(out), "-frames:v", "1", "-vf",
                          "crop=1080:100:0:0,format=gray", "-f", "rawvideo", "-"], capture_output=True).stdout
    assert raw and max(raw) < 30


def test_luntian_defaults_to_cinematic_in_dashboard():
    from tygflow.ui import server
    lun = next(b for b in server.brands() if b["id"] == "luntian")
    assert lun["default_style"] == "cinematic" and lun["default_grade"] == "cinematic"
    by = {b["id"]: b for b in server.brands()}
    assert (by["sb"]["default_style"], by["sb"]["look"]) == ("cinematic", "bold_street")
    assert (by["tgb"]["default_pacing"], by["tgb"]["look"]) == ("smooth", "champagne")
    assert (by["yani"]["default_style"], by["yani"]["default_pacing"]) == ("aesthetic", "smooth")
    assert (by["aster"]["default_style"], by["aster"]["default_pacing"]) == ("dynamic", "dynamic")
    assert by["mhc"]["look"] == "bright_clean" and by["luntian"]["look"] == "earthy"


# ------------------------------------------------------------- beat sync

def _clicks(path: Path, bpm: float, secs: float = 12.0):
    """A click track: short 1 kHz blips every beat over a quiet pad."""
    period = 60.0 / bpm
    expr = f"if(lt(mod(t,{period:.4f}),0.03),0.8*sin(2*PI*1000*t),0)+0.02*sin(2*PI*110*t)"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
                    f"aevalsrc='{expr}':s=44100:d={secs}", str(path)], check=True)


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg needed")
@pytest.mark.parametrize("bpm", [62, 90, 120])
def test_beat_period_detects_tempo(tmp_path, bpm):
    f = tmp_path / "clicks.wav"
    _clicks(f, bpm)
    got = extras.beat_period(f)
    assert got is not None and abs(got - 60 / bpm) < 0.03, got


def test_beat_shot_length():
    assert extras.beat_shot_length(2.0, 0.975) == 1.95       # 2 beats of a 61.5 BPM track
    assert extras.beat_shot_length(2.0, 0.5) == 2.0          # 4 beats at 120 BPM
    assert extras.beat_shot_length(2.0, 2.4) == 2.4          # never shorter than one beat


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg needed")
def test_cinematic_with_music_cuts_on_the_beat(quiet_broll, flow_root, tmp_path):
    from tygflow import plan as plan_mod
    b = config.load_brand("luntian")
    d = extras.music_dir(b)
    d.mkdir(exist_ok=True)
    _clicks(d / "slow.wav", 62, 30)
    (d / "licenses.yaml").write_text(yaml.safe_dump({"tracks": [
        {"file": "slow.wav", "title": "Slow", "source": "own", "license": "made in-house", "proof": "test"}]}))
    opts = config.RunOptions(brand="luntian", clips_dir=quiet_broll, out_dir=tmp_path / "runs", length=10,
                             style="cinematic", grade="cinematic", music=True, end_card=False)
    p = plan_mod.build(opts, config.load_brand("luntian"), config.load_platforms(), dry_run=True)
    beat = p["music"]["beat"]
    assert abs(beat - 60 / 62) < 0.03 and p["music"]["shot"] == pytest.approx(2 * beat, abs=0.01)
    body = [s for s in p["timeline"] if s["role"] != "endcard"]
    on_beat = [s for s in body[:-1] if abs((s["rec_out"] / beat) - round(s["rec_out"] / beat)) < 0.05]
    assert len(on_beat) >= len(body[:-1]) * 0.6          # most cuts land on a beat
    assert p["length"]["target"] == 10 and p["length"]["within_tolerance"]


def test_bundled_tracks_are_licensed_and_beat_detectable():
    from tygflow import config
    from tygflow.extras import beat_period, licensed_tracks
    want = {"luntian": 62, "sb": 100, "tgb": 84, "mhc": 96, "yani": 76, "aster": 118}
    for bid, bpm in want.items():
        tracks, problems = licensed_tracks(config.load_brand(bid))
        assert tracks and not problems, (bid, problems)
        b = beat_period(Path(tracks[0]["path"]))
        assert b and abs(60 / b - bpm) < 2.5, (bid, b)


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg needed")
def test_luntian_cinematic_render_with_bundled_track(quiet_broll, tmp_path):
    from tygflow.pipeline import run
    opts = config.RunOptions(brand="luntian", clips_dir=quiet_broll, out_dir=tmp_path / "runs", length=10,
                             style="cinematic", grade="cinematic", letterbox=True, music=True, end_card=False)
    res = run(opts, dry_run=False, log_to_sheet=False)
    assert res["status"] == "success", res.get("error")
    plan = json.loads(Path(res["plan_path"]).read_text())
    assert plan["music"]["file"] == "luntian-pine-light.m4a"
    assert abs(plan["music"]["bpm"] - 62) < 2
    assert abs(res["verify"]["duration"] - 10) <= 1.0
    shutil.copy(res["output"], ROOT / "runs_demo_luntian.mp4") if os.environ.get("FLOW_KEEP_DEMO") else None


# ------------------------------------------------------------- phase A: looks, pacing, styles

from tygflow import cutlist as _cl  # noqa: E402
from tygflow import ffmpeg_backend as _fb  # noqa: E402


def test_pacing_changes_the_style():
    rules = config.load_platforms()
    smooth = rules.effective_style("cinematic", "smooth")
    snappy = rules.effective_style("cinematic", "snappy")
    assert smooth["max_segment_seconds"] >= 3.0 and smooth["transition"] == "crossfade"
    assert smooth["transition_every"] == 1 and smooth["hold_first"] == 2.0
    assert snappy["max_segment_seconds"] <= 1.5 and snappy["transition"] == "whip" and not snappy["push_in"]
    assert rules.effective_style("cinematic", "style") == rules.effective_style("cinematic", "balanced")


def test_hold_shots_keeps_length_and_holds_first_and_last():
    segs = [_cl.Segment("c00", i * 1.0, i * 1.0 + 1.0) for i in range(6)]
    out = _cl.hold_shots(segs, first=2.0, last=2.5)
    assert out[0].length >= 2.0 and out[-1].length >= 2.0
    assert abs(sum(s.length for s in out) - 6.0) < 1e-6
    assert not _cl.check(out, {"c00": 10.0})


def test_story_beats_follow_the_20s_template():
    assert [_cl.story_beat(t, 20) for t in (1, 5, 10, 16, 19)] == ["hook", "reveal", "desire", "proof", "cta"]


def test_slowmo_only_from_fast_clips():
    segs = _cl._repack([_cl.Segment("c00", 0, 3), _cl.Segment("c01", 0, 4), _cl.Segment("c00", 3, 6)])
    none = _cl.apply_slowmo(segs, fast_clips=set(), total=10)
    assert all(s.speed == 1.0 for s in none)
    slow = _cl.apply_slowmo(segs, fast_clips={"c01"}, total=10)
    s = next(x for x in slow if x.clip_id == "c01")
    assert s.speed == 0.5 and s.src_out == 2.0 and abs(s.length - 4.0) < 1e-6
    assert abs(sum(x.length for x in slow) - 10.0) < 1e-6


def _graph(plan):
    cmd = _fb.build_cmd(plan, None, Path("o.mp4"))
    return cmd[cmd.index("-filter_complex") + 1]


def _toy_plan(**style):
    clips = [{"id": f"c0{i}", "path": f"/x{i}.mov", "duration": 20.0, "has_audio": True} for i in range(3)]
    tl = []
    for i in range(6):
        tl.append({"clip_id": f"c0{i % 3}", "role": "body", "src_in": float(i), "src_out": float(i) + 2,
                   "rec_in": 2.0 * i, "rec_out": 2.0 * i + 2, "length": 2.0, "speed": 1.0})
    return {"frame": {"width": 1080, "height": 1920, "fps": 30}, "clips": clips, "timeline": tl,
            "grade": {"mode": "look", "cdl": {c["id"]: {"Slope": "1 1 1"} for c in clips}},
            "style": {"transition": "crossfade", "transition_seconds": 0.4, "transition_every": 2, **style},
            "look": {"name": "champagne", "letterbox": False}, "end_card": {"seconds": 0}}


def test_transition_only_every_other_cut_and_brand_look():
    g = _graph(_toy_plan())
    assert g.count("xfade") == 2 and g.count("concat=n=2") == 3
    assert "colorbalance=rm=0.03" in g          # champagne look applied


def test_whip_eased_push_soft_look_stabilize_and_slowmo_graph():
    p = _toy_plan(transition="whip", transition_seconds=0.18, transition_every=1, push_in=True, soft_look=True)
    p["look"]["stabilize"] = True
    p["timeline"][2]["speed"] = 0.5
    p["timeline"][2]["src_out"] = p["timeline"][2]["src_in"] + 1.0
    g = _graph(p)
    assert "transition=smoothleft" in g and "cos(PI*" in g and "gblur" in g and "deshake" in g
    assert "setpts=PTS/0.5" in g and "atempo=0.5" in g


@pytest.fixture
def fast_broll(tmp_path):
    """2 x 6 s scenery clips filmed at 60 fps, no speech."""
    d = tmp_path / "fast"
    d.mkdir()
    for i in range(2):
        f = d / f"pour_{i}.mov"
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
                        "testsrc2=size=1280x720:rate=60:duration=6", "-f", "lavfi", "-i", "anoisesrc=d=6:a=0.002",
                        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
                        str(f)], check=True)
        (d / f"pour_{i}.transcript.json").write_text('{"language": "en", "segments": []}')
    return d


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg needed")
@pytest.mark.parametrize("brand", ["yani", "aster", "tgb", "sb", "mhc"])
def test_every_brand_identity_renders(brand, fast_broll, quiet_broll, tmp_path):
    from tygflow.batch import make_opts
    for f in quiet_broll.glob("*"):
        shutil.copy(f, fast_broll / f.name)
    opts = make_opts(brand, fast_broll, {"brand_defaults": True, "length": 15, "end_card": False})
    res = run_live(opts)
    assert res["status"] == "success", res.get("error")
    plan = json.loads(Path(res["plan_path"]).read_text())
    assert plan["look"]["name"] == config.load_brand(brand).look
    assert abs(res["verify"]["duration"] - plan["length"]["target"]) <= 1.5
    if plan["options"]["style"] in ("cinematic", "dynamic", "aesthetic"):
        assert plan["music"]["file"]
        if config.load_brand(brand).raw.get("default_motion") in ("luxury_slowmo", "dynamic_movement", "fashion_film"):
            assert plan["style"]["slowmo"]                               # 60 fps clips → slow-mo shot
        assert all(t.get("story") for t in plan["timeline"])


def run_live(opts):
    from tygflow.pipeline import run
    return run(opts, dry_run=False, log_to_sheet=False)


# ------------------------------------------------------------- phase B: motion, pace, transitions, colour

def test_motion_zoom_and_transition_intensity():
    r = config.load_platforms()
    st = r.effective_style("cinematic", "balanced", "luxury_slowmo", "strong", "cross_dissolve", "subtle")
    assert st["slowmo_shots"] == 2 and st["zoom"] == pytest.approx(0.064)
    assert (st["transition"], st["transition_every"], st["transition_seconds"]) == ("crossfade", 3, 0.3)
    assert r.effective_style("cinematic", motion="static_product")["push_in"] is False
    assert r.effective_style("cinematic", transition="whip", intensity="strong")["transition_seconds"] <= 0.2
    assert r.effective_style("cinematic", transition="cross_dissolve", intensity="none")["transition"] == "cut"
    assert r.effective_style("hook_first", transition="clean_cuts")["transition_seconds"] == 0
    vs = r.effective_style("cinematic", "very_slow")
    assert vs["max_segment_seconds"] >= 4.5 and vs["transition_seconds"] == 0.8


def test_colour_sliders_protect_product_colours():
    from tygflow.looks import adjust_filter
    assert adjust_filter({}) is None and adjust_filter({"contrast": 0}) is None
    prot = adjust_filter({"saturation": 50, "temperature": 100})
    assert "vibrance" in prot and "saturation=" not in prot and "mix=0.5" in prot and "temperature=5300" in prot
    free = adjust_filter({"saturation": 50, "temperature": 100}, protect=False)
    assert "saturation=1.3" in free and "temperature=4000" in free
    assert "curves" in adjust_filter({"highlights": -30}) and "noise" in adjust_filter({"grain": 50})


def test_bad_options_are_rejected(quiet_broll):
    b, r = config.load_brand("sb"), config.load_platforms()
    for kw in ({"motion": "wobble"}, {"transition": "spin"}, {"zoom": "max"}, {"color_preset": "neon"},
               {"adjust": {"sparkle": 10}}, {"adjust": {"contrast": 500}}):
        with pytest.raises(Exception):
            config.validate_run(config.RunOptions(brand="sb", clips_dir=quiet_broll, end_card=False, **kw), b, r)


def test_travel_drift_speed_ramp_minimal_and_sliders_in_graph():
    p = _toy_plan(transition="zoom", transition_every=1, push_in=True, zoom=0.05, drift=True)
    p["look"]["adjust"] = {"temperature": 30}
    g = _graph(p)
    assert "transition=zoomin" in g and "(iw-iw/zoom)*" in g and "1+0.05*" in g and "colortemperature" in g
    m = _toy_plan(transition="crossfade", transition_every=1, story_only=True)
    for i, t in enumerate(m["timeline"]):
        t["story"] = ["hook", "hook", "reveal", "reveal", "desire", "desire"][i]
    assert _graph(m).count("xfade") == 2          # only hook→reveal and reveal→desire


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg needed")
@pytest.mark.parametrize("motion,transition,pace", [("cinematic_travel", "speed_ramp", "very_slow"),
                                                    ("dynamic_movement", "smooth_motion", "fast"),
                                                    ("luxury_slowmo", "minimal", "smooth")])
def test_phase_b_renders(motion, transition, pace, fast_broll, tmp_path):
    opts = config.RunOptions(brand="tgb", clips_dir=fast_broll, out_dir=tmp_path / "runs", length=10,
                             style="cinematic", grade="look", color_preset="warm_cinematic", pacing=pace,
                             motion=motion, transition=transition, transition_intensity="moderate",
                             adjust={"exposure": 10, "temperature": 20, "shadows": 15, "vignette": 30},
                             music=True, end_card=False)
    res = run_live(opts)
    assert res["status"] == "success", res.get("error")
    plan = json.loads(Path(res["plan_path"]).read_text())
    assert plan["look"]["name"] == "warm_cinematic" and plan["look"]["adjust"]["temperature"] == 20
    assert abs(res["verify"]["duration"] - plan["length"]["target"]) <= 1.0


# ------------------------------------------------------------- phase C: sound design

from tygflow import sound as _snd  # noqa: E402


def test_sound_settings_validate_and_db():
    s = _snd.settings({"music_volume": 999, "ambience": "none"})
    assert s["music_volume"] == 150 and s["ambience"] is None and s["ducking"] is True
    assert _snd.db(0, -12) is None and _snd.db(100, -12) == -12 and _snd.db(60, -12) == pytest.approx(-16.44, abs=0.01)
    assert _snd.validate({"ambience": "jungle"}) and _snd.validate({"loudness": 3})
    assert _snd.validate({"voiceover": "/nope/vo.m4a"})
    assert not _snd.validate({"ambience": "garden", "whoosh": True})


def test_bundled_sounds_exist_and_brand_presets():
    lib = _snd.library()
    assert all(lib[k].exists() for k in ("whoosh", "impact", "ambience_garden", "ambience_cafe", "ambience_rain"))
    assert config.brand_defaults(config.load_brand("yani"))["sound"]["asmr"] is True
    assert config.brand_defaults(config.load_brand("sb"))["sound"]["whoosh"] is True


def test_sound_events_whoosh_on_transitions_and_impact_on_reveal():
    p = _toy_plan()
    for i, t in enumerate(p["timeline"]):
        t["story"] = ["hook", "reveal", "desire", "desire", "proof", "cta"][i]
    ev = _snd.events(p, _snd.settings({"whoosh": True, "impact": True}))
    assert [r for r, _ in ev].count("whoosh") == 2 and ("impact", 2.0) in ev
    p["style"]["transition"] = "cut"
    ev = _snd.events(p, _snd.settings({"whoosh": True}))
    assert len(ev) == 4                                  # story changes on a hard-cut edit


def test_mix_graph_layers():
    lib = _snd.library()
    s = _snd.settings({"ambience": "cafe", "asmr": True, "whoosh": True})
    cmd = _snd.mix_cmd(Path("in.mp4"), Path("out.mp4"), 10.0, s=s, has_audio=True, music=lib["riser"],
                       lib=lib, evts=[("whoosh", 2.0)])
    g = cmd[cmd.index("-filter_complex") + 1]
    assert "sidechaincompress" in g and "equalizer=f=5000" in g and "adelay=2000|2000" in g and "alimiter" in g
    assert "amix=inputs=4" in g                       # clip + ducked music + ambience + whoosh


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg needed")
def test_full_sound_design_render(fast_broll, tmp_path):
    vo = tmp_path / "vo.wav"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=f=220:d=4", str(vo)], check=True)
    opts = config.RunOptions(brand="sb", clips_dir=fast_broll, out_dir=tmp_path / "runs", length=10,
                             style="cinematic", grade="look", music=True, end_card=False,
                             sound={"whoosh": True, "impact": True, "ambience": "rain", "asmr": True,
                                    "voiceover": str(vo), "music_volume": 70})
    res = run_live(opts)
    assert res["status"] == "success", res.get("error")
    assert res["sound"]["voiceover"] and res["sound"]["ambience"] == "rain"
    assert any(e["sound"] == "whoosh" for e in res["sound"]["events"])
    assert abs(res["verify"]["duration"] - 10) <= 1.0
    # the mix is actually audible
    out = subprocess.run(["ffmpeg", "-v", "info", "-i", res["output"], "-af", "volumedetect", "-f", "null", "-"],
                         capture_output=True, text=True).stderr
    mean = float(out.split("mean_volume:")[1].split("dB")[0])
    assert -45 < mean < -3


# ------------------------------------------------------------- phase D: director, QC, render log

from tygflow import director as _dir  # noqa: E402
from tygflow import qc as _qc  # noqa: E402


def test_director_offline_reads_plain_words():
    b, r = config.load_brand("yani"), config.load_platforms()
    res = _dir.direct("Luxury cinematic commercial, smooth not jumpy, warm, slow-motion coffee pour, "
                      "premium sound, 15 seconds", b, r, use_claude=False)
    o = res["options"]
    assert res["source"] == "offline" and len(res["plan"]) >= 4
    assert o["pacing"] == "smooth" and o["motion"] == "luxury_slowmo" and o["color_preset"] == "warm_cinematic"
    assert o["sound"]["asmr"] and o["sound"]["impact"] and o["length"] == 15
    assert any("60fps" in w for w in res["watch_outs"])
    with pytest.raises(ValueError):
        _dir.direct("   ", b, r, use_claude=False)


def test_director_settings_match_the_schema_and_run_options(quiet_broll):
    import jsonschema
    b, r = config.load_brand("sb"), config.load_platforms()
    raw = _dir.offline("fast hype whip outfit", b, r)
    jsonschema.validate(raw, _dir.schema(r))                 # same shape Claude must return
    o = _dir.to_options(raw["settings"])
    opts = config.RunOptions(brand="sb", clips_dir=quiet_broll, end_card=False,
                             **{k: v for k, v in o.items()})
    config.validate_run(opts, b, r)


class _FakeBlock:
    def __init__(self, text):
        self.type, self.text = "text", text


class _FakeResp:
    def __init__(self, text, stop="end_turn"):
        self.content, self.stop_reason = [_FakeBlock(text)], stop


class _FakeClient:
    def __init__(self, payload=None, stop="end_turn", boom=False):
        self.calls = []
        outer = self

        class _M:
            def create(self, **kw):
                outer.calls.append(kw)
                if boom:
                    raise RuntimeError("network down")
                return _FakeResp(json.dumps(payload), stop)

        class _B:
            messages = _M()
        self.beta = _B()


def test_director_uses_claude_with_structured_output_and_fallbacks():
    b, r = config.load_brand("tgb"), config.load_platforms()
    payload = _dir.offline("luxury smooth", b, r)
    payload["summary"] = "Slow, warm luxury film"
    fake = _FakeClient(payload)
    res = _dir.direct("make it luxury", b, r, client=fake)
    kw = fake.calls[0]
    assert res["source"] == "claude" and res["summary"] == "Slow, warm luxury film"
    assert kw["model"] == "claude-opus-5-5" and kw["fallbacks"] == "default"
    assert kw["output_config"]["format"]["type"] == "json_schema" and "thinking" not in kw
    assert "The Gold Blessing" in kw["messages"][0]["content"]
    # API trouble never blocks the edit: falls back to the offline reader
    res2 = _dir.direct("make it luxury", b, r, client=_FakeClient(boom=True))
    assert res2["source"] == "offline" and "not reachable" in res2["summary"]
    res3 = _dir.direct("make it luxury", b, r, client=_FakeClient(payload, stop="refusal"))
    assert res3["source"] == "offline"


def test_qc_blocks_bad_runs_and_flags_soft_footage(quiet_broll, tmp_path):
    from tygflow.pipeline import run
    b = config.load_brand("mhc")
    opts = config.RunOptions(brand="mhc", clips_dir=quiet_broll, out_dir=tmp_path / "runs", length=10,
                             end_card=False, adjust={"saturation": 80}, protect_colors=False, engine="ffmpeg")
    res = run(opts, dry_run=True, log_to_sheet=False)
    levels = {q["check"]: q["level"] for q in res["qc"]}
    assert levels["footage"] == "pass" and levels["product colours"] == "warn" and levels["engine"] == "pass"
    plan = json.loads(Path(res["plan_path"]).read_text())
    plan["music"] = {}
    o2 = config.RunOptions(brand="mhc", clips_dir=quiet_broll, music=True, end_card=False)
    assert _qc.failed(_qc.check(plan, o2, b))[0]["check"] == "music licence"


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg needed")
def test_render_log_records_the_real_engine(quiet_broll, tmp_path):
    opts = config.RunOptions(brand="luntian", clips_dir=quiet_broll, out_dir=tmp_path / "runs", length=10,
                             end_card=False, style="cinematic")
    res = run_live(opts)
    assert res["status"] == "success" and res["engine_used"] == "ffmpeg"
    log = json.loads(Path(res["render_log"]).read_text())
    assert log["engine_label"] == "Free engine (ffmpeg)" and log["engine_requested"] == "ffmpeg"
    assert log["output"] == res["output"] and log["timings_s"]["total"] > 0 and log["settings"]["style"] == "cinematic"
    assert log["qc"] and "ffmpeg" in log["ffmpeg"]


def test_director_api_endpoint(monkeypatch):
    from tygflow.ui import server
    monkeypatch.setattr(_dir, "credential_available", lambda: False)     # never call the real API in tests
    code, data = server.direct({"brand": "aster", "text": "fast fashion outfit changes with whips"})
    assert code == 200 and data["options"]["transition"] == "whip"
    assert server.direct({"brand": "aster", "text": ""})[0] == 400


# ------------------------------------------------------------- phase E: timeline for free Resolve

def test_fcpxml_and_edl_export(quiet_broll, tmp_path):
    import xml.etree.ElementTree as ET
    from tygflow import timeline_export as te
    from tygflow.pipeline import run
    opts = config.RunOptions(brand="luntian", clips_dir=quiet_broll, out_dir=tmp_path / "runs", length=10,
                             style="cinematic", music=True, end_card=False)
    res = run(opts, dry_run=True, log_to_sheet=False)
    files = res["timeline_files"]
    root = ET.parse(files["fcpxml"]).getroot()
    assert root.tag == "fcpxml" and root.get("version") == te.FCPXML_VERSION
    plan = json.loads(Path(res["plan_path"]).read_text())
    body = [t for t in plan["timeline"] if t["role"] != "endcard"]
    spine = root.find(".//spine")
    clips = spine.findall("asset-clip")
    assert len(clips) == len(body)
    assert all(a.find("media-rep").get("src").startswith("file://") for a in root.iter("asset"))
    assert root.find(".//asset-clip[@lane='-1']") is not None          # music on its own lane
    assert {m.get("value") for m in root.iter("marker")} >= {"HOOK"}
    edl = Path(files["edl"]).read_text()
    assert edl.startswith("TITLE:") and edl.count("FROM CLIP NAME") == len(body)


def test_fcpxml_slowmo_timemap():
    from tygflow import timeline_export as te
    p = _toy_plan()
    p["timeline"][1]["speed"] = 0.5
    p["timeline"][1]["src_out"] = p["timeline"][1]["src_in"] + 1.0
    x = te.fcpxml(p)
    assert "<timeMap>" in x and 'value="1s"' in x and 'time="2s"' in x
    assert "M2" in te.edl(p)


# ------------------------------------------------------------- clips with no sound (YANI transcribe failure)

@pytest.fixture
def mixed_clips(tmp_path):
    """A clip with no audio track, a clip whose audio ffmpeg 'cannot read', one normal clip and a photo."""
    d = tmp_path / "mixed"
    d.mkdir()
    base = ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=1080x1920:rate=30:duration=6"]
    enc = ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p"]
    subprocess.run(base + enc + ["-an", str(d / "a_silent.mov")], check=True)
    for name in ("b_spatial.mov", "c_normal.mov"):
        subprocess.run(base + ["-f", "lavfi", "-i", "anoisesrc=d=6:a=0.01"] + enc + ["-c:a", "aac", "-shortest",
                       str(d / name)], check=True)
    (d / "c_normal.transcript.json").write_text('{"language": "tl", "segments": []}')
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=1080x1920", "-frames:v", "1",
                    str(d / "menu_photo.jpg")], check=True)
    return d


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg needed")
def test_silent_and_unreadable_audio_clips_do_not_fail_transcribe(mixed_clips, monkeypatch):
    from tygflow import transcribe as tr
    from tygflow.errors import FlowError
    called = []

    def fake_whisper(path):
        called.append(Path(path).name)
        raise FlowError("transcribe", "ffmpeg failed: [out#0/f32le @ 0x1] Output file does not contain any stream "
                                      "| Error opening output file -.")
    monkeypatch.setattr(tr, "_whisper", fake_whisper)
    opts = config.RunOptions(brand="yani", clips_dir=mixed_clips, out_dir=mixed_clips.parent / "runs", length=15,
                             end_card=False)
    res = run_live(opts)
    assert res["status"] == "success", res.get("error")
    assert called == ["b_spatial.mov"]                      # the clip with no audio track never reaches ffmpeg/Whisper
    plan = json.loads(Path(res["plan_path"]).read_text())
    names = {Path(c["path"]).name: c for c in plan["clips"]}
    assert set(names) == {"a_silent.mov", "b_spatial.mov", "c_normal.mov"}   # the photo is ignored
    assert names["a_silent.mov"]["has_audio"] is False and names["b_spatial.mov"]["has_audio"] is False
    warn = " ".join(res.get("warnings", []))
    assert "a_silent.mov has no sound" in warn and "b_spatial.mov: its sound could not be read" in warn
    assert Path(res["output"]).exists()


def test_other_transcribe_errors_still_fail():
    from tygflow import transcribe as tr
    from tygflow.errors import FlowError
    assert tr.no_audio_error(FlowError("transcribe", "Output file does not contain any stream"))
    assert not tr.no_audio_error(FlowError("transcribe", "model download failed"))
