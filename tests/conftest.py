import json
import os
import shutil
import subprocess
import tempfile
import time
from collections import defaultdict
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
TIMINGS = ROOT / "work" / "test-timings.json"
STATE: dict[str, Path] = {}
DURATIONS: defaultdict[str, float] = defaultdict(float)
STALE_AFTER_SECONDS = 3600.0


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


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    timings = recorded_timings()
    items.sort(key=lambda item: -timings.get(item.location[0], 0.0))


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    DURATIONS[report.location[0]] += report.duration


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    run_dir = STATE.get("run_dir")
    if run_dir is not None:
        shutil.rmtree(run_dir, ignore_errors=True)
    if is_controller(session.config) and DURATIONS:
        merged = {**recorded_timings(), **{path: round(seconds, 3) for path, seconds in DURATIONS.items()}}
        TIMINGS.parent.mkdir(parents=True, exist_ok=True)
        TIMINGS.write_text(json.dumps(dict(sorted(merged.items())), indent=2) + "\n", encoding="utf-8")
