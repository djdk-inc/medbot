import json
import os
import re
import subprocess
import sys
from pathlib import Path


def test_built_project_reports_name_and_version() -> None:
    subprocess.run([sys.executable, "scripts/build.py"], check=True)
    info = json.loads(Path("dist/build-info.json").read_text(encoding="utf-8"))
    assert info["name"] == "medbot"
    assert re.match(r"^\d+\.\d+\.\d+$", info["version"])
    assert Path("src/python/medbot/__main__.py").exists()


def test_the_medbot_command_runs_from_the_checkout(tmp_path: Path) -> None:
    help_text = subprocess.run(
        ["uv", "run", "--frozen", "medbot", "--help"], capture_output=True, text=True, check=True
    )
    assert "run" in help_text.stdout
    assert "approve" in help_text.stdout
    env = {**os.environ, "MEDBOT_HOME": str(tmp_path / "nowhere")}
    missing = subprocess.run(["uv", "run", "--frozen", "medbot", "run"], capture_output=True, text=True, env=env)
    assert missing.returncode == 1
    assert "has no profile.toml" in missing.stderr
