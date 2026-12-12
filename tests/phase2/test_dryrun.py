import json
from pathlib import Path

import pytest
from medbot.cli import app
from typer.testing import CliRunner


def sender(local: str, domain: str) -> str:
    return local + "@" + domain


CALENDAR = {
    "events": [
        {"id": "ev-1", "summary": "Physical — Example Clinic", "start": {"dateTime": "2026-12-01T09:00:00-08:00"}},
        {"id": "ev-2", "summary": "Team lunch", "start": {"dateTime": "2026-12-02T12:00:00-08:00"}},
    ]
}
TABS: dict[str, list[list[str]]] = {"vaccines": [], "prescriptions": [], "dental records": [], "physicals": []}
SHEET = {"tabs": TABS}
PORTAL = {"portal": "tebra", "inbox": [{"id": "m-1", "from": "Pat Example", "subject": "Hi", "body": "x"}], "sent": []}
CADENCE = {"service": "dental cleaning", "interval_months": 6, "last_done": "2026-05-01"}
MAIL = {
    "id": "w1",
    "date": "2026-12-10",
    "from": sender("donotreply", "rxorder.walgreens.com"),
    "subject": "We received your Rx order.",
    "body": "| *Pickup date and time* Tue, Dec 15, 2026 - 11:00 AM |\n| Rx: XXXXXXX-10001 |",
}


@pytest.fixture
def home(tmp_path: Path) -> Path:
    (tmp_path / "cal.json").write_text(json.dumps(CALENDAR))
    (tmp_path / "sheet.json").write_text(json.dumps(SHEET))
    (tmp_path / "portal.json").write_text(json.dumps(PORTAL))
    (tmp_path / "cadences.jsonl").write_text(json.dumps(CADENCE) + "\n")
    (tmp_path / "mail.jsonl").write_text(json.dumps(MAIL) + "\n")
    return tmp_path


def dry_run(home: Path) -> list[dict[str, object]]:
    args = ["dry-run", "--today", "2026-12-11", "--cadences", str(home / "cadences.jsonl")]
    args += ["--calendar", str(home / "cal.json"), "--sheet", str(home / "sheet.json")]
    args += ["--mail", str(home / "mail.jsonl"), "--recorded", str(home / "portal.json")]
    args += ["--outbox", str(home / "outbox.jsonl"), "--trace", str(home / "traces.jsonl")]
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0, result.output
    return [json.loads(line) for line in result.stdout.splitlines()]


@pytest.mark.parametrize(
    "expected",
    [
        {"would": "book", "service": "dental cleaning", "next_due": "2026-11-01"},
        {"would": "add_history", "kind": "physical", "date": "2026-12-01", "provider": "Example Clinic"},
        {"would": "sync", "portal": "tebra", "message_id": "m-1"},
        {
            "pharmacy": "Walgreens #10001",
            "status": "ordered",
            "pickup_at": "2026-12-15T11:00",
            "last_refill": False,
            "source": "w1",
        },
    ],
)
def test_dry_run_plans_each_step(home: Path, expected: dict[str, object]) -> None:
    assert expected in dry_run(home)


def test_dry_run_writes_nothing(home: Path) -> None:
    before = {path.name: path.read_bytes() for path in home.iterdir()}
    dry_run(home)
    assert {path.name: path.read_bytes() for path in home.iterdir()} == before


def test_dry_run_skips_history_already_in_the_sheet(home: Path) -> None:
    sheet = {**TABS, "physicals": [["r1", "physical", "Physical", "2026-12-01"]]}
    (home / "sheet.json").write_text(json.dumps({"tabs": sheet}))
    assert not [plan for plan in dry_run(home) if plan.get("would") == "add_history"]


def test_fr17_dry_run_uses_the_home_and_reports_the_live_portal_blocked(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (home / "profile.toml").write_text("[fsa]\nplan_year_start = 2026-01-01\nplan_year_end = 2026-12-31\n")
    (home / "mail").mkdir()
    (home / "mail" / "messages.jsonl").write_text(json.dumps(MAIL) + "\n")
    monkeypatch.setenv("MEDBOT_HOME", str(home))
    args = [
        "dry-run",
        "--today",
        "2026-12-11",
        "--calendar",
        str(home / "cal.json"),
        "--sheet",
        str(home / "sheet.json"),
    ]
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0, result.output
    plans = [json.loads(line) for line in result.stdout.splitlines()]
    sync = [plan for plan in plans if plan.get("would") == "sync"]
    assert sync and sync[0]["portal"] == "tebra" and "portal session" in str(sync[0]["blocked"])
    assert {"would": "book", "service": "dental cleaning", "next_due": "2026-11-01"} in plans
    assert any(plan.get("source") == "w1" for plan in plans)
