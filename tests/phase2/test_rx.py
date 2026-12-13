import json
from datetime import date, timedelta
from pathlib import Path

import pytest
from medbot.cli import app
from medbot.home import MedbotError
from typer.testing import CliRunner

RUNNER = CliRunner()
TODAY = date(2026, 12, 11)
STATUSES = ["sent", "in_progress", "ready", "picked_up"]
FSA = '[fsa]\nplan_year_start = "2026-01-01"\nplan_year_end = "2026-12-31"\n'
CALENDAR: dict[str, list[object]] = {"events": []}
CADENCE = {"service": "dental cleaning", "interval_months": 6, "last_done": "2026-11-01"}


def rx(number: int, status: str, day: date) -> dict[str, str]:
    return {"rx": f"RX-{number:04d}", "drug": f"Examplol {number} mg", "status": status, "date": day.isoformat()}


def recording(path: Path, prescriptions: list[dict[str, str]]) -> Path:
    path.write_text(json.dumps({"pharmacy": "Walgreens #10001", "prescriptions": prescriptions}), encoding="utf-8")
    return path


def status(path: Path) -> tuple[list[str], dict[str, object]]:
    result = RUNNER.invoke(app, ["rx", "status", "--recorded", str(path)])
    assert result.exit_code == 0, result.output
    lines = result.stdout.splitlines()
    return lines[:-1], json.loads(lines[-1])


@pytest.mark.parametrize("state", STATUSES)
def test_fr31_each_status_reads_with_its_date(tmp_path: Path, state: str) -> None:
    item = rx(7, state, TODAY - timedelta(days=3))
    _, summary = status(recording(tmp_path / "rx.json", [item]))
    assert summary["prescriptions"] == [item]


@pytest.mark.parametrize("count", [0, 1, 4])
def test_fr31_status_prints_one_line_per_prescription_then_a_json_line(tmp_path: Path, count: int) -> None:
    items = [rx(n, STATUSES[n % 4], TODAY - timedelta(days=n)) for n in range(count)]
    lines, summary = status(recording(tmp_path / "rx.json", items))
    assert len(lines) == count
    assert not [line for line in lines if line.startswith("{")]
    assert summary["prescriptions"] == items


@pytest.mark.parametrize("state", ["filled", "", "READY FOR PICKUP?"])
def test_fr31_a_status_outside_the_four_stops(tmp_path: Path, state: str) -> None:
    path = recording(tmp_path / "rx.json", [rx(1, state, TODAY)])
    result = RUNNER.invoke(app, ["rx", "status", "--recorded", str(path)])
    assert result.exit_code == 1
    assert not [line for line in result.stdout.splitlines() if line.startswith("{")]


def test_fr31_the_live_backend_is_a_failed_receipt_not_a_crash(tmp_path: Path) -> None:
    result = RUNNER.invoke(app, ["rx", "status"], env={"MEDBOT_HOME": str(tmp_path)})
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout.splitlines()[-1])["result"] == "Failed"


def due_nudges(tmp_path: Path, items: list[dict[str, str]]) -> list[dict[str, object]]:
    (tmp_path / "cal.json").write_text(json.dumps(CALENDAR), encoding="utf-8")
    (tmp_path / "cadences.jsonl").write_text(json.dumps(CADENCE) + "\n", encoding="utf-8")
    args = ["due", "--today", TODAY.isoformat(), "--cadences", str(tmp_path / "cadences.jsonl")]
    args += ["--calendar", str(tmp_path / "cal.json"), "--rx", str(recording(tmp_path / "rx.json", items))]
    result = RUNNER.invoke(app, args)
    assert result.exit_code == 0, result.output
    rows = [json.loads(line) for line in result.stdout.splitlines()]
    return [row for row in rows if row.get("nudge") == "pickup"]


@pytest.mark.parametrize(("days", "nudged"), [(0, 0), (1, 0), (2, 0), (3, 1), (30, 1)])
def test_fr32_a_ready_refill_is_nudged_only_after_ready_nudge_days(tmp_path: Path, days: int, nudged: int) -> None:
    item = rx(3, "ready", TODAY - timedelta(days=days))
    found = due_nudges(tmp_path, [item])
    assert [row["rx"] for row in found] == [item["rx"]] * nudged


@pytest.mark.parametrize("state", ["sent", "in_progress", "picked_up"])
def test_fr32_a_refill_not_waiting_at_the_counter_is_never_nudged(tmp_path: Path, state: str) -> None:
    assert due_nudges(tmp_path, [rx(3, state, TODAY - timedelta(days=20))]) == []


def test_fr32_once_picked_up_the_nudge_is_gone(tmp_path: Path) -> None:
    assert len(due_nudges(tmp_path, [rx(5, "ready", TODAY - timedelta(days=6))])) == 1
    assert due_nudges(tmp_path, [rx(5, "picked_up", TODAY - timedelta(days=1))]) == []


@pytest.mark.parametrize("copies", [2, 3])
def test_fr32_one_ready_refill_yields_one_nudge_in_the_due_list(tmp_path: Path, copies: int) -> None:
    items = [rx(9, "ready", TODAY - timedelta(days=4 + n)) for n in range(copies)]
    assert len(due_nudges(tmp_path, items)) == 1


def run_home(tmp_path: Path, items: list[dict[str, str]]) -> Path:
    home = tmp_path / "home"
    (home / "charges").mkdir(parents=True)
    (home / "mail").mkdir()
    (home / "rx").mkdir()
    (home / "profile.toml").write_text(FSA, encoding="utf-8")
    recording(home / "rx" / "status.json", items)
    return home


def run_report(home: Path) -> list[str]:
    result = RUNNER.invoke(app, ["run", "--today", TODAY.isoformat()], env={"MEDBOT_HOME": str(home)})
    assert result.exit_code == 0, result.output
    return (home / "reports" / "latest.md").read_text(encoding="utf-8").splitlines()


@pytest.mark.parametrize("copies", [1, 2])
def test_fr32_the_report_carries_one_nudge_line_per_ready_refill(tmp_path: Path, copies: int) -> None:
    items = [rx(4, "ready", TODAY - timedelta(days=5 + n)) for n in range(copies)]
    lines = run_report(run_home(tmp_path, [*items, rx(6, "picked_up", TODAY)]))
    assert len([line for line in lines if "RX-0004" in line]) == 1
    assert not [line for line in lines if "RX-0006" in line]


def test_fr32_a_nudge_sends_nothing(tmp_path: Path) -> None:
    home = run_home(tmp_path, [rx(4, "ready", TODAY - timedelta(days=9))])
    run_report(home)
    due_nudges(tmp_path, [rx(4, "ready", TODAY - timedelta(days=9))])
    written = {path.relative_to(home).parts[0] for path in home.rglob("*") if path.is_file()}
    assert written <= {"profile.toml", "rx", "reports", "runs", "ledger.jsonl"}
    assert not (tmp_path / "traces.jsonl").exists()
    assert not list(tmp_path.glob("outbox*"))


@pytest.mark.parametrize(
    "text",
    ["{not json", json.dumps({"prescriptions": [{"rx": "RX-1", "status": "ready", "date": "2026-12-01"}]}), "[]"],
)
def test_fr31_a_malformed_recording_stops(tmp_path: Path, text: str) -> None:
    (tmp_path / "rx.json").write_text(text, encoding="utf-8")
    result = RUNNER.invoke(app, ["rx", "status", "--recorded", str(tmp_path / "rx.json")])
    assert isinstance(result.exception, MedbotError)


@pytest.mark.parametrize(("ready_days", "nudged"), [(1, []), (4, [4])])
def test_fr32_a_ready_read_from_before_a_pickup_does_not_count(
    tmp_path: Path, ready_days: int, nudged: list[int]
) -> None:
    items = [
        rx(9, "ready", TODAY - timedelta(days=20)),
        rx(9, "picked_up", TODAY - timedelta(days=15)),
        rx(9, "sent", TODAY - timedelta(days=8)),
        rx(9, "ready", TODAY - timedelta(days=ready_days)),
    ]
    found = due_nudges(tmp_path, items)
    assert [row["ready_since"] for row in found] == [(TODAY - timedelta(days=d)).isoformat() for d in nudged]
