import hashlib
import re
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = ROOT / "goals" / "check.template.py"
MARKER = "CONFIG: dict[str, object] = {}"
NAME = re.compile(r"^[a-z0-9][a-z0-9-]*$")
SETUP = [["uv", "sync", "--locked", "--quiet"], ["uv", "run", "python", "scripts/setup.py"]]
GATE = [["uv", "run", "python", "scripts/gate.py", "--full"]]
NODE = re.compile(r"^tests/[\w/]+\.py::\w+(\[[^\]]*\])?$")
USAGE = "usage: scripts/goal.py new <name> (--test <pytest node id> | --eval '<command>')... [--root <dir>]"


@dataclass
class Options:
    name: str
    root: Path = field(default_factory=lambda: Path.home() / "workspace" / "goal-checks")
    tests: list[str] = field(default_factory=list[str])
    evals: list[str] = field(default_factory=list[str])


def git(args: list[str]) -> str:
    result = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=False)
    return result.stdout.strip() if result.returncode == 0 else ""


def parse(argv: list[str]) -> Options:
    if len(argv) < 2 or argv[0] != "new" or not NAME.match(argv[1]):
        raise SystemExit(USAGE)
    options = Options(name=argv[1])
    rest = argv[2:]
    while rest:
        flag, value, rest = rest[0], rest[1] if len(rest) > 1 else None, rest[2:]
        if value is None:
            raise SystemExit(f"{flag} needs a value\n{USAGE}")
        if flag == "--test":
            if not NODE.match(value):
                raise SystemExit(f"--test takes a pytest node id (tests/<file>.py::<test>), not {value!r}\n{USAGE}")
            options.tests.append(value)
        elif flag == "--eval":
            options.evals.append(value)
        elif flag == "--root":
            options.root = Path(value).expanduser()
        else:
            raise SystemExit(f"unknown argument: {flag}\n{USAGE}")
    if not options.tests and not options.evals:
        raise SystemExit(f"a goal points at tests: give at least one --test <node id> or --eval '<command>'\n{USAGE}")
    return options


def render(options: Options, task_id: str) -> str:
    config = {
        "name": task_id,
        "repo": str(ROOT),
        "remote": git(["remote", "get-url", "origin"]),
        "branch": git(["branch", "--show-current"]),
        "tests": options.tests,
        "evals": options.evals,
        "setup": SETUP,
        "gate": GATE,
    }
    template = TEMPLATE.read_text(encoding="utf-8")
    if template.count(MARKER) != 1:
        raise SystemExit(f"{TEMPLATE} must hold the line {MARKER!r} exactly once")
    return template.replace(MARKER, f"CONFIG: dict[str, object] = {config!r}")


def main(argv: list[str]) -> int:
    options = parse(argv)
    task_id = f"{options.name}-{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}"
    directory = options.root / task_id
    directory.mkdir(parents=True, exist_ok=False)
    checker = directory / "check.py"
    checker.write_text(render(options, task_id), encoding="utf-8")
    digest = hashlib.sha256(checker.read_bytes()).hexdigest()
    (directory / "check.py.sha256").write_text(f"{digest}  check.py\n", encoding="utf-8")
    first = subprocess.run([sys.executable, str(checker)], cwd=ROOT, capture_output=True, text=True, check=False)
    sys.stdout.write(first.stdout)
    if first.returncode == 0:
        sys.stdout.write(f"the outcome already holds: no work to do ({checker})\n")
        return 1
    goal = f"cd {directory} && shasum -a 256 -c check.py.sha256 && python3 check.py"
    sys.stdout.write(f"\nfrozen and red first: {checker}\n/goal {goal} exits 0\n")
    sys.stdout.write(f"point the Stop hook at it: echo {directory} > work/goal\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
