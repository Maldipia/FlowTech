"""The ONLY module that talks to DaVinci Resolve.

API names follow Resolve's Developer/Scripting/README.txt (checked against
v21.0.4). `doctor()` verifies each one exists on the installed version
before a live run. On any failure the half-built project is closed and
deleted, so Resolve is left clean.
"""

from __future__ import annotations

import shutil
import time
from pathlib import Path
from typing import Any, Callable

from .errors import FlowError, ResolveError

REQUIRED_API = {
    "resolve": ["GetProjectManager", "GetProductName", "GetVersionString"],
    "project_manager": ["CreateProject", "CloseProject", "DeleteProject", "SaveProject"],
    "project": ["SetSetting", "GetMediaPool", "SetRenderSettings", "SetCurrentRenderFormatAndCodec",
                "AddRenderJob", "StartRendering", "IsRenderingInProgress", "GetRenderJobStatus",
                "RefreshLUTList", "GetRenderCodecs", "DeleteRenderJob"],
    "media_pool": ["ImportMedia", "CreateEmptyTimeline", "AppendToTimeline"],
    "timeline_item": ["SetCDL", "SetProperty"],
}
OPTIONAL_API = {"timeline_item": ["SetLUT", "SmartReframe", "GetNodeGraph"]}


def _fail(step: str, what: str, hint: str | None = None) -> ResolveError:
    return ResolveError(step, what, hint=hint)


def _has(obj: Any, name: str) -> bool:
    try:
        return callable(getattr(obj, name, None))
    except Exception:  # noqa: BLE001 — Resolve proxies can throw on getattr
        return False


def fill_zoom(src_w: int, src_h: int, dst_w: int, dst_h: int) -> float:
    """Resolve's default mismatch mode scales the source to FIT the frame.
    Return the extra zoom that makes it FILL (centre crop) instead."""
    if not (src_w and src_h):
        return 1.0
    fit = min(dst_w / src_w, dst_h / src_h)
    fill = max(dst_w / src_w, dst_h / src_h)
    return round(fill / fit, 4)


def frames(src_in: float, src_out: float, fps: float) -> tuple[int, int]:
    """Source in/out seconds → clipInfo startFrame/endFrame (endFrame inclusive)."""
    start = int(round(src_in * fps))
    end = max(start, int(round(src_out * fps)) - 1)
    return start, end


class ResolveBridge:
    def __init__(self, resolve: Any, *, sleep: Callable[[float], None] = time.sleep,
                 render_timeout: float = 1800.0, lut_dir: str | None = None,
                 keep_project: bool = True):
        self.resolve = resolve
        self.sleep = sleep
        self.render_timeout = render_timeout
        self.lut_dir = lut_dir
        self.keep_project = keep_project
        self.pm = None
        self.project = None
        self.project_name: str | None = None
        self.log: list[str] = []

    # ------------------------------------------------------------- checks
    def doctor(self) -> dict[str, Any]:
        """Check product (must be Studio), version and every API we call."""
        report: dict[str, Any] = {"ok": True, "missing": [], "optional_missing": []}
        r = self.resolve
        for m in REQUIRED_API["resolve"]:
            if not _has(r, m):
                report["missing"].append(f"Resolve.{m}")
        product = r.GetProductName() if _has(r, "GetProductName") else ""
        report["product"] = product
        report["version"] = r.GetVersionString() if _has(r, "GetVersionString") else ""
        report["studio"] = "studio" in str(product).lower()
        pm = r.GetProjectManager()
        for m in REQUIRED_API["project_manager"]:
            if not _has(pm, m):
                report["missing"].append(f"ProjectManager.{m}")
        name = f"Flow_doctor_{int(time.time())}"
        project = pm.CreateProject(name)
        if not project:
            report["missing"].append("ProjectManager.CreateProject returned None")
        else:
            try:
                for m in REQUIRED_API["project"]:
                    if not _has(project, m):
                        report["missing"].append(f"Project.{m}")
                mp = project.GetMediaPool()
                for m in REQUIRED_API["media_pool"]:
                    if not _has(mp, m):
                        report["missing"].append(f"MediaPool.{m}")
                report["mp4_codecs"] = project.GetRenderCodecs("mp4") if _has(project, "GetRenderCodecs") else {}
            finally:
                pm.CloseProject(project)
                pm.DeleteProject(name)
        report["ok"] = not report["missing"] and report["studio"]
        return report

    # -------------------------------------------------------------- build
    def build(self, plan: dict[str, Any], endcard_path: Path | None) -> dict[str, Any]:
        """Execute a plan. Returns {project, render_path}. Cleans up on failure."""
        try:
            self._create_project(plan)
            self._settings(plan)
            items = self._import(plan, endcard_path)
            timeline, tl_items = self._timeline(plan, items)
            self._grade(plan, tl_items)
            self._reframe(plan, tl_items, items)
            if endcard_path is not None:
                self._append_endcard(plan, items["endcard"])
            out = self._render(plan)
            self.pm.SaveProject()
            if not self.keep_project:
                self.cleanup()
            return {"project": self.project_name, "render_path": out, "log": self.log}
        except Exception:
            self.cleanup()
            raise

    def cleanup(self) -> None:
        """Close and delete the project this run created (never any other)."""
        if self.pm is not None and self.project is not None and self.project_name:
            try:
                self.pm.CloseProject(self.project)
            finally:
                self.pm.DeleteProject(self.project_name)
                self.log.append(f"cleanup: deleted project {self.project_name}")
        self.project = None

    # -------------------------------------------------------------- steps
    def _create_project(self, plan):
        self.pm = self.resolve.GetProjectManager()
        if not self.pm:
            raise _fail("resolve_connect", "GetProjectManager returned None")
        name = plan["run_id"]
        proj = self.pm.CreateProject(name)
        if not proj:
            raise _fail("create_project", f"CreateProject({name!r}) failed — name already used?",
                        hint="rename or delete the existing project in Resolve's Project Manager")
        self.project, self.project_name = proj, name
        self.log.append(f"create_project: {name}")

    def _settings(self, plan):
        f = plan["frame"]
        for key, val in (("timelineResolutionWidth", str(f["width"])),
                         ("timelineResolutionHeight", str(f["height"])),
                         ("timelineFrameRate", str(f["fps"])),
                         ("timelinePlaybackFrameRate", str(f["fps"]))):
            if not self.project.SetSetting(key, val):
                raise _fail("project_settings", f"SetSetting({key}, {val}) failed")
        self.log.append(f"project_settings: {f['width']}x{f['height']}@{f['fps']}")

    def _import(self, plan, endcard_path):
        mp = self.project.GetMediaPool()
        paths = [c["path"] for c in plan["clips"]]
        imported = mp.ImportMedia(paths) or []
        if len(imported) != len(paths):
            raise _fail("import_media", f"imported {len(imported)} of {len(paths)} clips",
                        hint="a clip may be corrupt or an unsupported codec")
        items = {c["id"]: it for c, it in zip(plan["clips"], imported)}
        if endcard_path is not None:
            ec = mp.ImportMedia([str(endcard_path)]) or []
            if len(ec) != 1:
                raise _fail("end_card", f"could not import end card {endcard_path}")
            items["endcard"] = ec[0]
        self.log.append(f"import_media: {len(imported)} clips")
        return items

    def _timeline(self, plan, items):
        mp = self.project.GetMediaPool()
        tl = mp.CreateEmptyTimeline(plan["run_id"])
        if not tl:
            raise _fail("timeline", "CreateEmptyTimeline failed")
        fps_by_clip = {c["id"]: float(c["fps"]) for c in plan["clips"]}
        infos, order = [], []
        for seg in plan["timeline"]:
            if seg["role"] == "endcard":
                continue
            s, e = frames(seg["src_in"], seg["src_out"], fps_by_clip[seg["clip_id"]])
            infos.append({"mediaPoolItem": items[seg["clip_id"]], "startFrame": s, "endFrame": e,
                          "trackIndex": 1})
            order.append(seg["clip_id"])
        appended = mp.AppendToTimeline(infos) or []
        if len(appended) != len(infos):
            raise _fail("append_timeline", f"appended {len(appended)} of {len(infos)} segments")
        self.timeline = tl
        self.log.append(f"append_timeline: {len(appended)} segments")
        return tl, list(zip(order, appended))

    def _set_lut(self, item, node: int, lut: str) -> bool:
        if _has(item, "SetLUT"):
            return bool(item.SetLUT(node, lut))
        if _has(item, "GetNodeGraph"):
            g = item.GetNodeGraph()
            return bool(g and g.SetLUT(node, lut))
        return False

    def _grade(self, plan, tl_items):
        g = plan["grade"]
        if g["mode"] == "leave":
            return
        if g["mode"] == "brand":
            src = Path(g["lut"])
            if not src.exists():
                raise _fail("grade", f"brand LUT missing: {src}", hint="add grade.cube or use --grade natural")
            lut_ref = str(src)
            if self.lut_dir:
                dst = Path(self.lut_dir) / "TYGFlow" / f"{plan['brand']['id']}.cube"
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, dst)
                lut_ref = str(dst)
            self.project.RefreshLUTList()
            for cid, item in tl_items:
                if not self._set_lut(item, 1, lut_ref):
                    raise _fail("grade", f"SetLUT failed on {cid}", hint="check the .cube file is valid")
            self.log.append(f"grade: LUT {lut_ref} on {len(tl_items)} items")
        else:
            for cid, item in tl_items:
                if not item.SetCDL(g["cdl"][cid]):
                    raise _fail("grade", f"SetCDL failed on {cid}")
            self.log.append(f"grade: natural CDL on {len(tl_items)} items")

    def _reframe(self, plan, tl_items, items):
        f = plan["frame"]
        dims = {c["id"]: (c["width"], c["height"]) for c in plan["clips"]}
        smart = 0
        for cid, item in tl_items:
            sw, sh = dims[cid]
            if sw * f["height"] == sh * f["width"]:
                continue   # same aspect, nothing to do
            if _has(item, "SmartReframe") and item.SmartReframe():
                smart += 1
                continue
            z = fill_zoom(sw, sh, f["width"], f["height"])
            if not (item.SetProperty("ZoomX", z) and item.SetProperty("ZoomY", z)):
                raise _fail("reframe", f"could not set zoom on {cid}")
        self.log.append(f"reframe: {smart} smart, {len(tl_items) - smart} zoom/centre")

    def _append_endcard(self, plan, item):
        ec = plan["end_card"]
        fps = plan["frame"]["fps"]
        info = {"mediaPoolItem": item, "startFrame": 0,
                "endFrame": max(0, int(round(ec["seconds"] * fps)) - 1), "trackIndex": 1}
        res = self.project.GetMediaPool().AppendToTimeline([info]) or []
        if len(res) != 1:
            raise _fail("end_card", "could not append the end card")
        self.log.append("end_card: appended")

    def _render(self, plan) -> str:
        r = plan["render"]
        f = plan["frame"]
        out_dir = str(Path(r["path"]).parent)
        codecs = self.project.GetRenderCodecs(r["format"]) or {}
        codec = next((v for k, v in codecs.items() if "264" in k or "264" in str(v)), r["codec"])
        if not self.project.SetCurrentRenderFormatAndCodec(r["format"], codec):
            raise _fail("render", f"render format {r['format']}/{codec} not available")
        ok = self.project.SetRenderSettings({
            "SelectAllFrames": True, "TargetDir": out_dir, "CustomName": r["name"],
            "FormatWidth": f["width"], "FormatHeight": f["height"], "FrameRate": f["fps"],
            "ExportVideo": True, "ExportAudio": True,
        })
        if not ok:
            raise _fail("render", "SetRenderSettings failed")
        job = self.project.AddRenderJob()
        if not job:
            raise _fail("render", "AddRenderJob failed")
        if not self.project.StartRendering([job]):
            raise _fail("render", "StartRendering failed")
        waited = 0.0
        while self.project.IsRenderingInProgress():
            if waited >= self.render_timeout:
                raise _fail("render", f"render still running after {self.render_timeout:.0f}s")
            self.sleep(2.0)
            waited += 2.0
        status = self.project.GetRenderJobStatus(job) or {}
        if str(status.get("JobStatus", "")).lower() != "complete":
            raise _fail("render", f"render job ended as {status.get('JobStatus')!r}: {status.get('Error', '')}")
        self.project.DeleteRenderJob(job)
        self.log.append(f"render: {r['path']}")
        return r["path"]


def connect_bridge(**kw) -> ResolveBridge:
    from .env import connect, resolve_paths
    try:
        resolve = connect()
    except FlowError:
        raise
    kw.setdefault("lut_dir", resolve_paths()["LUT_DIR"])
    return ResolveBridge(resolve, **kw)
