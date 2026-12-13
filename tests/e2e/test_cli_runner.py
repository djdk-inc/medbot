import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.support.medhome import ROOT, TODAY, build_home
from tests.support.medrun import run_medbot

COMMANDS = (
    ("run", "--today", TODAY),
    ("pending", "--json"),
    ("approve", "D-000000000000"),
    ("check",),
    ("metric", "--today", "13/45/2026"),
    ("--help",),
    ("no-such-command",),
    (),
)


def outcomes(home: Path, launch: str) -> list[tuple[int, str, str]]:
    env = {**os.environ, "MEDBOT_HOME": str(home), "PYTHONPATH": str(ROOT / "src" / "python")}
    seen: list[tuple[int, str, str]] = []
    for command in COMMANDS:
        if launch == "process":
            done = subprocess.run(
                [sys.executable, "-m", "medbot", *command], capture_output=True, text=True, env=env, cwd=home.parent
            )
        else:
            done = run_medbot(command, env=env, cwd=home.parent)
        seen.append((done.returncode, done.stdout, done.stderr))
    return seen


@pytest.mark.parametrize("profile", ["whole", "missing"])
def test_the_fork_runner_gives_exactly_what_a_fresh_medbot_process_gives(tmp_path: Path, profile: str) -> None:
    home = build_home(tmp_path / "home")
    if profile == "missing":
        (home / "profile.toml").unlink()
    pristine = tmp_path / "pristine"
    shutil.copytree(home, pristine)
    real = outcomes(home, "process")
    shutil.rmtree(home)
    shutil.copytree(pristine, home)
    assert outcomes(home, "fork") == real
