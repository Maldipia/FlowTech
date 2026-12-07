"""Run the generated SoleBlessing n8n flows inside a real n8n against mock
Supabase + Graph API servers (no real tokens, nothing is posted).

    FLOW_N8N_HOME=/path/with/node_modules/n8n  python scripts/n8n_live_test.py

What is checked:
  Publisher: IG container (REELS, video_url, caption) -> waits while
    IN_PROGRESS -> media_publish -> FB video_reels start -> rupload with
    file_url header -> finish PUBLISHED with the FB caption -> "Mark posted".
    Then the same with Instagram returning ERROR -> "Mark failed", nothing published.
  Intake (sign): webhook with the shared secret -> Supabase signed upload URL
    -> reply {upload_url, video_url}; wrong secret -> 403; other brand -> 403.
Google Sheets nodes are swapped for Code nodes of the same name (Google
can't be mocked), so every expression that reads them still runs.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
N8N_HOME = Path(os.environ.get("FLOW_N8N_HOME", "/tmp/n8n-test"))
LOG: list[dict] = []
STATE = {"ig_status": ["IN_PROGRESS", "FINISHED"], "polls": 0}


class Mock(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, data):
        raw = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _record(self, method):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n).decode() if n else ""
        LOG.append({"method": method, "path": self.path, "body": body,
                    "auth": self.headers.get("Authorization"), "file_url": self.headers.get("file_url"),
                    "apikey": self.headers.get("apikey")})
        return body

    def do_GET(self):  # noqa: N802
        self._record("GET")
        if self.path.startswith("/graph/C1"):
            seq = STATE["ig_status"]
            s = seq[min(STATE["polls"], len(seq) - 1)]
            STATE["polls"] += 1
            return self._send(200, {"status_code": s, "id": "C1"})
        self._send(404, {"error": "nope"})

    def do_POST(self):  # noqa: N802
        body = self._record("POST")
        p = self.path
        if p.startswith("/storage/v1/object/upload/sign/flow-reels/sb/"):
            obj = p.split("/sign/")[1]
            return self._send(200, {"url": f"/object/upload/sign/{obj}?token=TKN"})
        if p == "/graph/IGSB/media":
            return self._send(200, {"id": "C1"})
        if p == "/graph/IGSB/media_publish":
            return self._send(200, {"id": "M1"})
        if p == "/graph/PAGESB/video_reels":
            if "upload_phase=start" in body:
                return self._send(200, {"video_id": "V1", "upload_url": "x"})
            return self._send(200, {"success": True})
        if p == "/rupload/V1":
            return self._send(200, {"success": True})
        self._send(404, {"error": "unknown " + p})


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def n8n(env, *args, timeout=300) -> subprocess.CompletedProcess:
    return subprocess.run(["node", str(N8N_HOME / "node_modules/n8n/bin/n8n"), *args], env=env,
                          capture_output=True, text=True, timeout=timeout)


def sheet_stub(node: dict, js: str) -> dict:
    return {"id": node["id"], "name": node["name"], "type": "n8n-nodes-base.code", "typeVersion": 2,
            "position": node["position"], "parameters": {"jsCode": js}}


def patch(wf: dict, mock: str, rows: list[dict] | None = None) -> dict:
    wf = json.loads(json.dumps(wf))
    for n in wf["nodes"]:
        if n["name"] == "Config":
            for a in n["parameters"]["assignments"]["assignments"]:
                a["value"] = {"sheet_id": "SHEET", "ig_user_id": "IGSB", "page_id": "PAGESB",
                              "supabase_url": mock, "graph": mock + "/graph",
                              "rupload": mock + "/rupload"}.get(a["name"], a["value"])
        if n["type"] == "n8n-nodes-base.scheduleTrigger":      # `n8n execute` needs a manual trigger
            n["type"], n["typeVersion"], n["parameters"] = "n8n-nodes-base.manualTrigger", 1, {}
        if n["name"] == "Wait 60s":
            n["parameters"]["amount"] = 1
    stubs = {
        "Read Post Queue": f"return {json.dumps([{'json': r} for r in (rows or [])])};",
        "Mark posting": "return [{ json: { marked: 'posting' } }];",
        "Mark posted": "return [{ json: { marked: 'posted', ig: $('IG publish').first().json.id } }];",
        "Mark failed": "return [{ json: { marked: 'failed', why: $json } }];",
        "Add to Post Queue": "return [{ json: { added: true } }];",
    }
    wf["nodes"] = [sheet_stub(n, stubs[n["name"]]) if n["name"] in stubs else n for n in wf["nodes"]]
    wf["settings"].pop("errorWorkflow", None)
    return wf


def main() -> int:
    mport, nport = free_port(), free_port()
    mock = f"http://127.0.0.1:{mport}"
    srv = ThreadingHTTPServer(("127.0.0.1", mport), Mock)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    tmp = Path(tempfile.mkdtemp(prefix="n8n-live-"))
    env = {**os.environ, "N8N_USER_FOLDER": str(tmp), "N8N_DIAGNOSTICS_ENABLED": "false", "N8N_PORT": str(nport),
           "N8N_ENCRYPTION_KEY": "test-only-key", "N8N_RUNNERS_ENABLED": "false",
           "N8N_SECURE_COOKIE": "false", "N8N_LISTEN_ADDRESS": "127.0.0.1", "N8N_HIDE_USAGE_PAGE": "true", "DB_SQLITE_POOL_SIZE": "1"}
    creds = [
        {"id": "flow-sb-intake", "name": "Flow SB intake secret", "type": "httpHeaderAuth",
         "data": {"name": "X-Flow-Secret", "value": "TEST-SECRET"}},
        {"id": "flow-sb-meta", "name": "Meta SB page token", "type": "httpHeaderAuth",
         "data": {"name": "Authorization", "value": "OAuth TEST-TOKEN"}},
        {"id": "flow-supabase", "name": "Flow Supabase", "type": "supabaseApi",
         "data": {"host": mock, "serviceRole": "TEST-SERVICE-ROLE"}},
        {"id": "flow-sb-sheets", "name": "Flow SB Google service account", "type": "googleApi",
         "data": {"email": "x@y.iam.gserviceaccount.com", "privateKey": "x"}},
    ]
    (tmp / "creds.json").write_text(json.dumps(creds))
    r = n8n(env, "import:credentials", f"--input={tmp / 'creds.json'}")
    assert r.returncode == 0, r.stderr[-800:]
    ok = True

    def check(name, cond, info=""):
        nonlocal ok
        print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"  {info}"))
        ok = ok and bool(cond)

    # ---------------------------------------------------------- publisher
    pub = json.loads((ROOT / "n8n/sb/flow-sb-publisher.json").read_text())
    due = {"run_id": "Flow_sb_20261207_1", "brand": "sb", "slot": "product", "status": "queued",
           "scheduled_unix": "1", "video_url": mock + "/v.mp4", "ig_caption": "IG cap #SoleBlessing",
           "fb_caption": "FB cap #SoleBlessing"}
    later = {**due, "run_id": "Flow_sb_20991231_1", "scheduled_unix": "4102444800"}
    other = {**due, "run_id": "Flow_tgb_1", "brand": "tgb"}
    for label, seq, rows in (("happy", ["IN_PROGRESS", "FINISHED"], [later, other, due]),
                             ("ig-error", ["ERROR"], [due]), ("nothing-due", ["FINISHED"], [later])):
        LOG.clear()
        STATE.update(ig_status=seq, polls=0)
        wf = patch(pub, mock, rows)
        wf["id"] = f"pub{label.replace('-', '')}"
        f = tmp / f"pub-{label}.json"
        f.write_text(json.dumps(wf))
        r = n8n(env, "import:workflow", f"--input={f}")
        assert r.returncode == 0, r.stderr[-800:]
        r = n8n(env, "execute", f"--id={wf['id']}", "--rawOutput", timeout=400)
        paths = [(x["method"], x["path"].split("?")[0]) for x in LOG]
        if label == "happy":
            check("publisher ran", r.returncode == 0, r.stdout[-600:] + r.stderr[-600:])
            check("IG container is a REELS with video_url + caption",
                  any(x["path"] == "/graph/IGSB/media" and "media_type=REELS" in x["body"]
                      and "IG%20cap" in x["body"].replace("+", "%20") for x in LOG), LOG[:1])
            check("waited while IN_PROGRESS (2 status polls)", paths.count(("GET", "/graph/C1")) == 2, paths)
            check("IG published once", paths.count(("POST", "/graph/IGSB/media_publish")) == 1, paths)
            up = [x for x in LOG if x["path"] == "/rupload/V1"]
            check("FB upload sends file_url header", up and up[0]["file_url"] == mock + "/v.mp4", up)
            fin = [x for x in LOG if x["path"] == "/graph/PAGESB/video_reels" and "finish" in x["body"]]
            check("FB finish PUBLISHED with FB caption", fin and "video_state=PUBLISHED" in fin[0]["body"]
                  and "FB%20cap" in fin[0]["body"].replace("+", "%20"), fin)
            check("token sent as header, never in URL", all(x["auth"] == "OAuth TEST-TOKEN" for x in LOG
                                                             if x["path"].startswith(("/graph", "/rupload")))
                  and not any("TEST-TOKEN" in x["path"] for x in LOG))
            check("only the one due SB row was posted (not the future one, not another brand's)",
                  paths.count(("POST", "/graph/IGSB/media")) == 1, paths)
            check("ended at Mark posted", '"marked": "posted"' in r.stdout or "posted" in r.stdout, r.stdout[-400:])
        elif label == "ig-error":
            check("IG ERROR -> nothing published", ("POST", "/graph/IGSB/media_publish") not in paths
                  and not any(p[1].startswith("/rupload") for p in paths), paths)
            check("IG ERROR -> Mark failed", "failed" in r.stdout, r.stdout[-400:] + r.stderr[-400:])
        else:
            check("nothing due -> no Graph calls", paths == [], paths)

    # ------------------------------------------------------------- intake
    intake = patch(json.loads((ROOT / "n8n/sb/flow-sb-intake.json").read_text()), mock)
    intake["id"] = "intakesb"
    intake["active"] = True
    f = tmp / "intake.json"
    f.write_text(json.dumps(intake))
    r = n8n(env, "import:workflow", f"--input={f}")
    assert r.returncode == 0, r.stderr[-800:]
    n8n(env, "update:workflow", "--id=intakesb", "--active=true")
    start_log = (tmp / "start.log").open("w")
    proc = subprocess.Popen(["node", str(N8N_HOME / "node_modules/n8n/bin/n8n"), "start"], env=env,
                            stdout=start_log, stderr=subprocess.STDOUT, text=True)
    print("n8n start log:", tmp / "start.log")
    try:
        url = f"http://127.0.0.1:{nport}/webhook/flow-sb-intake"

        def post(body, secret="TEST-SECRET"):
            req = urllib.request.Request(url, data=json.dumps(body).encode(),
                                         headers={"Content-Type": "application/json", "X-Flow-Secret": secret})
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    return resp.status, json.loads(resp.read() or b"{}")
            except urllib.error.HTTPError as e:
                raw = e.read()
                try:
                    return e.code, json.loads(raw or b"{}")
                except ValueError:
                    return e.code, {"raw": raw[:200].decode(errors="replace")}

        for _ in range(120):
            try:
                code, _ = post({"action": "ping", "brand": "sb"})
                if code != 404:
                    break
            except urllib.error.URLError:
                pass
            time.sleep(1)
        LOG.clear()
        code, data = post({"action": "sign", "brand": "sb", "run_id": "r1", "filename": "Flow_sb_1.mp4"})
        check("sign returns upload_url + public video_url", code == 200
              and data.get("upload_url", "").startswith(mock + "/storage/v1/object/upload/sign/flow-reels/sb/Flow_sb_1.mp4?token=")
              and data.get("video_url") == mock + "/storage/v1/object/public/flow-reels/sb/Flow_sb_1.mp4", (code, data))
        check("Supabase called with service role (server side only)", LOG and LOG[0]["apikey"] == "TEST-SERVICE-ROLE", LOG)
        code, data = post({"action": "queue", "brand": "sb", "run_id": "r1", "captions": {}})
        check("queue answers ok", code == 200 and data.get("ok") is True, (code, data))
        code, _ = post({"action": "sign", "brand": "sb"}, secret="WRONG")
        check("wrong secret refused", code in (401, 403), code)
        code, data = post({"action": "sign", "brand": "tgb", "filename": "x.mp4"})
        check("other brand refused", code == 403, (code, data))
        code, data = post({"action": "dance", "brand": "sb"})
        check("unknown action refused", code == 400, (code, data))
    finally:
        proc.terminate()
        try:
            proc.wait(20)
        except subprocess.TimeoutExpired:
            proc.kill()
        srv.shutdown()
    print("ALL PASS" if ok else "SOME CHECKS FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
