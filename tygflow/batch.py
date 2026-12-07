"""Batch (all brands in one go) and the watch folder (Drive inbox).

Batch: a parent folder with one sub-folder per brand id
    Reels this week/
        sb/       clips for SoleBlessing
        tgb/      clips for The Gold Blessing
        ...
Each brand runs on its own folder only (brand isolation), one after another.

Watch folder: Google Drive for desktop syncs a Drive folder to the Mac, so
we watch that local copy. Layout:
    Flow Inbox/
        sb/<any job name>/   <- drop clips here (one folder per reel)
        _done/sb/<job>/       <- moved here after a good run (+ flow_result.json)
        _failed/sb/<job>/     <- moved here if it failed (+ flow_result.json)
A job starts once nothing in it has changed for `settle` seconds, so a
half-synced upload is never edited. An optional flow.yaml in the job folder
overrides options for that reel (length, style, slot, music, queue_post...).
"""

from __future__ import annotations

import glob
import json
import os
import shutil
import time
from pathlib import Path
from typing import Any, Callable

import yaml

from .config import BRAND_IDS, RunOptions
from .ingest import VIDEO_EXTS as VIDEO_EXT

JOB_KEYS = {"style", "grade", "format", "length", "captions", "end_card", "auto_hook", "cut_silence",
            "engine", "music", "music_track", "intro", "letterbox", "slot", "write_post", "queue_post",
            "pacing", "stabilize", "motion", "zoom", "transition", "transition_intensity",
            "color_preset", "adjust", "protect_colors", "sound"}


def has_clips(folder: Path) -> bool:
    return folder.is_dir() and any(p.suffix.lower() in VIDEO_EXT and not p.name.startswith(".")
                                   for p in folder.iterdir() if p.is_file())


def make_opts(brand: str, clips: Path, base: dict[str, Any] | None = None,
              overrides: dict[str, Any] | None = None) -> RunOptions:
    kw = {k: v for k, v in (base or {}).items() if k in JOB_KEYS}
    if (base or {}).get("brand_defaults"):      # each brand keeps its own editing identity
        from .config import brand_defaults, load_brand
        kw.update(brand_defaults(load_brand(brand)))
    bad = set(overrides or {}) - JOB_KEYS
    if bad:
        raise ValueError(f"unknown option(s) in flow.yaml: {sorted(bad)}")
    kw.update(overrides or {})
    return RunOptions(brand=brand, clips_dir=clips, **kw)


def batch(root: Path, *, base: dict[str, Any] | None = None, brands: list[str] | None = None,
          runner: Callable[..., dict[str, Any]] | None = None, dry_run: bool = False,
          progress: Callable[[str], None] | None = None, **run_kw) -> dict[str, Any]:
    from . import pipeline
    run = runner or pipeline.run
    say = progress or (lambda m: None)
    results: dict[str, Any] = {}
    for b in brands or BRAND_IDS:
        folder = root / b
        if not has_clips(folder):
            results[b] = {"status": "skipped", "reason": f"no clips in {folder.name}/"}
            continue
        say(f"[{b}] starting")
        res = run(make_opts(b, folder, base), dry_run=dry_run,
                  progress=lambda m, b=b: say(f"[{b}] {m}"), **run_kw)
        results[b] = res
        say(f"[{b}] {res['status']}")
    done = [b for b, r in results.items() if r["status"] in ("success", "dry-run")]
    failed = [b for b, r in results.items() if r["status"] == "failed"]
    return {"results": results, "done": done, "failed": failed,
            "skipped": [b for b, r in results.items() if r["status"] == "skipped"]}


# ------------------------------------------------------------------- watch

def default_inbox() -> Path | None:
    env = os.environ.get("FLOW_INBOX")
    if env:
        return Path(env).expanduser()
    hits = sorted(glob.glob(os.path.expanduser("~/Library/CloudStorage/GoogleDrive-*/My Drive/Flow Inbox")))
    return Path(hits[0]) if hits else None


def init_inbox(inbox: Path) -> None:
    for b in BRAND_IDS:
        (inbox / b).mkdir(parents=True, exist_ok=True)
    (inbox / "_done").mkdir(exist_ok=True)
    (inbox / "_failed").mkdir(exist_ok=True)


def _fingerprint(folder: Path) -> tuple:
    return tuple(sorted((p.name, p.stat().st_size, int(p.stat().st_mtime)) for p in folder.rglob("*") if p.is_file()))


def _newest(folder: Path) -> float:
    return max((p.stat().st_mtime for p in folder.rglob("*") if p.is_file()), default=0.0)


class Watcher:
    def __init__(self, inbox: Path, *, base: dict[str, Any] | None = None, settle: float = 60.0,
                 runner: Callable[..., dict[str, Any]] | None = None, clock: Callable[[], float] = time.time,
                 progress: Callable[[str], None] | None = None, **run_kw):
        self.inbox, self.base, self.settle, self.clock = inbox, base or {}, settle, clock
        self.runner, self.run_kw = runner, run_kw
        self.say = progress or (lambda m: None)
        self.seen: dict[Path, tuple] = {}
        self.history: list[dict[str, Any]] = []

    def ready_jobs(self) -> list[tuple[str, Path]]:
        ready = []
        for b in BRAND_IDS:
            bdir = self.inbox / b
            if not bdir.is_dir():
                continue
            for job in sorted(p for p in bdir.iterdir() if p.is_dir() and not p.name.startswith(".")):
                if not has_clips(job):
                    continue
                fp = _fingerprint(job)
                stable = self.seen.get(job) == fp and self.clock() - _newest(job) >= self.settle
                self.seen[job] = fp
                if stable:
                    ready.append((b, job))
        return ready

    def process(self, brand: str, job: Path) -> dict[str, Any]:
        from . import pipeline
        run = self.runner or pipeline.run
        overrides: dict[str, Any] = {}
        cfg = job / "flow.yaml"
        try:
            if cfg.exists():
                overrides = yaml.safe_load(cfg.read_text(encoding="utf-8")) or {}
            opts = make_opts(brand, job, self.base, overrides)
            self.say(f"[{brand}] {job.name}: editing")
            res = run(opts, dry_run=False, progress=lambda m: self.say(f"[{brand}] {job.name}: {m}"),
                      **self.run_kw)
        except Exception as exc:  # noqa: BLE001 — a bad job must not stop the watcher
            res = {"status": "failed", "error": {"step": "watch", "message": f"{type(exc).__name__}: {exc}"}}
        dest_root = self.inbox / ("_done" if res.get("status") == "success" else "_failed") / brand
        dest_root.mkdir(parents=True, exist_ok=True)
        dest = dest_root / job.name
        n = 2
        while dest.exists():
            dest = dest_root / f"{job.name} ({n})"
            n += 1
        shutil.move(str(job), str(dest))
        summary = {k: res.get(k) for k in ("run_id", "status", "output", "error", "post", "queued")}
        (dest / "flow_result.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False, default=str),
                                               encoding="utf-8")
        self.seen.pop(job, None)
        entry = {"brand": brand, "job": job.name, "moved_to": str(dest), **summary}
        self.history.append(entry)
        self.say(f"[{brand}] {job.name}: {res.get('status')}")
        return entry

    def tick(self) -> list[dict[str, Any]]:
        return [self.process(b, j) for b, j in self.ready_jobs()]

    def loop(self, interval: float = 30.0, stop: Callable[[], bool] = lambda: False) -> None:
        init_inbox(self.inbox)
        while not stop():
            self.tick()
            time.sleep(interval)
