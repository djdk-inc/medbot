import hashlib
import json
import subprocess
import sys
from pathlib import Path
from typing import cast

GOAL_POINTER = Path("work") / "goal"
TAIL_LINES = 40


def git(root: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=False)


def repo_root(cwd: Path) -> Path | None:
    result = git(cwd, ["rev-parse", "--show-toplevel"])
    return Path(result.stdout.strip()) if result.returncode == 0 else None


def base_ref(root: Path) -> str:
    for ref in ("origin/main", "main"):
        if git(root, ["rev-parse", "--verify", "--quiet", ref]).returncode == 0:
            return ref
    return "HEAD"


def has_changes(root: Path, base: str) -> bool:
    committed = git(root, ["diff", "--name-only", f"{base}...HEAD"]).stdout.strip()
    working = git(root, ["status", "--porcelain", "--untracked-files=all"]).stdout.strip()
    return bool(committed or working)


def tail(text: str) -> str:
    return "\n".join(text.splitlines()[-TAIL_LINES:])


def goal_failures(root: Path) -> str | None:
    pointer = root / GOAL_POINTER
    if not pointer.is_file():
        return None
    checker = Path(pointer.read_text(encoding="utf-8").strip()).expanduser() / "check.py"
    recorded = checker.with_name("check.py.sha256")
    if not checker.is_file() or not recorded.is_file():
        return f"the goal named in {GOAL_POINTER} has no frozen checker at {checker}"
    expected = recorded.read_text(encoding="utf-8").split()[0]
    if hashlib.sha256(checker.read_bytes()).hexdigest() != expected:
        return f"{checker} no longer matches its recorded sha256: the goal cannot complete"
    result = subprocess.run([sys.executable, str(checker)], cwd=root, capture_output=True, text=True, check=False)
    return None if result.returncode == 0 else tail(result.stdout + result.stderr)


def gate_failures(root: Path) -> str | None:
    base = base_ref(root)
    if not has_changes(root, base):
        return None
    gate = root / "scripts" / "gate.py"
    result = subprocess.run(
        ["uv", "run", "--quiet", "python", str(gate), "--base", base],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    return None if result.returncode == 0 else tail(result.stdout + result.stderr)


def main() -> int:
    event = cast(dict[str, object], json.loads(sys.stdin.read() or "{}"))
    if event.get("stop_hook_active"):
        return 0
    root = repo_root(Path(str(event.get("cwd") or ".")))
    if root is None:
        return 0
    found: list[str] = []
    gate = gate_failures(root)
    if gate is not None:
        found.append(f"The gate is red on this tree's diff:\n{gate}")
    goal = goal_failures(root)
    if goal is not None:
        found.append(f"The goal checker is red:\n{goal}")
    if not found:
        return 0
    reason = (
        "\n\n".join(found) + "\n\nFix these before stopping. If one is blocked on access, say what is missing and stop."
    )
    sys.stdout.write(json.dumps({"decision": "block", "reason": reason}) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
