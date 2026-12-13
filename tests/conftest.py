import json
import os
import shutil
import subprocess
import tempfile
import time
from collections import defaultdict
from pathlib import Path
from typing import Any, Protocol, cast

import pytest

ROOT = Path(__file__).resolve().parent.parent
TIMINGS = ROOT / "work" / "test-timings.json"
STATE: dict[str, Path] = {}
DURATIONS: defaultdict[str, float] = defaultdict(float)
STALE_AFTER_SECONDS = 3600.0
REPORT = "MEDBOT_TEST_REPORT"
RUN = "MEDBOT_GATE_RUN"
OUTCOMES: list[tuple[str, str]] = []


def sweep_stale(base: Path, keep: Path) -> None:
    for candidate in base.iterdir():
        if candidate == keep:
            continue
        try:
            if time.time() - candidate.stat().st_mtime > STALE_AFTER_SECONDS:
                shutil.rmtree(candidate, ignore_errors=True)
        except OSError:
            continue


def recorded_timings() -> dict[str, float]:
    try:
        data = json.loads(TIMINGS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {str(key): float(value) for key, value in dict(data).items()}


def is_controller(config: pytest.Config) -> bool:
    return not hasattr(config, "workerinput")


def clear_git_repository_environment() -> None:
    names = subprocess.run(["git", "rev-parse", "--local-env-vars"], capture_output=True, text=True, check=True).stdout
    for name in names.split():
        os.environ.pop(name, None)


def pytest_configure(config: pytest.Config) -> None:
    clear_git_repository_environment()
    base = ROOT / "work" / "test-tmp"
    base.mkdir(parents=True, exist_ok=True)
    run_dir = Path(tempfile.mkdtemp(prefix=f"{os.getpid()}-", dir=base))
    sweep_stale(base, run_dir)
    STATE["run_dir"] = run_dir
    os.environ["TMPDIR"] = str(run_dir)
    tempfile.tempdir = str(run_dir)


class Worker(Protocol):
    config: pytest.Config
    workerinput: dict[str, Any]


def pytest_configure_node(node: Worker) -> None:
    node.workerinput["dist"] = node.config.getoption("dist")


def workers(config: pytest.Config) -> int:
    workerinput = cast(dict[str, Any], getattr(config, "workerinput", {}))
    if workerinput.get("dist") != "worksteal":
        return 1
    return int(workerinput["workercount"])


def lanes(ranked: list[pytest.Item], count: int) -> list[pytest.Item]:
    dealt: list[list[pytest.Item]] = [[] for _ in range(count)]
    for index, item in enumerate(ranked):
        turn, place = divmod(index, count)
        dealt[place if turn % 2 == 0 else count - 1 - place].append(item)
    return [item for lane in sorted(dealt, key=len) for item in lane]


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    timings = recorded_timings()
    ranked = sorted(items, key=lambda item: -timings.get(item.nodeid, 0.0))
    items[:] = lanes(ranked, workers(config))


def outcome_of(report: pytest.TestReport) -> str | None:
    if report.when == "call":
        return "XFAIL" if hasattr(report, "wasxfail") else report.outcome.upper()
    if report.failed:
        return "ERROR"
    return "SKIPPED" if report.skipped else None


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    DURATIONS[report.nodeid] += report.duration
    outcome = outcome_of(report)
    if outcome is not None:
        OUTCOMES.append((report.nodeid, outcome))


def write_report(target: str) -> None:
    path = ROOT / target
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(f"{path.name}.partial")
    partial.write_text(json.dumps({"run": os.environ.get(RUN, ""), "outcomes": OUTCOMES}), encoding="utf-8")
    partial.replace(path)


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    run_dir = STATE.get("run_dir")
    if run_dir is not None:
        shutil.rmtree(run_dir, ignore_errors=True)
    if is_controller(session.config) and DURATIONS:
        merged = {**recorded_timings(), **{path: round(seconds, 3) for path, seconds in DURATIONS.items()}}
        TIMINGS.parent.mkdir(parents=True, exist_ok=True)
        TIMINGS.write_text(json.dumps(dict(sorted(merged.items())), indent=2) + "\n", encoding="utf-8")
    target = os.environ.get(REPORT)
    if is_controller(session.config) and target:
        write_report(target)
