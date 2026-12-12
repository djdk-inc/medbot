import fcntl
import functools
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
PHASE_ONE = [f"FR-{number}" for number in range(1, 11)]
FENCE = re.compile(r"^```.*?^```", flags=re.MULTILINE | re.DOTALL)
DONE = re.compile(r"^- \*\*Status:\*\* done\b", flags=re.MULTILINE)
BLOCK = re.compile(r"^### (FR-\d+):(.*?)(?=^#{1,3} |\Z)", flags=re.MULTILINE | re.DOTALL)
ACCEPTANCE = re.compile(r"^- \*\*Acceptance:\*\*(.*?)(?=^- \*\*|\Z)", flags=re.MULTILINE | re.DOTALL)
NODE = re.compile(r"^`(tests/[\w/]+\.py::\w+)`$")
EVAL = "`evals/run.py`"
EXAM = re.compile(r"^`exam\.py::(O\d+)`$")


def acceptance(product: str) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for fr, body in BLOCK.findall(FENCE.sub("", product)):
        if not DONE.search(body):
            continue
        match = ACCEPTANCE.search(body)
        text = match.group(1) if match else ""
        found[fr] = [line.strip().removeprefix("- ").strip() for line in text.splitlines() if line.strip()]
    return found


LINES = acceptance((ROOT / "PRODUCT.md").read_text(encoding="utf-8"))
CASES = [(fr, line) for fr in sorted(LINES, key=lambda fr: int(fr[3:])) for line in LINES[fr]]


def clean_env() -> dict[str, str]:
    return {key: value for key, value in os.environ.items() if not key.startswith("PYTEST_")}


def run(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, cwd=ROOT, env=clean_env(), capture_output=True, text=True, check=False)


def run_exam() -> dict[str, bool]:
    env = {**clean_env(), "EXAM_JUDGE_MODEL": "offline/judge"}
    result = subprocess.run(
        [sys.executable, "exam.py", "run"], cwd=ROOT, env=env, capture_output=True, text=True, check=False
    )
    lines = [line for line in result.stdout.splitlines() if line.startswith("{")]
    assert lines, result.stdout[-2000:] + result.stderr[-2000:]
    return {str(key): bool(value) for key, value in json.loads(lines[-1]).items()}


@functools.cache
def exam_results() -> dict[str, bool]:
    run_id = os.environ.get("PYTEST_XDIST_TESTRUNUID")
    if not run_id:
        return run_exam()
    shared = ROOT / "work" / "exam"
    shared.mkdir(parents=True, exist_ok=True)
    saved = shared / f"{run_id}.json"
    with (shared / f"{run_id}.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not saved.exists():
            saved.write_text(json.dumps(run_exam()))
        return {str(key): bool(value) for key, value in json.loads(saved.read_text()).items()}


def test_every_shipped_fr_names_its_acceptance() -> None:
    assert [fr for fr in PHASE_ONE if fr not in LINES] == []
    assert [fr for fr, lines in LINES.items() if not lines] == []


@pytest.mark.parametrize(("fr", "line"), CASES, ids=[f"{fr}: {line.replace('`', '')}" for fr, line in CASES])
def test_fr_acceptance_line_passes(fr: str, line: str) -> None:
    node = NODE.match(line)
    oracle = EXAM.match(line)
    if oracle:
        assert exam_results().get(oracle.group(1)) is True, f"{fr}: {oracle.group(1)} fails in exam.py run"
        return
    if line == EVAL:
        result = run([sys.executable, "evals/run.py"])
        assert result.returncode == 0, result.stdout + result.stderr
        return
    assert node, f"{fr} acceptance names files plus prose, not one pytest node id or {EVAL} or exam.py::O<n>: {line}"
    result = run([sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-rA", node.group(1)])
    assert result.returncode == 0, result.stdout[-2000:]
    assert re.search(rf"^PASSED {re.escape(node.group(1))}$", result.stdout, flags=re.MULTILINE), result.stdout[-2000:]
