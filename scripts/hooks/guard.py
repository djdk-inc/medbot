import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import cast

ROOT = Path(__file__).resolve().parent.parent.parent
EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
WRITES = re.compile(r"(?:^|[;&|(]\s*)(?:git\s+(?:-C\s+\S+\s+)?(?:commit|push)\b|(?:uv\s+run\s+)?land\b)")


def bash_rules() -> list[tuple[re.Pattern[str], str]]:
    data = tomllib.loads((ROOT / "enforcement.toml").read_text(encoding="utf-8"))
    return [(re.compile(rule["pattern"]), rule["reason"]) for rule in data["guard"]["bash"]]


def existing_dir(path: Path) -> Path:
    current = path if path.is_dir() else path.parent
    while not current.exists() and current != current.parent:
        current = current.parent
    return current


def branch_of(path: Path) -> str:
    result = subprocess.run(
        ["git", "-C", str(existing_dir(path)), "branch", "--show-current"], capture_output=True, text=True, check=False
    )
    return result.stdout.strip() if result.returncode == 0 else ""


def bash_reason(command: str) -> str | None:
    for pattern, reason in bash_rules():
        if pattern.search(command):
            return reason
    return None


def edit_reason(file_path: str) -> str | None:
    path = Path(file_path).expanduser()
    if path.name == "check.py" and path.with_name("check.py.sha256").exists():
        return (
            "this goal checker is frozen; changing what done means is a new conversation with the owner (directive 01)"
        )
    if branch_of(path) == "main":
        return "edits happen on a work branch in its own worktree, never on main (directives 05, 16)"
    return None


def preflight_state() -> Path | None:
    result = subprocess.run(
        ["git", "-C", str(ROOT), "rev-parse", "--path-format=absolute", "--git-dir"],
        capture_output=True,
        text=True,
        check=False,
    )
    state = Path(result.stdout.strip()) / "preflight" / "state.json"
    return state if result.returncode == 0 and state.is_file() else None


def recorded_guard(state: Path, event: dict[str, object]) -> str | None:
    copy = state.parent / "guard.py"
    if not copy.is_file():
        raise FileNotFoundError(copy)
    done = subprocess.run(
        [sys.executable, str(copy), "--guard"],
        input=json.dumps(event),
        capture_output=True,
        text=True,
        check=True,
        timeout=20,
    )
    if not done.stdout.strip():
        return None
    output = cast(dict[str, dict[str, object]], json.loads(done.stdout))
    return str(output["hookSpecificOutput"]["permissionDecisionReason"])


def writes_repo(tool: str, tool_input: dict[str, object]) -> bool:
    if tool == "Bash":
        return WRITES.search(str(tool_input.get("command", ""))) is not None
    if tool in EDIT_TOOLS:
        target = Path(str(tool_input.get("file_path") or tool_input.get("notebook_path") or "")).expanduser()
        return target.is_absolute() and target.resolve().is_relative_to(ROOT.resolve())
    return False


def preflight_reason(event: dict[str, object], tool: str, tool_input: dict[str, object]) -> str | None:
    state = preflight_state()
    if state is None:
        return None
    try:
        data = cast(dict[str, object], json.loads(state.read_text(encoding="utf-8")))
    except ValueError:
        data = {"pass": False, "red": [f"preflight state {state} is unreadable; rerun preflight"]}
    if data.get("pass", True) is True:
        return None
    try:
        return recorded_guard(state, event)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        pass
    if not writes_repo(tool, tool_input):
        return None
    lines = "\n".join(str(line) for line in cast(list[object], data.get("red", [])))
    return (
        f"preflight is red, so repo writes wait until it is fixed (development directive 35):\n{lines}\n"
        "Fix what you can, then rerun preflight; report what you cannot fix."
    )


def decide(event: dict[str, object]) -> str | None:
    tool = str(event.get("tool_name", ""))
    raw_input = event.get("tool_input")
    tool_input: dict[str, object] = cast(dict[str, object], raw_input) if isinstance(raw_input, dict) else {}
    if (reason := preflight_reason(event, tool, tool_input)) is not None:
        return reason
    if tool == "Bash":
        return bash_reason(str(tool_input.get("command", "")))
    if tool in EDIT_TOOLS:
        target = tool_input.get("file_path") or tool_input.get("notebook_path")
        return edit_reason(str(target)) if target else None
    return None


def main() -> int:
    try:
        reason = decide(cast(dict[str, object], json.loads(sys.stdin.read() or "{}")))
    except (OSError, ValueError, KeyError, re.error) as error:
        reason = f"the guard could not read its rules or the event, so it holds the call ({error!r}; directive 19)"
    if reason is None:
        return 0
    output = {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": f"guard: {reason}",
        }
    }
    sys.stdout.write(json.dumps(output) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
