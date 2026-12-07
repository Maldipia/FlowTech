"""OS detection and DaVinci Resolve scripting paths (brief section 3).

Source of truth for the API is Resolve's own
Developer/Scripting/README.txt on the machine; `flow doctor` checks it.
"""

from __future__ import annotations

import importlib
import os
import platform
import sys
from pathlib import Path

from .errors import PrereqError


def os_name() -> str:
    s = platform.system()
    return {"Darwin": "mac", "Windows": "windows"}.get(s, "linux")


def default_paths(osn: str | None = None) -> dict[str, str]:
    osn = osn or os_name()
    if osn == "mac":
        api = "/Library/Application Support/Blackmagic Design/DaVinci Resolve/Developer/Scripting"
        return {
            "RESOLVE_SCRIPT_API": api,
            "RESOLVE_SCRIPT_LIB": "/Applications/DaVinci Resolve/DaVinci Resolve.app/Contents/Libraries/Fusion/fusionscript.so",
            "MODULES": f"{api}/Modules",
            "LUT_DIR": "/Library/Application Support/Blackmagic Design/DaVinci Resolve/LUT",
        }
    if osn == "windows":
        pd = os.environ.get("PROGRAMDATA", r"C:\ProgramData")
        api = rf"{pd}\Blackmagic Design\DaVinci Resolve\Support\Developer\Scripting"
        return {
            "RESOLVE_SCRIPT_API": api,
            "RESOLVE_SCRIPT_LIB": r"C:\Program Files\Blackmagic Design\DaVinci Resolve\fusionscript.dll",
            "MODULES": rf"{api}\Modules",
            "LUT_DIR": rf"{pd}\Blackmagic Design\DaVinci Resolve\Support\LUT",
        }
    api = "/opt/resolve/Developer/Scripting"
    return {"RESOLVE_SCRIPT_API": api, "RESOLVE_SCRIPT_LIB": "/opt/resolve/libs/Fusion/fusionscript.so",
            "MODULES": f"{api}/Modules", "LUT_DIR": "/opt/resolve/LUT"}


def resolve_paths() -> dict[str, str]:
    d = default_paths()
    api = os.environ.get("RESOLVE_SCRIPT_API", d["RESOLVE_SCRIPT_API"])
    return {
        "RESOLVE_SCRIPT_API": api,
        "RESOLVE_SCRIPT_LIB": os.environ.get("RESOLVE_SCRIPT_LIB", d["RESOLVE_SCRIPT_LIB"]),
        "MODULES": str(Path(api) / "Modules"),
        "LUT_DIR": os.environ.get("FLOW_RESOLVE_LUT_DIR", d["LUT_DIR"]),
    }


def connect():
    """Return the live `resolve` object or raise PrereqError with the exact fix."""
    p = resolve_paths()
    os.environ.setdefault("RESOLVE_SCRIPT_API", p["RESOLVE_SCRIPT_API"])
    os.environ.setdefault("RESOLVE_SCRIPT_LIB", p["RESOLVE_SCRIPT_LIB"])
    if p["MODULES"] not in sys.path:
        sys.path.append(p["MODULES"])
    if not Path(p["RESOLVE_SCRIPT_LIB"]).exists():
        raise PrereqError(f"Resolve scripting library not found at {p['RESOLVE_SCRIPT_LIB']}",
                          hint="install DaVinci Resolve Studio, or set RESOLVE_SCRIPT_LIB")
    try:
        dvr = importlib.import_module("DaVinciResolveScript")
    except ImportError as exc:
        raise PrereqError(f"cannot import DaVinciResolveScript from {p['MODULES']}",
                          hint="set RESOLVE_SCRIPT_API to Resolve's Developer/Scripting folder") from exc
    resolve = dvr.scriptapp("Resolve")
    if resolve is None:
        raise PrereqError("Resolve did not answer",
                          hint="open DaVinci Resolve (it must be the paid Studio version; the free one blocks "
                               "outside scripts), set Preferences → System → General → External scripting "
                               "using → Local, and restart Resolve")
    return resolve
