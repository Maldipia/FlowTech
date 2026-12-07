"""Dashboard server: endpoints, path guards, and a full Edit-the-video job."""

import json
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from tygflow.ui import server


@pytest.fixture
def ui(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "runs_root", lambda: tmp_path / "runs")
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}", tmp_path
    httpd.shutdown()


def call(url, body=None, headers=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def test_page_and_state(ui):
    base, _ = ui
    code, html = call(base + "/")
    assert code == 200 and b"Edit the video" in html
    code, raw = call(base + "/api/state")
    st = json.loads(raw)
    assert {b["id"] for b in st["brands"]} == {"mhc", "tgb", "sb", "yani", "luntian", "aster"}
    assert st["status"]["engine"] == "ffmpeg"


def test_guards(ui):
    base, _ = ui
    assert call(base + "/media?path=/etc/passwd")[0] == 403
    assert call(base + "/api/reveal", {"path": "/etc/passwd"})[0] == 403
    assert call(base + "/api/run", {}, {"Origin": "http://evil.example"})[0] == 403


def test_edit_the_video_job(ui, sb_samples):
    base, tmp = ui
    code, raw = call(base + "/api/folder-info", {"path": str(sb_samples)})
    assert json.loads(raw)["count"] == 3
    import tygflow.pipeline as pl
    real = pl.run

    def run_in_tmp(opts, **kw):           # keep outputs inside the test's runs root
        opts.out_dir = tmp / "runs"
        return real(opts, **kw)
    pl_run = pytest.MonkeyPatch()
    pl_run.setattr(pl, "run", run_in_tmp)
    try:
        code, raw = call(base + "/api/run", {"brand": "sb", "clips": str(sb_samples), "length": 15})
        assert code == 202
        jid = json.loads(raw)["id"]
        assert call(base + "/api/run", {"brand": "sb", "clips": str(sb_samples)})[0] == 409  # one at a time
        for _ in range(300):
            job = json.loads(call(base + f"/api/job/{jid}")[1])
            if job["status"] == "done":
                break
            time.sleep(0.5)
    finally:
        pl_run.undo()
    r = job["result"]
    assert r["status"] == "success", r.get("error")
    assert "Rendering the video" in job["steps"] and "Burning in captions" in job["steps"]
    code, head = call(base + "/media?path=" + urllib.request.quote(r["output"]), headers={"Range": "bytes=0-99"})
    assert code == 206 and len(head) == 100


def test_state_has_post_queue_watch_and_brand_extras(ui):
    base, _ = ui
    st = json.loads(call(base + "/api/state")[1])
    sb = next(b for b in st["brands"] if b["id"] == "sb")
    assert sb["slot_id"] == "product" and "music" in sb and "has_n8n" in sb and "has_intro" in sb
    assert st["queue"] == [] and st["watch"]["on"] is False


def test_post_endpoint_guards(ui, tmp_path):
    base, tmp = ui
    assert call(base + "/api/post", {"brand": "sb", "run_id": "../../etc"})[0] == 400
    assert call(base + "/api/post", {"brand": "sb", "run_id": "Flow_sb_20261207_1"})[0] == 404
    run_dir = tmp / "runs" / "sb" / "Flow_sb_20261207_1"
    run_dir.mkdir(parents=True)
    (run_dir / "post.json").write_text("{}")
    outside = tmp_path / "x.mp4"
    outside.write_bytes(b"x")
    assert call(base + "/api/post", {"brand": "sb", "run_id": "Flow_sb_20261207_1", "video": str(outside)})[0] == 403


def test_post_endpoint_queues_via_n8n(ui, monkeypatch):
    base, tmp = ui
    from tygflow import config, postcopy, publish
    run_dir = tmp / "runs" / "sb" / "Flow_sb_20261207_3"
    run_dir.mkdir(parents=True)
    post = postcopy.compose(config.load_brand("sb"), config.load_platforms(), slot="product", run_id="r")
    (run_dir / "post.json").write_text(json.dumps(post))
    video = run_dir / "Flow_sb_20261207_3_final.mp4"
    video.write_bytes(b"x")
    calls = []
    real = publish.queue_post
    monkeypatch.setattr(publish, "queue_post", lambda **kw: calls.append(kw) or {
        "run_id": kw["run_id"], "brand": kw["brand_id"], "slot": "product",
        "scheduled_at": "2026-12-14T19:00:00+08:00", "status": "queued"})
    code, raw = call(base + "/api/post", {"brand": "sb", "run_id": "Flow_sb_20261207_3", "video": str(video)})
    assert code == 200 and json.loads(raw)["status"] == "queued"
    assert calls[0]["video"] == video and calls[0]["post_time"] == "19:00"
    monkeypatch.setattr(publish, "queue_post", real)
    monkeypatch.setattr(publish.secrets, "get", lambda n, **k: None)
    code, raw = call(base + "/api/post", {"brand": "sb", "run_id": "Flow_sb_20261207_3", "video": str(video)})
    assert code == 502 and "n8n" in json.loads(raw)["error"]


def test_batch_and_watch_endpoints(ui, tmp_path, monkeypatch):
    base, tmp = ui
    assert call(base + "/api/batch", {"root": str(tmp_path / "nope")})[0] == 400
    root = tmp_path / "batch"
    (root / "sb").mkdir(parents=True)
    (root / "sb" / "a.mp4").write_bytes(b"x")
    from tygflow import batch as batch_mod
    monkeypatch.setattr(batch_mod, "batch", lambda r, **kw: {
        "results": {"sb": {"status": "success", "run_id": "Flow_sb_20261207_1", "output": "o.mp4"},
                    "tgb": {"status": "skipped", "reason": "no clips"}},
        "done": ["sb"], "failed": [], "skipped": ["tgb"]})
    code, raw = call(base + "/api/batch", {"root": str(root), "length": 15})
    assert code == 202
    jid = json.loads(raw)["id"]
    for _ in range(50):
        job = json.loads(call(base + f"/api/job/{jid}")[1])
        if job["status"] == "done":
            break
        time.sleep(0.1)
    assert job["kind"] == "batch" and job["result"]["done"] == ["sb"]
    inbox = tmp_path / "inbox"
    code, raw = call(base + "/api/watch", {"on": True, "inbox": str(inbox), "interval": 0.05, "settle": 0})
    w = json.loads(raw)
    assert code == 200 and w["on"] and (inbox / "sb").is_dir() and (inbox / "_done").is_dir()
    code, raw = call(base + "/api/watch", {"on": False})
    assert json.loads(raw)["on"] is False


def test_build_version_and_beat_sync_tile():
    from tygflow.ui import server
    assert server.build_version()
    html = (server.HERE / "index.html").read_text()
    assert "'Beat sync'" in html and "soon: 'SOON' }," not in html.split("'Beat sync'")[1].split("\n")[0]
    assert 'id="ver"' in html


def test_no_coming_soon_tiles():
    """Pia read greyed 'SOON' / 'PHASE 3' tiles as broken features: only working controls are shown."""
    from tygflow.ui import server
    html = (server.HERE / "index.html").read_text()
    for gone in ("soon: 'SOON'", "PHASE 2", "PHASE 3", "PHASE 4", "Hook versions to test", "Price card from Sheet"):
        assert gone not in html
    for tile in ("'Steady shots'", "'Slow motion'", "'Beat sync'", "'Cinema bars'"):
        assert tile in html
