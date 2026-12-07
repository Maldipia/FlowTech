"""Flow.command updates itself on every double-click (git pull + new packages)."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(not (shutil.which("git") and shutil.which("bash") and shutil.which("shasum")),
                                reason="needs git, bash and shasum")


def _git(cwd, *args):
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *args], cwd=cwd, check=True,
                   capture_output=True)


@pytest.fixture
def setup(tmp_path):
    origin, work, pia, fake = (tmp_path / n for n in ("origin.git", "work", "pia", "bin"))
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    _git(tmp_path, "init", "-q", "-b", "main", str(work))
    shutil.copy(ROOT / "Flow.command", work / "Flow.command")
    (work / "requirements.txt").write_text("pyyaml\n")
    (work / "VERSION").write_text("v1\n")
    (work / "brand.yaml").write_text("a: 1\n")
    _git(work, "add", "-A")
    _git(work, "commit", "-qm", "v1")
    _git(work, "remote", "add", "origin", str(origin))
    _git(work, "push", "-q", "-u", "origin", "main")
    _git(tmp_path, "clone", "-q", str(origin), str(pia))
    (pia / ".venv" / "bin").mkdir(parents=True)
    (pia / ".venv/bin/activate").write_text('python() { echo "UI STARTED version=$(head -1 VERSION)"; }\n')
    fake.mkdir()
    (fake / "uv").write_text('#!/bin/bash\necho "uv $*" >> "$UVLOG"\n')
    (fake / "uv").chmod(0o755)

    def publish(version, req=None, launcher_note=None):
        (work / "VERSION").write_text(version + "\n")
        if req:
            (work / "requirements.txt").write_text((work / "requirements.txt").read_text() + req + "\n")
        if launcher_note:
            f = work / "Flow.command"
            f.write_text(f.read_text().replace('echo "Checking for updates…"', f'echo "Checking for updates… {launcher_note}"'))
        _git(work, "commit", "-qam", version)
        _git(work, "push", "-q")

    def launch():
        env = {**os.environ, "PATH": f"{fake}:{os.environ['PATH']}", "UVLOG": str(tmp_path / "uv.log")}
        env.pop("FLOW_UPDATED", None)
        out = subprocess.run(["bash", str(pia / "Flow.command")], cwd=tmp_path, env=env,
                             capture_output=True, text=True, timeout=60)
        return out.stdout + out.stderr

    return pia, publish, launch, tmp_path / "uv.log"


def test_launcher_updates_old_checkout_and_installs_new_packages(setup):
    pia, publish, launch, uvlog = setup
    publish("v2", req="anthropic", launcher_note="(new launcher)")
    out = launch()
    assert "Updated:" in out and "UI STARTED version=v2" in out
    assert "uv pip install" in uvlog.read_text()           # new requirement installed
    uvlog.write_text("")
    out = launch()                                          # second launch runs the new launcher
    assert "(new launcher)" in out and "Already the newest version" in out
    assert uvlog.read_text() == ""                          # nothing reinstalled


def test_launcher_keeps_hand_edits_and_survives_clashes(setup):
    pia, publish, launch, _ = setup
    publish("v2")
    (pia / "brand.yaml").write_text("a: mine\n")            # edit that does not clash
    out = launch()
    assert "UI STARTED version=v2" in out
    assert (pia / "brand.yaml").read_text() == "a: mine\n"
    (pia / "VERSION").write_text("v2\nmy note\n")           # edit that clashes with the next update
    publish("v3")
    out = launch()
    assert "UI STARTED version=v3" in out and "<<<<" not in (pia / "VERSION").read_text()
    assert "git stash list" in out
    assert subprocess.run(["git", "stash", "list"], cwd=pia, capture_output=True, text=True).stdout.strip()


def test_launcher_opens_when_offline(setup):
    pia, _, launch, _ = setup
    _git(pia, "remote", "set-url", "origin", "/nonexistent")
    out = launch()
    assert "Could not update" in out and "UI STARTED version=v1" in out
