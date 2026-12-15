"""Local dashboard for /flow: `python -m tygflow ui` (or double-click Flow.command).

Stdlib only. Binds to 127.0.0.1, so nothing is reachable from other devices.
Media and "show in Finder" only work for files inside the runs folder.
"""

from __future__ import annotations

import csv
import json
import mimetypes
import os
import platform
import re
import shutil
import subprocess
import threading
import uuid
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from .. import batch as batch_mod, broll, config, director, extras, ingest, looks, media, postcopy, publish, sound
from ..errors import FlowError

HERE = Path(__file__).resolve().parent
_JOBS: dict[str, dict[str, Any]] = {}
_LOCK = threading.Lock()
_WATCH: dict[str, Any] = {"on": False, "inbox": None, "thread": None, "stop": None, "log": [], "watcher": None}
RUN_KEYS = ("style", "grade", "format", "length", "captions", "end_card", "auto_hook", "cut_silence",
            "music", "intro", "slot")


def runs_root() -> Path:
    return config.project_root() / "runs"


def _inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


# ------------------------------------------------------------------ state

def status() -> dict[str, Any]:
    try:
        import faster_whisper  # noqa: F401
        whisper = True
    except ImportError:
        whisper = False
    ff = shutil.which(media.tool("ffmpeg")) is not None
    from ..env import resolve_paths
    resolve_installed = Path(resolve_paths()["RESOLVE_SCRIPT_LIB"]).exists()
    return {"engine": "ffmpeg", "ffmpeg": ff, "whisper": whisper, "ready": ff,
            "resolve_installed": resolve_installed,
            "os": "mac" if platform.system() == "Darwin" else platform.system().lower()}


def brands() -> list[dict[str, Any]]:
    out = []
    for bid in config.BRAND_IDS:
        try:
            b = config.load_brand(bid)
        except FlowError as exc:
            out.append({"id": bid, "error": str(exc)})
            continue
        tracks, problems = extras.licensed_tracks(b)
        out.append({
            "id": bid, "name": b.name, "what": b["what"], "accent": b["accent"], "voice": b["voice"],
            "hook": b["hook"], "slot": b["default_slot"], "cta": b.cta, "grade": b["grade"]["preset"],
            "has_lut": bool(b.lut_path and b.lut_path.exists()), "has_sheet": bool(b.sheet_id),
            "slot_id": postcopy.slot_from_label(b["default_slot"]),
            "default_style": b.raw.get("default_style", "hook_first"),
            "default_grade": config.brand_defaults(b)["grade"],
            "default_pacing": b.raw.get("default_pacing", "style"),
            "default_motion": b.raw.get("default_motion", "style"),
            "default_transition": b.raw.get("default_transition", "style"),
            "default_transition_intensity": b.raw.get("default_transition_intensity", "style"),
            "default_sound": sound.settings(b.raw.get("sound")),
            "look": b.look, "look_label": looks.label(b.look),
            "identity": next((ln[len("# Editing identity: "):] for ln in (b.dir / "brand.yaml").read_text(
                encoding="utf-8").splitlines() if ln.startswith("# Editing identity: ")), ""),
            "music": len(tracks), "music_problems": problems,
            "has_intro": bool(extras.intro_path(b) and extras.intro_path(b).exists()),
            "has_n8n": all(publish.endpoint(bid)),
        })
    return out


def history(limit: int = 25) -> list[dict[str, str]]:
    path = runs_root() / "flow_log.csv"
    if not path.exists():
        return []
    with path.open(encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    return list(reversed(rows))[:limit]


def post_queue(limit: int = 20) -> list[dict[str, Any]]:
    rows = []
    for b in config.BRAND_IDS:
        for q in publish.load_queue(runs_root(), b):
            rows.append({k: q.get(k) for k in ("run_id", "brand", "slot", "scheduled_at", "status", "error")})
    rows.sort(key=lambda r: r["scheduled_at"] or "", reverse=True)
    return rows[:limit]


def folder_info(path: str) -> dict[str, Any]:
    p = Path(path).expanduser()
    if not p.is_dir():
        return {"ok": False, "error": "Folder not found"}
    files = sorted(x for x in p.iterdir() if x.is_file() and x.suffix.lower() in ingest.VIDEO_EXTS
                   and not x.name.startswith("."))
    total = 0.0
    for f in files:
        try:
            total += float((media.ffprobe(f).get("format") or {}).get("duration") or 0)
        except FlowError:
            pass
    return {"ok": True, "path": str(p.resolve()), "count": len(files), "seconds": round(total, 1),
            "names": [f.name for f in files]}


def choose_folder() -> str | None:
    if platform.system() != "Darwin":
        return None
    proc = subprocess.run(["osascript", "-e", 'POSIX path of (choose folder with prompt "Pick the clip folder")'],
                          capture_output=True, text=True, timeout=600)
    return proc.stdout.strip() or None


def choose_image() -> str | None:
    if platform.system() != "Darwin":
        return None
    proc = subprocess.run(["osascript", "-e", 'POSIX path of (choose file with prompt "Pick your product photo" '
                           'of type {"public.image"})'], capture_output=True, text=True, timeout=600)
    return proc.stdout.strip() or None


def broll_state() -> dict[str, Any]:
    return {"tiers": {k: {"label": t["label"], "php": {n: broll.estimate(k, 1, n)["php_each"] for n in range(5, 9)},
                          "provider": t["provider"]} for k, t in broll.TIERS.items()},
            "keys": {"fal": bool(broll.key_for("quality")), "replicate": bool(broll.key_for("replicate"))},
            "max": broll.MAX_CLIPS, "usd_php": broll.USD_PHP}


def broll_options(body: dict[str, Any]) -> dict[str, Any]:
    """AI b-roll is per single edit only (a batch never spends on AI clips)."""
    n = int(body.get("ai_broll") or 0)
    if not n:
        return {}
    img = str(body.get("ai_broll_image") or "").strip()
    return {"ai_broll": n, "ai_broll_tier": str(body.get("ai_broll_tier") or "quality"),
            "ai_broll_seconds": int(body.get("ai_broll_seconds") or 5),
            "ai_broll_idea": str(body.get("ai_broll_idea") or "").strip() or None,
            "ai_broll_image": Path(img).expanduser() if img else None,
            "ai_broll_budget": float(body.get("ai_broll_budget") or broll.DEFAULT_BUDGET_PHP),
            "ai_broll_shots": [{"title": str(x.get("title", "")), "prompt": str(x.get("prompt", ""))}
                               for x in (body.get("ai_broll_shots") or []) if isinstance(x, dict)][:n] or None}


def broll_preview(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    """Shot prompts + price for the AI b-roll. Spends nothing."""
    try:
        b = config.load_brand(str(body.get("brand", "")))
        o = broll_options({**body, "ai_broll": body.get("ai_broll") or 1})
        tier = broll.effective_tier(o["ai_broll_tier"], bool(o["ai_broll_image"]))
        p = broll.write_prompts(b, o["ai_broll"], o["ai_broll_idea"], image=bool(o["ai_broll_image"]),
                                seed=o["ai_broll_idea"] or "")
        return 200, {**p, "estimate": broll.estimate(tier, len(p["shots"]), o["ai_broll_seconds"])}
    except (ValueError, TypeError) as exc:
        return 400, {"error": f"bad options: {exc}"}
    except FlowError as exc:
        return 400, {"error": exc.message, "hint": exc.hint}


def choose_audio() -> str | None:
    if platform.system() != "Darwin":
        return None
    proc = subprocess.run(["osascript", "-e", 'POSIX path of (choose file with prompt "Pick your voice-over recording" '
                           'of type {"public.audio"})'], capture_output=True, text=True, timeout=600)
    return proc.stdout.strip() or None


# ------------------------------------------------------------------- jobs

def base_options(body: dict[str, Any]) -> dict[str, Any]:
    """Run options shared by a single edit, a batch and the watch folder."""
    out: dict[str, Any] = {
        "style": str(body.get("style", "hook_first")), "grade": str(body.get("grade", "natural")),
        "format": str(body.get("format", "9:16")), "length": int(body.get("length", 30)),
        "captions": bool(body.get("captions", True)), "end_card": bool(body.get("end_card", True)),
        "auto_hook": bool(body.get("auto_hook", True)), "cut_silence": bool(body.get("cut_silence", True)),
        "music": bool(body.get("music", False)), "intro": bool(body.get("intro", False)),
        "letterbox": bool(body.get("letterbox", False)),
        "pacing": str(body.get("pacing", "style")), "stabilize": bool(body.get("stabilize", False)),
        "motion": str(body.get("motion", "style")), "zoom": str(body.get("zoom", "style")),
        "transition": str(body.get("transition", "style")),
        "transition_intensity": str(body.get("transition_intensity", "style")),
        "color_preset": str(body["color_preset"]) if body.get("color_preset") else None,
        "adjust": {str(k): float(v) for k, v in (body.get("adjust") or {}).items() if float(v)},
        "protect_colors": bool(body.get("protect_colors", True)),
        "sound": {k: v for k, v in (body.get("sound") or {}).items() if k in sound.SOUND_KEYS},
        "brand_defaults": bool(body.get("brand_defaults", False)),
        "queue_post": bool(body.get("queue_post", False)),
        "engine": "resolve" if body.get("engine") == "resolve" else "ffmpeg"}
    if body.get("slot"):
        out["slot"] = str(body["slot"])
    return out


def _busy() -> bool:
    return any(j["status"] == "running" for j in _JOBS.values())


def _new_job(kind: str, dry_run: bool) -> dict[str, Any]:
    jid = uuid.uuid4().hex[:10]
    job = {"id": jid, "kind": kind, "status": "running", "steps": [], "result": None, "dry_run": dry_run}
    _JOBS[jid] = job
    return job


def start_job(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    with _LOCK:
        if _busy():
            return 409, {"error": "An edit is already running. Wait for it to finish."}
        try:
            opts = config.RunOptions(brand=str(body["brand"]), clips_dir=Path(str(body["clips"])).expanduser(),
                                     after_render="export", **broll_options(body),
                                     **{k: v for k, v in base_options(body).items() if k != "brand_defaults"})
        except (KeyError, ValueError, TypeError) as exc:
            return 400, {"error": f"bad options: {exc}"}
        job = _new_job("run", bool(body.get("dry_run")))

    def work():
        from ..pipeline import run
        try:
            res = run(opts, dry_run=job["dry_run"], progress=lambda m: job["steps"].append(m))
        except Exception as exc:  # noqa: BLE001 — pipeline already catches; this is a last guard
            res = {"status": "failed", "error": {"step": "unknown", "message": str(exc), "hint": None}}
        job["result"] = _summarise(res)
        job["status"] = "done"

    threading.Thread(target=work, daemon=True).start()
    return 202, {"id": job["id"]}


def start_batch(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    root = Path(str(body.get("root", ""))).expanduser()
    if not root.is_dir():
        return 400, {"error": "Batch folder not found"}
    with _LOCK:
        if _busy():
            return 409, {"error": "An edit is already running. Wait for it to finish."}
        try:
            base = base_options(body)
        except (ValueError, TypeError) as exc:
            return 400, {"error": f"bad options: {exc}"}
        base.pop("slot", None)                 # each brand uses its own slot
        job = _new_job("batch", bool(body.get("dry_run")))

    def work():
        try:
            res = batch_mod.batch(root, base=base, dry_run=job["dry_run"], progress=lambda m: job["steps"].append(m))
            res["results"] = {b: (_summarise(r) if r.get("status") != "skipped" else r)
                              for b, r in res["results"].items()}
        except Exception as exc:  # noqa: BLE001
            res = {"error": {"step": "batch", "message": str(exc)}, "results": {}, "done": [], "failed": [],
                   "skipped": []}
        job["result"] = res
        job["status"] = "done"

    threading.Thread(target=work, daemon=True).start()
    return 202, {"id": job["id"]}


def queue_post(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    brand, run_id = str(body.get("brand", "")), str(body.get("run_id", ""))
    if brand not in config.BRAND_IDS or not re.fullmatch(r"Flow_[a-z0-9]+_\d{8}_\d+", run_id):
        return 400, {"error": "bad brand or run id"}
    run_dir = runs_root() / brand / run_id
    post_json = run_dir / "post.json"
    if not post_json.exists():
        return 404, {"error": "this run has no caption yet"}
    video = Path(str(body.get("video", "")))
    if not (_inside(video, run_dir) and video.is_file()):
        return 403, {"error": "video must be this run's own file"}
    post = json.loads(post_json.read_text(encoding="utf-8"))
    copy = postcopy.load_copy(config.load_brand(brand))
    try:
        entry = publish.queue_post(brand_id=brand, run_id=run_id, video=video, post=post, runs_root=runs_root(),
                                   post_time=str(copy.get("post_time", "19:00")),
                                   tz=copy.get("timezone", "Asia/Manila"), slot=body.get("slot") or None)
    except FlowError as exc:
        return 502, {"error": exc.message, "hint": exc.hint, "step": exc.step}
    return 200, entry


def watch_state() -> dict[str, Any]:
    inbox = _WATCH["inbox"] or batch_mod.default_inbox()
    return {"on": _WATCH["on"], "inbox": str(inbox) if inbox else None, "log": _WATCH["log"][-20:]}


def set_watch(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    on = bool(body.get("on"))
    if not on:
        if _WATCH["stop"]:
            _WATCH["stop"].set()
        _WATCH.update(on=False, thread=None, stop=None)
        return 200, watch_state()
    if _WATCH["on"]:
        return 200, watch_state()
    raw = str(body.get("inbox") or "").strip()
    inbox = Path(raw).expanduser() if raw else batch_mod.default_inbox()
    if not inbox:
        return 400, {"error": "No Drive inbox found. Install Google Drive for desktop and make "
                              "'My Drive/Flow Inbox', or type the folder path."}
    try:
        base = base_options(body)
    except (ValueError, TypeError) as exc:
        return 400, {"error": f"bad options: {exc}"}
    base.pop("slot", None)
    batch_mod.init_inbox(inbox)
    stop = threading.Event()
    log = _WATCH["log"]

    def say(m):
        log.append(m)
        del log[:-200]

    w = batch_mod.Watcher(inbox, base=base, settle=float(body.get("settle", 60)), progress=say)

    def loop():
        while not stop.is_set():
            if not _busy():                     # never two renders at once
                try:
                    w.tick()
                except Exception as exc:  # noqa: BLE001 — keep watching
                    say(f"watch error: {exc}")
            stop.wait(float(body.get("interval", 30)))

    t = threading.Thread(target=loop, daemon=True)
    _WATCH.update(on=True, inbox=inbox, thread=t, stop=stop, watcher=w)
    t.start()
    return 200, watch_state()


def direct(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    """AI Creative Director: words → proposed settings + plan. Renders nothing."""
    try:
        b = config.load_brand(str(body.get("brand", "")))
        return 200, director.direct(str(body.get("text", "")), b, config.load_platforms())
    except ValueError as exc:
        return 400, {"error": str(exc)}
    except FlowError as exc:
        return 400, {"error": str(exc)}


def _summarise(res: dict[str, Any]) -> dict[str, Any]:
    out = {k: res.get(k) for k in ("run_id", "status", "error", "warnings", "hook", "length", "verify", "output",
                                   "project")}
    log = res.get("log") or {}
    out["sheet"] = log.get("sheet")
    out["sheet_error"] = log.get("sheet_error")
    plan_path = res.get("plan_path")
    if plan_path and Path(plan_path).exists():
        plan = json.loads(Path(plan_path).read_text(encoding="utf-8"))
        out["cuts"] = sum(1 for s in plan["timeline"] if s["role"] != "endcard")
        out["captions"] = plan["captions"].get("cues", 0)
        out["clips"] = len(plan["clips"])
        out["plan_path"] = plan_path
        post_json = Path(plan_path).parent / "post.json"
        if post_json.exists():
            out["post"] = json.loads(post_json.read_text(encoding="utf-8"))
    out["brand"] = (res.get("run_id") or "").split("_")[1] if res.get("run_id") else None
    out["queued"] = res.get("queued")
    out["music"] = res.get("music")
    out["qc"] = res.get("qc")
    out["engine_used"] = res.get("engine_used")
    out["render_log"] = res.get("render_log")
    out["sound"] = res.get("sound")
    out["timeline_files"] = res.get("timeline_files")
    out["ai_broll"] = res.get("ai_broll")
    return out


# ---------------------------------------------------------------- handler

def build_version() -> str:
    """Short git commit of the running code, so the dashboard can show it."""
    import subprocess
    try:
        out = subprocess.run(["git", "-C", str(HERE), "rev-parse", "--short", "HEAD"],
                             capture_output=True, text=True, timeout=3)
        return out.stdout.strip() or "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


class Handler(BaseHTTPRequestHandler):
    server_version = "TYGFlow"

    def log_message(self, fmt, *args):  # quiet console
        pass

    def _json(self, code: int, data: Any) -> None:
        raw = json.dumps(data, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _body(self) -> dict[str, Any]:
        n = int(self.headers.get("Content-Length") or 0)
        if not n:
            return {}
        try:
            return json.loads(self.rfile.read(n) or b"{}")
        except json.JSONDecodeError:
            return {}

    def _same_origin(self) -> bool:
        # refuse cross-site POSTs from other web pages open in the browser
        origin = self.headers.get("Origin")
        host = self.headers.get("Host", "")
        return origin is None or origin.endswith("//" + host)

    def do_GET(self):  # noqa: N802
        u = urlparse(self.path)
        if u.path in ("/", "/index.html"):
            raw = (HERE / "index.html").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)
        elif u.path == "/api/state":
            default = config.project_root() / "samples" / "sb"
            self._json(200, {"status": status(), "brands": brands(), "history": history(),
                             "default_clips": str(default), "lengths": config.load_platforms().allowed_lengths,
                             "motions": {k: v["label"] for k, v in config.load_platforms().raw["motion"].items()},
                             "transitions": {k: v["label"] for k, v in config.load_platforms().raw["transitions"].items()},
                             "presets": {k: looks.LOOKS[k]["label"] for k in looks.PRESETS},
                             "adjustments": list(looks.ADJUSTMENTS), "ambiences": list(sound.AMBIENCES),
                             "director": "claude" if director.credential_available() else "offline", "version": build_version(),
                             "watch": watch_state(), "queue": post_queue(), "broll": broll_state()})
        elif u.path.startswith("/api/job/"):
            job = _JOBS.get(u.path.rsplit("/", 1)[-1])
            self._json(200 if job else 404, job or {"error": "no such job"})
        elif u.path == "/media":
            self._media(parse_qs(u.query).get("path", [""])[0])
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self):  # noqa: N802
        if not self._same_origin():
            return self._json(403, {"error": "cross-origin request refused"})
        u = urlparse(self.path)
        body = self._body()
        if u.path == "/api/run":
            code, data = start_job(body)
            self._json(code, data)
        elif u.path == "/api/director":
            self._json(*direct(body))
        elif u.path == "/api/batch":
            self._json(*start_batch(body))
        elif u.path == "/api/post":
            self._json(*queue_post(body))
        elif u.path == "/api/watch":
            self._json(*set_watch(body))
        elif u.path == "/api/folder-info":
            self._json(200, folder_info(str(body.get("path", ""))))
        elif u.path == "/api/choose-folder":
            path = choose_folder()
            self._json(200 if path else 501, {"path": path} if path else
                       {"error": "Folder picker only works on a Mac; type the path instead."})
        elif u.path == "/api/broll-preview":
            self._json(*broll_preview(body))
        elif u.path == "/api/choose-image":
            path = choose_image()
            self._json(200 if path else 501, {"path": path} if path else
                       {"error": "File picker only works on a Mac; type the path instead."})
        elif u.path == "/api/choose-audio":
            path = choose_audio()
            self._json(200 if path else 501, {"path": path} if path else
                       {"error": "File picker only works on a Mac; type the path instead."})
        elif u.path == "/api/reveal":
            p = Path(str(body.get("path", "")))
            if not (_inside(p, runs_root()) and p.exists()):
                return self._json(403, {"error": "only files inside runs/ can be shown"})
            if platform.system() == "Darwin":
                subprocess.run(["open", "-R", str(p)], check=False)
            self._json(200, {"ok": True})
        else:
            self._json(404, {"error": "not found"})

    def _media(self, raw: str) -> None:
        p = Path(raw)
        if not (raw and _inside(p, runs_root()) and p.is_file()):
            return self._json(403, {"error": "only files inside runs/ can be played"})
        size = p.stat().st_size
        ctype = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
        start, end = 0, size - 1
        rng = self.headers.get("Range")
        m = re.match(r"bytes=(\d*)-(\d*)", rng or "")
        if m and (m.group(1) or m.group(2)):
            if m.group(1):
                start = int(m.group(1))
                end = int(m.group(2)) if m.group(2) else size - 1
            else:
                start = max(0, size - int(m.group(2)))
            end = min(end, size - 1)
            if start > end:
                self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                self.send_header("Content-Range", f"bytes */{size}")
                self.end_headers()
                return
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        else:
            self.send_response(200)
        length = end - start + 1
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        self.end_headers()
        with p.open("rb") as f:
            f.seek(start)
            left = length
            while left > 0:
                chunk = f.read(min(1 << 20, left))
                if not chunk:
                    break
                try:
                    self.wfile.write(chunk)
                except (BrokenPipeError, ConnectionResetError):
                    return
                left -= len(chunk)


def serve(port: int = 8765, open_browser: bool = True) -> None:
    os.chdir(config.project_root())
    httpd = None
    for p in range(port, port + 20):
        try:
            httpd = ThreadingHTTPServer(("127.0.0.1", p), Handler)
            port = p
            break
        except OSError:
            continue
    if httpd is None:
        raise SystemExit(f"no free port between {port} and {port + 19}")
    url = f"http://127.0.0.1:{port}/"
    print(f"TYG Flow dashboard: {url}  (Ctrl+C to stop)")
    if open_browser:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
