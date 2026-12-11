import os
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
IDENTITY = {
    **os.environ,
    "GIT_AUTHOR_NAME": "test",
    "GIT_AUTHOR_EMAIL": "test@example.com",
    "GIT_COMMITTER_NAME": "test",
    "GIT_COMMITTER_EMAIL": "test@example.com",
}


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


def test_release_bump_stages_every_file_it_changes(tmp_path: Path) -> None:
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(ROOT), str(clone)], check=True)
    (clone / "scripts" / "release.py").write_text(
        (ROOT / "scripts" / "release.py").read_text(encoding="utf-8"), encoding="utf-8"
    )
    subprocess.run(
        ["git", "commit", "-q", "--allow-empty", "-am", "release.py under test"], cwd=clone, check=True, env=IDENTITY
    )
    bump = (
        "import sys; from pathlib import Path; sys.path.insert(0, 'scripts'); import release; "
        "print('\\n'.join(release.bump_version(Path('.'), '0.99.0')))"
    )
    env = {**os.environ, "UV_OFFLINE": "1"}
    staged = subprocess.run(
        [sys.executable, "-c", bump], cwd=clone, capture_output=True, text=True, check=True, env=env
    ).stdout.split()
    subprocess.run(["git", "add", *staged], cwd=clone, check=True)
    unstaged = subprocess.run(["git", "diff", "--name-only"], cwd=clone, capture_output=True, text=True, check=True)
    assert unstaged.stdout == ""
    lock = tomllib.loads((clone / "uv.lock").read_text(encoding="utf-8"))
    assert {p["name"]: p["version"] for p in lock["package"]}["medbot"] == "0.99.0"


def test_version_is_x_y_z() -> None:
    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    assert len(str(version).split(".")) == 3
