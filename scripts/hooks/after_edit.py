import json
import subprocess
import sys
from pathlib import Path
from typing import cast

ROOT = Path(__file__).resolve().parent.parent.parent
VENV_BIN = ROOT / ".venv" / "bin"


def run(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, cwd=ROOT, capture_output=True, text=True, check=False)


def problems(path: Path) -> list[str]:
    target = str(path)
    run([str(VENV_BIN / "ruff"), "check", "--fix", "--quiet", target])
    run([str(VENV_BIN / "ruff"), "format", "--quiet", target])
    found: list[str] = []
    lint = run([str(VENV_BIN / "ruff"), "check", "--quiet", target])
    if lint.returncode != 0:
        found.append(lint.stdout.strip())
    structure = run([str(VENV_BIN / "ast-grep"), "scan", target])
    if structure.returncode != 0:
        found.append((structure.stdout + structure.stderr).strip())
    return found


def main() -> int:
    event = cast(dict[str, object], json.loads(sys.stdin.read() or "{}"))
    raw_input = event.get("tool_input")
    tool_input: dict[str, object] = cast(dict[str, object], raw_input) if isinstance(raw_input, dict) else {}
    file_path = tool_input.get("file_path")
    if not file_path:
        return 0
    path = Path(str(file_path)).resolve()
    if path.suffix != ".py" or not path.is_file() or not path.is_relative_to(ROOT):
        return 0
    found = problems(path)
    if not found:
        return 0
    reason = f"after-edit: {path.relative_to(ROOT)} breaks a rule that runs at commit; fix it now:\n" + "\n".join(found)
    sys.stdout.write(json.dumps({"decision": "block", "reason": reason}) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
