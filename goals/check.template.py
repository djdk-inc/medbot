import subprocess
import sys
import tempfile
from pathlib import Path
from typing import cast

CONFIG: dict[str, object] = {}
RESULTS: list[bool] = []


def text(key: str) -> str:
    return str(CONFIG.get(key, ""))


def commands(key: str) -> list[list[str]]:
    return [list(map(str, item)) for item in cast(list[list[object]], CONFIG.get(key, []))]


def record(ok: bool, label: str) -> None:
    RESULTS.append(ok)
    sys.stdout.write(f"{'PASS' if ok else 'FAIL'}  {label}\n")
    sys.stdout.flush()


def run(args: list[str], cwd: Path, shell: bool = False) -> subprocess.CompletedProcess[str]:
    command: str | list[str] = " ".join(args) if shell else args
    return subprocess.run(command, cwd=cwd, shell=shell, capture_output=True, text=True, check=False)


def strings(key: str) -> list[str]:
    return [str(item) for item in cast(list[object], CONFIG.get(key, []))]


def check_outcomes(repo: Path) -> None:
    tests, evals = strings("tests"), strings("evals")
    if not tests and not evals:
        record(False, "outcome stated: give scripts/goal.py --test <node id> or --eval '<command>'")
    for node in tests:
        result = run(["uv", "run", "--frozen", "pytest", "-p", "no:cacheprovider", "-rA", node], repo)
        passed = result.returncode == 0 and f"PASSED {node}" in result.stdout.splitlines()
        record(passed, f"test passes: {node}")
    for command in evals:
        record(run([command], repo, shell=True).returncode == 0, f"eval passes: {command}")


def check_landed(repo: Path) -> None:
    record(run(["git", "status", "--porcelain"], repo).stdout.strip() == "", "working tree clean")
    unpushed = run(["git", "log", "--oneline", "--branches", "--not", "--remotes"], repo).stdout.strip()
    record(unpushed == "", "every commit is on a remote branch")
    branch = text("branch")
    if branch and branch != "main":
        heads = run(["git", "ls-remote", "--heads", "origin", branch], repo)
        record(heads.returncode == 0 and heads.stdout.strip() == "", f"branch {branch} landed and deleted from origin")


def check_gate_on_main() -> None:
    remote = text("remote")
    if not remote:
        record(False, "the repo has an origin remote: the work isn't on GitHub")
        return
    with tempfile.TemporaryDirectory() as tmp:
        clone = Path(tmp) / "main"
        if run(["git", "clone", "-q", "--depth", "1", remote, str(clone)], Path(tmp)).returncode != 0:
            record(False, f"fresh clone of {remote}")
            return
        for step in commands("setup"):
            if run(step, clone).returncode != 0:
                record(False, f"setup on a fresh clone of main: {' '.join(step)}")
                return
        gate = run(commands("gate")[0], clone)
        record(gate.returncode == 0, f"full gate green on a fresh clone of main: {' '.join(commands('gate')[0])}")
        if gate.returncode != 0:
            sys.stdout.write("\n".join((gate.stdout + gate.stderr).splitlines()[-25:]) + "\n")


def main() -> int:
    if not CONFIG:
        sys.stdout.write("FAIL  this is the template; create a goal with scripts/goal.py new <name>\n")
        return 1
    sys.stdout.write(f"goal: {text('name')}\n")
    repo = Path(text("repo"))
    check_outcomes(repo)
    check_landed(repo)
    check_gate_on_main()
    sys.stdout.write(f"{sum(RESULTS)}/{len(RESULTS)} checks pass\n")
    return 0 if RESULTS and all(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
