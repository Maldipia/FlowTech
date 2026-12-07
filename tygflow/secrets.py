"""Secrets come from env vars or the macOS Keychain, never from files in the repo.

Keychain: `security add-generic-password -s tygflow -a FLOW_N8N_SECRET_SB -w '<value>'`
"""

from __future__ import annotations

import os
import platform
import subprocess

SERVICE = "tygflow"


def get(name: str, *, keychain: bool = True) -> str | None:
    val = os.environ.get(name)
    if val:
        return val
    if keychain and platform.system() == "Darwin":
        try:
            proc = subprocess.run(["security", "find-generic-password", "-s", SERVICE, "-a", name, "-w"],
                                  capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            return None
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()
    return None
