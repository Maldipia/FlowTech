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
