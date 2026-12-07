"""One row per run, success or fail, in the brand's own Google Sheet.

Credentials: a service-account JSON kept OUTSIDE the repo; its path comes
from env FLOW_GOOGLE_SA_JSON (or GOOGLE_APPLICATION_CREDENTIALS). Share each
brand Sheet with the service account's email. Every row is also appended to
runs/flow_log.csv locally, so no run is ever unlogged even if Sheets is down.
"""

from __future__ import annotations

import csv
import datetime as dt
import os
from pathlib import Path
from typing import Any

COLUMNS = ["timestamp", "run_id", "brand", "status", "step", "style", "grade", "format",
           "length_target", "length_actual", "hook_text", "hook_score", "clips",
           "output_path", "warnings", "error"]
TAB = os.environ.get("FLOW_SHEET_TAB", "Flow Log")
STATUSES = ("success", "failed", "dry-run")


def make_row(*, run_id: str, brand: str, status: str, step: str = "", plan: dict | None = None,
             output_path: str = "", error: str = "", now: dt.datetime | None = None) -> list[str]:
    if status not in STATUSES:
        raise ValueError(f"status must be one of {STATUSES}")
    p = plan or {}
    opts = p.get("options", {})
    hook = p.get("hook") or {}
    row = {
        "timestamp": (now or dt.datetime.now()).isoformat(timespec="seconds"),
        "run_id": run_id, "brand": brand, "status": status, "step": step,
        "style": opts.get("style", ""), "grade": opts.get("grade", ""), "format": opts.get("format", ""),
        "length_target": str(opts.get("length", "")),
        "length_actual": str((p.get("length") or {}).get("actual", "")),
        "hook_text": hook.get("text", ""), "hook_score": str(hook.get("score", "")),
        "clips": str(len(p.get("clips", []))) if p else "",
        "output_path": output_path, "warnings": " | ".join(p.get("warnings", [])), "error": error,
    }
    return [row[c] for c in COLUMNS]


def _local(row: list[str], root: Path) -> Path:
    path = root / "flow_log.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists()
    with path.open("a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new:
            w.writerow(COLUMNS)
        w.writerow(row)
    return path


def _sheets_append(sheet_id: str, row: list[str], creds_path: str) -> None:
    from google.auth.transport.requests import AuthorizedSession  # type: ignore
    from google.oauth2 import service_account  # type: ignore
    creds = service_account.Credentials.from_service_account_file(
        creds_path, scopes=["https://www.googleapis.com/auth/spreadsheets"])
    s = AuthorizedSession(creds)
    rng = f"'{TAB}'!A1"
    url = (f"https://sheets.googleapis.com/v4/spreadsheets/{sheet_id}/values/{rng}:append"
           "?valueInputOption=RAW&insertDataOption=INSERT_ROWS")
    r = s.post(url, json={"values": [row]}, timeout=30)
    r.raise_for_status()


def log(row: list[str], *, sheet_id: str | None, runs_root: Path, to_sheet: bool = True,
        appender=None) -> dict[str, Any]:
    """Write locally, then to the Sheet. Never raises: logging must not hide
    the real error. Returns what happened so the caller can report it."""
    result: dict[str, Any] = {"local": str(_local(row, runs_root)), "sheet": None, "sheet_error": None}
    if not to_sheet:
        return result
    creds = os.environ.get("FLOW_GOOGLE_SA_JSON") or os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
    if not sheet_id:
        result["sheet_error"] = "no Sheet ID for this brand (set sheet_id or FLOW_SHEET_ID_<BRAND>)"
        return result
    if not creds and appender is None:
        result["sheet_error"] = "no service account (set FLOW_GOOGLE_SA_JSON)"
        return result
    try:
        (appender or _sheets_append)(sheet_id, row, creds)
        result["sheet"] = sheet_id
    except Exception as exc:  # noqa: BLE001
        result["sheet_error"] = f"{type(exc).__name__}: {exc}"
    return result


# ------------------------------------------------------------ setup / check

QUEUE_TAB = "Post Queue"
QUEUE_COLUMNS = ["run_id", "brand", "slot", "scheduled_at", "scheduled_unix", "video_url",
                 "ig_caption", "fb_caption", "status", "ig_media_id", "fb_video_id", "posted_at", "error"]
ERROR_TAB = "Flow Errors"
ERROR_COLUMNS = ["timestamp", "workflow", "node", "message", "execution_url"]
TABS = {TAB: COLUMNS, QUEUE_TAB: QUEUE_COLUMNS, ERROR_TAB: ERROR_COLUMNS}


def _session(creds_path: str):
    from google.auth.transport.requests import AuthorizedSession  # type: ignore
    from google.oauth2 import service_account  # type: ignore
    creds = service_account.Credentials.from_service_account_file(
        creds_path, scopes=["https://www.googleapis.com/auth/spreadsheets"])
    return AuthorizedSession(creds), creds.service_account_email


def plan_setup(existing: dict[str, list[str]]) -> tuple[list[str], dict[str, list[str]]]:
    """Given {tab: header row (maybe empty)}, return (tabs to add, {tab: header to write})."""
    add = [t for t in TABS if t not in existing]
    headers = {t: cols for t, cols in TABS.items() if t in add or not existing.get(t)}
    for t, cols in TABS.items():
        cur = existing.get(t) or []
        if cur and cur != cols[:len(cur)]:
            raise ValueError(f"tab {t!r} already has a different header: {cur[:5]}...")
    return add, headers


def setup(sheet_id: str, creds_path: str, session=None) -> dict[str, Any]:
    """Create the Flow Log / Post Queue / Flow Errors tabs with headers. Safe to re-run."""
    s = session
    email = None
    if s is None:
        s, email = _session(creds_path)
    base = f"https://sheets.googleapis.com/v4/spreadsheets/{sheet_id}"
    meta = s.get(base + "?fields=sheets.properties.title", timeout=30)
    meta.raise_for_status()
    titles = [x["properties"]["title"] for x in meta.json().get("sheets", [])]
    existing: dict[str, list[str]] = {}
    for t in TABS:
        if t in titles:
            r = s.get(f"{base}/values/'{t}'!1:1", timeout=30)
            r.raise_for_status()
            existing[t] = (r.json().get("values") or [[]])[0]
    add, headers = plan_setup(existing)
    if add:
        r = s.post(base + ":batchUpdate", json={"requests": [{"addSheet": {"properties": {"title": t}}}
                                                             for t in add]}, timeout=30)
        r.raise_for_status()
    for t, cols in headers.items():
        r = s.put(f"{base}/values/'{t}'!A1?valueInputOption=RAW", json={"values": [cols]}, timeout=30)
        r.raise_for_status()
    return {"sheet": sheet_id, "added_tabs": add, "headers_written": list(headers), "service_account": email}
