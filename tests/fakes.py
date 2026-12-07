"""A recording fake of the DaVinci Resolve scripting API (README v21.0.4 names)."""

from __future__ import annotations


class Recorder:
    def __init__(self):
        self.calls: list[tuple] = []

    def rec(self, *a):
        self.calls.append(a)


class FakeItem:
    def __init__(self, rec, name, fail=None):
        self.rec, self.name, self.fail = rec, name, fail or set()
        self.props, self.cdl, self.lut = {}, None, None

    def SetLUT(self, node, path):
        self.rec.rec("SetLUT", self.name, node, path)
        self.lut = path
        return "SetLUT" not in self.fail

    def SetCDL(self, cdl):
        self.rec.rec("SetCDL", self.name, cdl)
        self.cdl = cdl
        return "SetCDL" not in self.fail

    def SetProperty(self, k, v):
        self.rec.rec("SetProperty", self.name, k, v)
        self.props[k] = v
        return True


class FakeMediaPool:
    def __init__(self, rec, fail):
        self.rec, self.fail = rec, fail
        self.timeline_items: list[FakeItem] = []

    def ImportMedia(self, paths):
        self.rec.rec("ImportMedia", list(paths))
        if "ImportMedia" in self.fail:
            return []
        return [f"mpi:{p}" for p in paths]

    def CreateEmptyTimeline(self, name):
        self.rec.rec("CreateEmptyTimeline", name)
        return "timeline"

    def AppendToTimeline(self, infos):
        self.rec.rec("AppendToTimeline", infos)
        if "AppendToTimeline" in self.fail:
            return []
        out = [FakeItem(self.rec, f"ti{len(self.timeline_items) + i}", self.fail) for i in range(len(infos))]
        self.timeline_items += out
        return out


class FakeProject:
    def __init__(self, rec, fail, render_hook=None):
        self.rec, self.fail = rec, fail
        self.mp = FakeMediaPool(rec, fail)
        self.settings, self.render_settings = {}, {}
        self.polls = 2
        self.render_hook = render_hook

    def SetSetting(self, k, v):
        self.rec.rec("SetSetting", k, v)
        self.settings[k] = v
        return True

    def GetMediaPool(self):
        return self.mp

    def RefreshLUTList(self):
        self.rec.rec("RefreshLUTList")
        return True

    def GetRenderCodecs(self, fmt):
        return {"H.264": "H264", "H.265": "H265"}

    def SetCurrentRenderFormatAndCodec(self, f, c):
        self.rec.rec("SetCurrentRenderFormatAndCodec", f, c)
        return True

    def SetRenderSettings(self, s):
        self.rec.rec("SetRenderSettings", s)
        self.render_settings = s
        return True

    def AddRenderJob(self):
        self.rec.rec("AddRenderJob")
        return "job-1"

    def StartRendering(self, jobs):
        self.rec.rec("StartRendering", jobs)
        if self.render_hook:
            self.render_hook(self.render_settings)
        return "StartRendering" not in self.fail

    def IsRenderingInProgress(self):
        self.polls -= 1
        return self.polls > 0

    def GetRenderJobStatus(self, job):
        return {"JobStatus": "Failed" if "render" in self.fail else "Complete", "CompletionPercentage": 100}

    def DeleteRenderJob(self, job):
        return True


class FakePM:
    def __init__(self, rec, fail, render_hook=None):
        self.rec, self.fail, self.render_hook = rec, fail, render_hook
        self.projects: dict[str, FakeProject] = {}
        self.open: set[str] = set()

    def CreateProject(self, name):
        self.rec.rec("CreateProject", name)
        if name in self.projects:
            return None
        p = FakeProject(self.rec, self.fail, self.render_hook)
        self.projects[name] = p
        self.open.add(name)
        return p

    def CloseProject(self, p):
        self.rec.rec("CloseProject")
        self.open = {n for n in self.open if self.projects[n] is not p}
        return True

    def DeleteProject(self, name):
        self.rec.rec("DeleteProject", name)
        if name in self.open:
            return False
        self.projects.pop(name, None)
        return True

    def SaveProject(self):
        self.rec.rec("SaveProject")
        return True


class FakeResolve:
    def __init__(self, fail=(), product="DaVinci Resolve Studio", render_hook=None):
        self.rec = Recorder()
        self.fail = set(fail)
        self.pm = FakePM(self.rec, self.fail, render_hook)
        self.product = product

    def GetProjectManager(self):
        return self.pm

    def GetProductName(self):
        return self.product

    def GetVersionString(self):
        return "21.0.4"

    @property
    def calls(self):
        return self.rec.calls
