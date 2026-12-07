"""Generate the per-brand n8n workflows (brand-isolated: own flows, own
credentials, own Sheet). Re-run after changing this file:

    python scripts/make_n8n.py          # writes n8n/<brand>/*.json

Per brand:
  Flow <BRAND> · Intake     webhook from tygflow: sign Supabase upload, then
                            append the reel to the brand Sheet "Post Queue"
  Flow <BRAND> · Publisher  every 15 min: oldest due "queued" row -> Instagram
                            Reel + Facebook Reel via Graph API -> mark posted
  Flow <BRAND> · Errors     Error Trigger -> "Flow Errors" tab of the brand Sheet

No tokens are in these files. Each flow points at credentials by name; create
them once in n8n (see n8n/README.md). IDs (Sheet, IG user, Page) are filled
from the CONFIG placeholders in the "Config" node after import.
"""

from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tygflow.config import BRAND_IDS, load_brand  # noqa: E402
from tygflow.sheets_log import ERROR_COLUMNS, QUEUE_COLUMNS  # noqa: E402

GRAPH = "https://graph.facebook.com/v27.0"
RUPLOAD = "https://rupload.facebook.com/video-upload/v27.0"
MAX_POLLS = 10


def nid(brand: str, name: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"tygflow/{brand}/{name}"))


def creds(brand: str) -> dict[str, dict[str, str]]:
    B = brand.upper()
    return {
        "intake": {"httpHeaderAuth": {"id": f"flow-{brand}-intake", "name": f"Flow {B} intake secret"}},
        "meta": {"httpHeaderAuth": {"id": f"flow-{brand}-meta", "name": f"Meta {B} page token"}},
        "supabase": {"supabaseApi": {"id": "flow-supabase", "name": "Flow Supabase"}},
        "sheets": {"googleApi": {"id": f"flow-{brand}-sheets", "name": f"Flow {B} Google service account"}},
    }


def node(brand, name, ntype, version, pos, params, **extra):
    n = {"id": nid(brand, name), "name": name, "type": ntype, "typeVersion": version,
         "position": list(pos), "parameters": params}
    n.update(extra)
    return n


def config_node(brand: str, pos) -> dict:
    B = brand.upper()
    fields = [
        ("brand", brand), ("sheet_id", f"CONFIG_SHEET_ID_{B}"), ("ig_user_id", f"CONFIG_IG_USER_ID_{B}"),
        ("page_id", f"CONFIG_PAGE_ID_{B}"), ("supabase_url", "CONFIG_SUPABASE_URL"),
        ("bucket", "flow-reels"), ("graph", GRAPH), ("rupload", RUPLOAD),
    ]
    return node(brand, "Config", "n8n-nodes-base.set", 3.4, pos, {
        "mode": "manual",
        "assignments": {"assignments": [
            {"id": nid(brand, f"cfg-{k}"), "name": k, "value": v, "type": "string"} for k, v in fields]},
        "includeOtherFields": True, "options": {}})


def sheets(brand, name, pos, op, tab, *, columns=None, match=None, cred=None, **extra):
    p = {"authentication": "serviceAccount", "operation": op,
         "documentId": {"__rl": True, "mode": "id", "value": "={{ $('Config').first().json.sheet_id }}"},
         "sheetName": {"__rl": True, "mode": "name", "value": tab}, "options": {}}
    if columns is not None:
        p["columns"] = {"mappingMode": "defineBelow", "value": columns, "matchingColumns": match or [],
                        "schema": [{"id": c, "displayName": c, "type": "string", "canBeUsedToMatch": True,
                                    "required": False, "display": True, "removed": c not in columns}
                                   for c in (QUEUE_COLUMNS if tab == "Post Queue" else ERROR_COLUMNS)]}
    return node(brand, name, "n8n-nodes-base.googleSheets", 4.5, pos, p, credentials=cred, **extra)


def http(brand, name, pos, method, url, *, cred, body=None, headers=None, query=None, **extra):
    p = {"method": method, "url": url, "authentication": "genericCredentialType",
         "genericAuthType": "httpHeaderAuth", "options": {"timeout": 120000}}
    if cred and "supabaseApi" in cred:
        p.update(authentication="predefinedCredentialType", nodeCredentialType="supabaseApi")
        p.pop("genericAuthType")
    if query:
        p["sendQuery"] = True
        p["queryParameters"] = {"parameters": [{"name": k, "value": v} for k, v in query.items()]}
    if headers:
        p["sendHeaders"] = True
        p["headerParameters"] = {"parameters": [{"name": k, "value": v} for k, v in headers.items()]}
    if body:
        p["sendBody"] = True
        p["contentType"] = "form-urlencoded"
        p["bodyParameters"] = {"parameters": [{"name": k, "value": v} for k, v in body.items()]}
    return node(brand, name, "n8n-nodes-base.httpRequest", 4.2, pos, p, credentials=cred, **extra)


def respond(brand, name, pos, body: str, code: int = 200):
    return node(brand, name, "n8n-nodes-base.respondToWebhook", 1.1, pos,
                {"respondWith": "json", "responseBody": body, "options": {"responseCode": code}})


def link(conns, a, b, out=0, inp=0):
    conns.setdefault(a, {}).setdefault("main", [])
    outs = conns[a]["main"]
    while len(outs) <= out:
        outs.append([])
    outs[out].append({"node": b, "type": "main", "index": inp})


def wf(name, nodes, conns, brand, error_flow=True):
    settings = {"executionOrder": "v1", "saveManualExecutions": True, "timezone": "Asia/Manila"}
    if error_flow:
        settings["errorWorkflow"] = f"CONFIG_ERROR_WORKFLOW_ID_{brand.upper()}"
    return {"name": name, "nodes": nodes, "connections": conns, "settings": settings,
            "active": False, "pinData": {}, "tags": [], "meta": {"generatedBy": "tygflow scripts/make_n8n.py"}}


CFG = "$('Config').first().json"
ROW = "$('Due row').first().json"


def intake(brand: str) -> dict:
    c = creds(brand)
    body = "$('Webhook').first().json.body"
    obj = f"{CFG}.brand + '/' + {body}.filename"
    nodes = [
        node(brand, "Webhook", "n8n-nodes-base.webhook", 2, (0, 300), {
            "httpMethod": "POST", "path": f"flow-{brand}-intake", "authentication": "headerAuth",
            "responseMode": "responseNode", "options": {}}, credentials=c["intake"],
            webhookId=nid(brand, "webhook")),
        config_node(brand, (220, 300)),
        node(brand, "Same brand?", "n8n-nodes-base.if", 2.2, (440, 300), {
            "conditions": {"options": {"caseSensitive": True, "typeValidation": "loose", "version": 2},
                           "combinator": "and", "conditions": [{
                               "id": nid(brand, "c-brand"), "leftValue": f"={{{{ {body}.brand }}}}",
                               "rightValue": brand, "operator": {"type": "string", "operation": "equals"}}]},
            "options": {}}),
        respond(brand, "Wrong brand", (660, 520),
                f'={{{{ {{ "ok": false, "error": "this flow only takes {brand}" }} }}}}', 403),
        node(brand, "Action", "n8n-nodes-base.switch", 3.2, (660, 300), {
            "rules": {"values": [
                {"conditions": {"options": {"caseSensitive": True, "typeValidation": "strict", "version": 2},
                                "combinator": "and", "conditions": [{
                                    "id": nid(brand, f"r-{a}"), "leftValue": f"={{{{ {body}.action }}}}",
                                    "rightValue": a, "operator": {"type": "string", "operation": "equals"}}]},
                 "renameOutput": True, "outputKey": a} for a in ("sign", "queue")]},
            "options": {"fallbackOutput": "extra"}}),
        http(brand, "Sign upload", (880, 200), "POST",
             f"={{{{ {CFG}.supabase_url }}}}/storage/v1/object/upload/sign/{{{{ {CFG}.bucket }}}}/{{{{ {obj} }}}}",
             cred=c["supabase"], onError="continueErrorOutput"),
        respond(brand, "Send upload URL", (1100, 120),
                f"={{{{ {{ \"upload_url\": {CFG}.supabase_url + '/storage/v1' + $json.url, "
                f"\"video_url\": {CFG}.supabase_url + '/storage/v1/object/public/' + {CFG}.bucket + '/' + {obj} }} }}}}"),
        sheets(brand, "Add to Post Queue", (880, 400), "append", "Post Queue", cred=c["sheets"],
               onError="continueErrorOutput", columns={
                   "run_id": f"={{{{ {body}.run_id }}}}", "brand": f"={{{{ {body}.brand }}}}",
                   "slot": f"={{{{ {body}.slot }}}}", "scheduled_at": f"={{{{ {body}.scheduled_at }}}}",
                   "scheduled_unix": f"={{{{ {body}.scheduled_unix }}}}",
                   "video_url": f"={{{{ {body}.video_url }}}}",
                   "ig_caption": f"={{{{ ({body}.captions.instagram_reels || {{}}).caption || '' }}}}",
                   "fb_caption": f"={{{{ ({body}.captions.facebook_reels || {{}}).caption || '' }}}}",
                   "status": "queued"}),
        respond(brand, "Queued", (1100, 380), '={{ { "ok": true } }}'),
        respond(brand, "Failed", (1100, 560),
                '={{ { "ok": false, "error": $json.error ? JSON.stringify($json.error).slice(0, 300) : "failed" } }}',
                502),
        respond(brand, "Unknown action", (880, 600), '={{ { "ok": false, "error": "unknown action" } }}', 400),
    ]
    conns: dict = {}
    link(conns, "Webhook", "Config")
    link(conns, "Config", "Same brand?")
    link(conns, "Same brand?", "Action", 0)
    link(conns, "Same brand?", "Wrong brand", 1)
    link(conns, "Action", "Sign upload", 0)
    link(conns, "Action", "Add to Post Queue", 1)
    link(conns, "Action", "Unknown action", 2)
    link(conns, "Sign upload", "Send upload URL", 0)
    link(conns, "Sign upload", "Failed", 1)
    link(conns, "Add to Post Queue", "Queued", 0)
    link(conns, "Add to Post Queue", "Failed", 1)
    return wf(f"Flow {brand.upper()} · Intake", nodes, conns, brand)


def publisher(brand: str) -> dict:
    c = creds(brand)
    m = c["meta"]
    err = {"onError": "continueErrorOutput"}
    nodes = [
        node(brand, "Every 15 min", "n8n-nodes-base.scheduleTrigger", 1.2, (0, 300),
             {"rule": {"interval": [{"field": "minutes", "minutesInterval": 15}]}}),
        config_node(brand, (200, 300)),
        sheets(brand, "Read Post Queue", (400, 300), "read", "Post Queue", cred=c["sheets"]),
        node(brand, "Due row", "n8n-nodes-base.code", 2, (600, 300), {
            "jsCode": (
                "// Oldest queued row whose time has come; one post per run keeps polling simple.\n"
                "const now = Math.floor(Date.now() / 1000);\n"
                f"const brand = $('Config').first().json.brand;\n"
                "const due = $input.all().map(i => i.json)\n"
                "  .filter(r => r.status === 'queued' && r.brand === brand && Number(r.scheduled_unix) <= now)\n"
                "  .sort((a, b) => Number(a.scheduled_unix) - Number(b.scheduled_unix));\n"
                "return due.length ? [{ json: due[0] }] : [];")}),
        sheets(brand, "Mark posting", (800, 300), "update", "Post Queue", cred=c["sheets"],
               columns={"run_id": f"={{{{ {ROW}.run_id }}}}", "status": "posting"}, match=["run_id"]),
        # -- Instagram Reel
        http(brand, "IG container", (1000, 200), "POST", f"={{{{ {CFG}.graph }}}}/{{{{ {CFG}.ig_user_id }}}}/media",
             cred=m, body={"media_type": "REELS", "video_url": f"={{{{ {ROW}.video_url }}}}",
                           "caption": f"={{{{ {ROW}.ig_caption }}}}", "share_to_feed": "true"}, **err),
        node(brand, "Wait 60s", "n8n-nodes-base.wait", 1.1, (1200, 200), {"amount": 60}),
        http(brand, "IG status", (1400, 200), "GET", f"={{{{ {CFG}.graph }}}}/{{{{ $('IG container').first().json.id }}}}",
             cred=m, query={"fields": "status_code,status"}, **err),
        node(brand, "IG ready?", "n8n-nodes-base.switch", 3.2, (1600, 200), {
            "rules": {"values": [
                {"conditions": {"options": {"caseSensitive": True, "typeValidation": "loose", "version": 2},
                                "combinator": "and", "conditions": [{
                                    "id": nid(brand, "ig-fin"), "leftValue": "={{ $json.status_code }}",
                                    "rightValue": "FINISHED", "operator": {"type": "string", "operation": "equals"}}]},
                 "renameOutput": True, "outputKey": "finished"},
                {"conditions": {"options": {"caseSensitive": True, "typeValidation": "loose", "version": 2},
                                "combinator": "and", "conditions": [
                                    {"id": nid(brand, "ig-prog"), "leftValue": "={{ $json.status_code }}",
                                     "rightValue": "IN_PROGRESS", "operator": {"type": "string", "operation": "equals"}},
                                    {"id": nid(brand, "ig-tries"), "leftValue": "={{ $runIndex }}",
                                     "rightValue": MAX_POLLS - 1, "operator": {"type": "number", "operation": "lt"}}]},
                 "renameOutput": True, "outputKey": "wait"}]},
            "options": {"fallbackOutput": "extra"}}),
        http(brand, "IG publish", (1800, 120), "POST", f"={{{{ {CFG}.graph }}}}/{{{{ {CFG}.ig_user_id }}}}/media_publish",
             cred=m, body={"creation_id": "={{ $('IG container').first().json.id }}"}, **err),
        # -- Facebook Reel
        http(brand, "FB start", (2000, 120), "POST", f"={{{{ {CFG}.graph }}}}/{{{{ {CFG}.page_id }}}}/video_reels",
             cred=m, body={"upload_phase": "start"}, **err),
        http(brand, "FB upload", (2200, 120), "POST", f"={{{{ {CFG}.rupload }}}}/{{{{ $json.video_id }}}}",
             cred=m, headers={"file_url": f"={{{{ {ROW}.video_url }}}}"}, **err),
        http(brand, "FB publish", (2400, 120), "POST", f"={{{{ {CFG}.graph }}}}/{{{{ {CFG}.page_id }}}}/video_reels",
             cred=m, body={"upload_phase": "finish", "video_id": "={{ $('FB start').first().json.video_id }}",
                           "video_state": "PUBLISHED", "description": f"={{{{ {ROW}.fb_caption }}}}"}, **err),
        sheets(brand, "Mark posted", (2600, 120), "update", "Post Queue", cred=c["sheets"], columns={
            "run_id": f"={{{{ {ROW}.run_id }}}}", "status": "posted",
            "ig_media_id": "={{ $('IG publish').first().json.id }}",
            "fb_video_id": "={{ $('FB start').first().json.video_id }}",
            "posted_at": "={{ $now.toISO() }}", "error": ""}, match=["run_id"]),
        sheets(brand, "Mark failed", (2000, 520), "update", "Post Queue", cred=c["sheets"], columns={
            "run_id": f"={{{{ {ROW}.run_id }}}}", "status": "failed",
            "error": "={{ ($json.error ? (typeof $json.error === 'string' ? $json.error : JSON.stringify($json.error)) "
                     ": ('Instagram status ' + ($json.status_code || '?') + ' ' + ($json.status || ''))).slice(0, 500) }}"},
               match=["run_id"]),
    ]
    conns: dict = {}
    for a, b in [("Every 15 min", "Config"), ("Config", "Read Post Queue"), ("Read Post Queue", "Due row"),
                 ("Due row", "Mark posting"), ("Mark posting", "IG container")]:
        link(conns, a, b)
    link(conns, "IG container", "Wait 60s", 0)
    link(conns, "IG container", "Mark failed", 1)
    link(conns, "Wait 60s", "IG status")
    link(conns, "IG status", "IG ready?", 0)
    link(conns, "IG status", "Mark failed", 1)
    link(conns, "IG ready?", "IG publish", 0)
    link(conns, "IG ready?", "Wait 60s", 1)
    link(conns, "IG ready?", "Mark failed", 2)
    for a, b in [("IG publish", "FB start"), ("FB start", "FB upload"), ("FB upload", "FB publish"),
                 ("FB publish", "Mark posted")]:
        link(conns, a, b, 0)
        link(conns, a, "Mark failed", 1)
    return wf(f"Flow {brand.upper()} · Publisher", nodes, conns, brand)


def errors(brand: str) -> dict:
    c = creds(brand)
    nodes = [
        node(brand, "Error Trigger", "n8n-nodes-base.errorTrigger", 1, (0, 300), {}),
        config_node(brand, (220, 300)),
        sheets(brand, "Log error", (440, 300), "append", "Flow Errors", cred=c["sheets"], columns={
            "timestamp": "={{ $now.toISO() }}",
            "workflow": "={{ $('Error Trigger').first().json.workflow.name }}",
            "node": "={{ $('Error Trigger').first().json.execution.lastNodeExecuted }}",
            "message": "={{ ($('Error Trigger').first().json.execution.error || {}).message }}",
            "execution_url": "={{ $('Error Trigger').first().json.execution.url }}"}),
    ]
    conns: dict = {}
    link(conns, "Error Trigger", "Config")
    link(conns, "Config", "Log error")
    return wf(f"Flow {brand.upper()} · Errors", nodes, conns, brand, error_flow=False)


def build_all(out: Path = ROOT / "n8n") -> list[Path]:
    written = []
    for b in BRAND_IDS:
        load_brand(b)                       # brand must exist and be valid
        d = out / b
        d.mkdir(parents=True, exist_ok=True)
        for kind, fn in (("intake", intake), ("publisher", publisher), ("errors", errors)):
            p = d / f"flow-{b}-{kind}.json"
            p.write_text(json.dumps(fn(b), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            written.append(p)
    return written


if __name__ == "__main__":
    for p in build_all():
        print(p.relative_to(ROOT))
