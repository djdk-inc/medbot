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
REPORTS = "MEDBOT_ACCEPTANCE_REPORTS"
RUN = "MEDBOT_GATE_RUN"
OUTCOME = re.compile(r"^(PASSED|FAILED|ERROR) (tests/\S+?)(?:\[.*?\])?(?: - .*)?$", flags=re.MULTILINE)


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
NODE_CASES = [(fr, line) for fr, line in CASES if NODE.match(line)]
LINE_CASES = [(fr, line) for fr, line in CASES if not NODE.match(line)]
NODES = sorted({match.group(1) for _, line in NODE_CASES if (match := NODE.match(line))})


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


def node_of(nodeid: str) -> str:
    return nodeid.split("[", 1)[0]


def passed_of(outcomes: list[tuple[str, str]]) -> list[str]:
    failed = {node_of(node) for outcome, node in outcomes if outcome != "PASSED"}
    return sorted({node_of(node) for outcome, node in outcomes if outcome == "PASSED"} - failed)


def passed_in(summary: str) -> list[str]:
    """Node ids that passed in a `pytest -rA` summary. A parametrized node prints one line per case
    (`PASSED node[case]`); it counts as passed only when no case failed or errored."""
    return passed_of([(outcome, node) for outcome, node in OUTCOME.findall(summary)])


def reported() -> list[tuple[str, str]] | None:
    names = os.environ.get(REPORTS)
    if not names:
        return None
    run_id = os.environ.get(RUN, "")
    assert run_id, f"{REPORTS} is set without {RUN}"
    outcomes: list[tuple[str, str]] = []
    for name in names.split(os.pathsep):
        path = ROOT / name
        assert path.is_file(), f"{name}: no test report from this gate run"
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data.get("run") == run_id, f"{name}: the report is from another run"
        outcomes.extend((str(outcome), str(node)) for node, outcome in data["outcomes"])
    return outcomes


def run_nodes(nodes: list[str]) -> list[str]:
    if not nodes:
        return []
    args = [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-rA", "-n", "auto", "--dist", "loadfile"]
    result = run([*args, *nodes])
    return passed_in(result.stdout)


def resolve() -> list[str]:
    outcomes = reported()
    if outcomes is None:
        return run_nodes(NODES)
    covered = {node_of(node) for _, node in outcomes}
    return sorted({*passed_of(outcomes), *run_nodes([node for node in NODES if node not in covered])})


@functools.cache
def passed_nodes() -> frozenset[str]:
    run_id = os.environ.get("PYTEST_XDIST_TESTRUNUID")
    if not run_id:
        return frozenset(resolve())
    shared = ROOT / "work" / "acceptance"
    shared.mkdir(parents=True, exist_ok=True)
    saved = shared / f"{run_id}.json"
    with (shared / f"{run_id}.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not saved.exists():
            saved.write_text(json.dumps(resolve()))
        return frozenset(str(node) for node in json.loads(saved.read_text()))


def test_a_parametrized_node_passes_only_when_every_case_passes() -> None:
    summary = "\n".join(
        [
            "PASSED tests/a.py::test_plain",
            "PASSED tests/a.py::test_cases[one]",
            "PASSED tests/a.py::test_cases[two words]",
            "PASSED tests/a.py::test_mixed[ok]",
            "FAILED tests/a.py::test_mixed[bad] - AssertionError: no",
            "ERROR tests/a.py::test_broken[x] - fixture missing",
            "FAILED tests/a.py::test_failed - AssertionError",
        ]
    )
    assert passed_in(summary) == ["tests/a.py::test_cases", "tests/a.py::test_plain"]


def write_report(path: Path, run_id: str, outcomes: list[tuple[str, str]]) -> str:
    path.write_text(json.dumps({"run": run_id, "outcomes": outcomes}), encoding="utf-8")
    return str(path)


def test_a_gate_report_proves_its_nodes_and_only_unreported_nodes_run_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    passed, failed, unreported = NODES[0], NODES[1], NODES[2]
    outcomes = [(f"{passed}[a]", "PASSED"), (f"{passed}[b]", "PASSED"), (failed, "PASSED"), (failed, "ERROR")]
    outcomes += [(node, "PASSED") for node in NODES[3:]]
    monkeypatch.setenv(REPORTS, write_report(tmp_path / "report.json", "run-1", outcomes))
    monkeypatch.setenv(RUN, "run-1")
    ran: list[list[str]] = []

    def recorded(nodes: list[str]) -> list[str]:
        ran.append(nodes)
        return nodes

    monkeypatch.setattr(sys.modules[__name__], "run_nodes", recorded)
    resolved = resolve()
    assert ran == [[unreported]]
    assert passed in resolved and unreported in resolved and failed not in resolved


def test_a_missing_or_stale_gate_report_fails_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys.modules[__name__], "run_nodes", list[str])
    monkeypatch.setenv(RUN, "run-2")
    monkeypatch.setenv(REPORTS, str(tmp_path / "absent.json"))
    with pytest.raises(AssertionError, match="no test report"):
        resolve()
    monkeypatch.setenv(REPORTS, write_report(tmp_path / "old.json", "run-1", [(node, "PASSED") for node in NODES]))
    with pytest.raises(AssertionError, match="another run"):
        resolve()
    monkeypatch.delenv(RUN)
    with pytest.raises(AssertionError, match="without"):
        resolve()


def test_every_shipped_fr_names_its_acceptance() -> None:
    assert [fr for fr in PHASE_ONE if fr not in LINES] == []
    assert [fr for fr, lines in LINES.items() if not lines] == []


def case_ids(cases: list[tuple[str, str]]) -> list[str]:
    return [f"{fr}: {line.replace('`', '')}" for fr, line in cases]


@pytest.mark.parametrize(("fr", "line"), LINE_CASES, ids=case_ids(LINE_CASES))
def test_fr_acceptance_line_passes(fr: str, line: str) -> None:
    oracle = EXAM.match(line)
    if oracle:
        assert exam_results().get(oracle.group(1)) is True, f"{fr}: {oracle.group(1)} fails in exam.py run"
        return
    assert line == EVAL, (
        f"{fr} acceptance names files plus prose, not one pytest node id or {EVAL} or exam.py::O<n>: {line}"
    )
    result = run([sys.executable, "evals/run.py"])
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize(("fr", "line"), NODE_CASES, ids=case_ids(NODE_CASES))
def test_fr_acceptance_node_passes(fr: str, line: str) -> None:
    node = NODE.match(line)
    assert node, f"{fr}: {line}"
    assert node.group(1) in passed_nodes(), f"{fr}: {node.group(1)} did not pass"
