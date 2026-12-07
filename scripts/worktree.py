import re
import subprocess
import sys
from pathlib import Path

NAME = re.compile(r"^[a-z0-9][a-z0-9-]*$")


def git(args: list[str], cwd: Path) -> str:
    result = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise SystemExit(f"git {' '.join(args)} failed\n{result.stderr.strip()}")
    return result.stdout.strip()


def main_worktree_root(cwd: Path) -> Path:
    raw = git(["rev-parse", "--git-common-dir"], cwd)
    common = Path(raw)
    if not common.is_absolute():
        common = (cwd / common).resolve()
    return common.parent


def main() -> None:
    if len(sys.argv) != 2 or not NAME.match(sys.argv[1]):
        usage = "usage: uv run python scripts/worktree.py <workstream-name> (lowercase letters, digits, dashes)"
        raise SystemExit(usage)
    name = sys.argv[1]
    main_root = main_worktree_root(Path.cwd())
    has_origin = "origin" in git(["remote"], main_root).splitlines()
    if has_origin:
        git(["fetch", "origin"], main_root)
    base = "origin/main" if has_origin else "main"
    git(["rev-parse", "--verify", base], main_root)
    branch = f"work/{name}"
    if git(["branch", "--list", branch], main_root):
        raise SystemExit(f"branch {branch} already exists")
    directory = main_root.parent / f"{main_root.name}-worktrees" / name
    if directory.exists():
        raise SystemExit(f"worktree directory already exists: {directory}")
    git(["worktree", "add", "-b", branch, str(directory), base], main_root)
    sys.stdout.write(f"branch: {branch}\nworktree: {directory}\n")
    sys.stdout.write("next: cd into the worktree and run uv sync && uv run python scripts/setup.py there\n")


if __name__ == "__main__":
    main()
