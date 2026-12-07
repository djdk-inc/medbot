import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent


def test_release_refuses_a_major_bump() -> None:
    result = subprocess.run(
        [sys.executable, "scripts/release.py", "--bump", "major", "--dry-run"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "named release" in result.stdout + result.stderr


def test_version_is_x_y_z() -> None:
    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    assert len(str(version).split(".")) == 3
