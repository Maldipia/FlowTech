"""Auto-post queue: hand a finished reel + its captions to the brand's own n8n flow.

Each brand has its own n8n intake webhook and shared secret (env or Keychain):
  FLOW_N8N_URL_<BRAND>      e.g. https://you.app.n8n.cloud/webhook/flow-sb-intake
  FLOW_N8N_SECRET_<BRAND>   sent as header X-Flow-Secret
The Meta tokens never touch this Mac: they live in that brand's n8n credential.

Protocol (see n8n/README.md):
  1. POST {action:"sign"}   -> {upload_url, video_url}   (Supabase signed upload)
  2. PUT the mp4 to upload_url
  3. POST {action:"queue"}  -> {ok:true}  n8n writes the row to the brand's
     "Post Queue" tab; the publisher flow posts it at scheduled_at.

Clicking "Queue to post" in the dashboard is Pia's approval for that reel.
Slots follow the cadence Mon product, Wed lifestyle, Fri promo, Sun community,
one post per brand per day.
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

from . import secrets
from .errors import FlowError
from .postcopy import SLOT_DAY

AUTO_PLATFORMS = ("instagram_reels", "facebook_reels")   # what the n8n flows publish via Graph API
MIN_LEAD = dt.timedelta(minutes=30)                     # FB needs >10 min; keep margin
QUEUE_FILE = "post_queue.json"


def next_slot(slot: str, *, post_time: str = "19:00", tz: str = "Asia/Manila",
              now: dt.datetime | None = None, taken: set[str] | None = None) -> dt.datetime:
    """Next date on the slot's weekday at post_time that isn't already taken
    for this brand and is at least MIN_LEAD ahead."""
    zone = ZoneInfo(tz)
    now = (now or dt.datetime.now(zone)).astimezone(zone)
    hh, mm = (int(x) for x in post_time.split(":"))
    day = now.date()
    for _ in range(0, 7 * 10):
        if day.weekday() == SLOT_DAY[slot]:
            when = dt.datetime(day.year, day.month, day.day, hh, mm, tzinfo=zone)
            if when - now >= MIN_LEAD and day.isoformat() not in (taken or set()):
                return when
        day += dt.timedelta(days=1)
    raise FlowError("schedule", f"no free {slot} slot in the next 10 weeks")


def queue_path(runs_root: Path, brand_id: str) -> Path:
    return runs_root / brand_id / QUEUE_FILE


def load_queue(runs_root: Path, brand_id: str) -> list[dict[str, Any]]:
    p = queue_path(runs_root, brand_id)
    if not p.exists():
        return []
    return json.loads(p.read_text(encoding="utf-8"))


def taken_days(queue: list[dict[str, Any]]) -> set[str]:
    return {q["scheduled_at"][:10] for q in queue if q.get("status") in ("queued", "posted")}


def _save_queue(runs_root: Path, brand_id: str, queue: list[dict[str, Any]]) -> None:
    p = queue_path(runs_root, brand_id)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(queue, ensure_ascii=False, indent=2), encoding="utf-8")


def endpoint(brand_id: str) -> tuple[str | None, str | None]:
    b = brand_id.upper()
    return secrets.get(f"FLOW_N8N_URL_{b}"), secrets.get(f"FLOW_N8N_SECRET_{b}")


class N8nClient:
    def __init__(self, url: str, secret: str, session=None, timeout: int = 60):
        import requests  # type: ignore
        self.url, self.secret, self.timeout = url, secret, timeout
        self.s = session or requests.Session()

    def call(self, body: dict[str, Any]) -> dict[str, Any]:
        r = self.s.post(self.url, json=body, headers={"X-Flow-Secret": self.secret}, timeout=self.timeout)
        if r.status_code >= 300:
            raise FlowError("post_queue", f"n8n answered {r.status_code}: {r.text[:200]}")
        try:
            return r.json()
        except ValueError as exc:
            raise FlowError("post_queue", f"n8n answered non-JSON: {r.text[:200]}") from exc

    def upload(self, upload_url: str, video: Path) -> None:
        with video.open("rb") as f:
            r = self.s.put(upload_url, data=f, headers={"Content-Type": "video/mp4", "x-upsert": "true"},
                           timeout=max(self.timeout, 600))
        if r.status_code >= 300:
            raise FlowError("post_upload", f"upload failed {r.status_code}: {r.text[:200]}")


def queue_post(*, brand_id: str, run_id: str, video: Path, post: dict[str, Any], runs_root: Path,
               post_time: str, tz: str, slot: str | None = None, when: dt.datetime | None = None,
               client_factory: Callable[[str, str], Any] | None = None) -> dict[str, Any]:
    """Upload + queue one reel. Returns the queue entry; raises FlowError with
    the step that failed. The local queue file records every attempt."""
    if not video.exists():
        raise FlowError("post_queue", f"video not found: {video}")
    url, secret = endpoint(brand_id)
    if not url or not secret:
        raise FlowError("post_queue", f"no n8n flow set up for {brand_id}",
                        hint=f"set FLOW_N8N_URL_{brand_id.upper()} and FLOW_N8N_SECRET_{brand_id.upper()} "
                             "(env or Keychain), see n8n/README.md")
    queue = load_queue(runs_root, brand_id)
    if any(q["run_id"] == run_id and q["status"] in ("queued", "posted") for q in queue):
        raise FlowError("post_queue", f"{run_id} is already queued")
    slot = slot or post["slot"]
    when = when or next_slot(slot, post_time=post_time, tz=tz, taken=taken_days(queue))
    entry: dict[str, Any] = {
        "run_id": run_id, "brand": brand_id, "slot": slot, "scheduled_at": when.isoformat(),
        "scheduled_unix": int(when.timestamp()), "video": str(video), "status": "failed", "error": "",
        "captions": {p: post["platforms"][p] for p in AUTO_PLATFORMS if p in post["platforms"]},
    }
    client = (client_factory or N8nClient)(url, secret)
    try:
        signed = client.call({"action": "sign", "brand": brand_id, "run_id": run_id,
                              "filename": f"{run_id}.mp4"})
        if not signed.get("upload_url") or not signed.get("video_url"):
            raise FlowError("post_queue", f"n8n sign reply is missing upload_url/video_url: {signed}")
        client.upload(signed["upload_url"], video)
        entry["video_url"] = signed["video_url"]
        ack = client.call({"action": "queue", **{k: entry[k] for k in
                           ("brand", "run_id", "slot", "scheduled_at", "scheduled_unix", "video_url", "captions")}})
        if not ack.get("ok"):
            raise FlowError("post_queue", f"n8n did not confirm the queue row: {ack}")
        entry["status"] = "queued"
        return entry
    except FlowError as exc:
        entry["error"] = str(exc)
        raise
    except Exception as exc:  # noqa: BLE001
        entry["error"] = f"{type(exc).__name__}: {exc}"
        raise FlowError("post_queue", entry["error"]) from exc
    finally:
        queue.append(entry)
        _save_queue(runs_root, brand_id, queue)
