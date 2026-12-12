import json
from datetime import date
from pathlib import Path

import pytest
from medbot.cli import app
from medbot.gcalendar import Event
from medbot.history import Record, apply_record, suggestion
from medbot.sheet import RecordedSheet
from typer.testing import CliRunner

EMPTY: dict[str, dict[str, list[list[str]]]] = {
    "tabs": {"vaccines": [], "prescriptions": [], "dental records": [], "physicals": []}
}
TABS = {
    "vaccine": "vaccines",
    "prescription": "prescriptions",
    "dental": "dental records",
    "physical": "physicals",
}
TODAY = date(2026, 12, 11)


def make_sheet(tmp_path: Path) -> Path:
    path = tmp_path / "sheet.json"
    path.write_text(json.dumps(EMPTY), encoding="utf-8")
    return path


def make_records(tmp_path: Path, kind: str) -> Path:
    path = tmp_path / f"{kind}.jsonl"
    path.write_text(json.dumps({"kind": kind, "name": "sample item", "date": "2026-10-15"}) + "\n", encoding="utf-8")
    return path


def event(summary: str, start: str, status: str = "confirmed") -> Event:
    return Event("ev-1", summary, start, status, None, None)


def run(*args: str) -> list[str]:
    result = CliRunner().invoke(app, list(args))
    assert result.exit_code == 0, result.output
    return result.output.splitlines()


def test_add_twice_writes_one_row_and_traces_both(tmp_path: Path) -> None:
    sheet, trace = make_sheet(tmp_path), tmp_path / "traces.jsonl"
    records = make_records(tmp_path, "vaccine")
    args = ("history", "add", str(records), "--sheet", str(sheet), "--trace", str(trace))
    first, second = run(*args), run(*args)
    rows = run("history", "show", "--sheet", str(sheet), "--tab", "vaccines")
    lines = [json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines()]
    assert first[0].startswith('{"result": "Applied"')
    assert second[0].startswith('{"result": "AlreadyApplied"')
    assert len(rows) == 1
    assert [line["result"] for line in lines] == ["Applied", "AlreadyApplied"]
    assert lines[0]["id"] == lines[1]["id"]
    assert lines[0]["record_id"] == lines[1]["record_id"]


@pytest.mark.parametrize(("kind", "tab"), list(TABS.items()))
def test_record_lands_in_its_own_tab_only(tmp_path: Path, kind: str, tab: str) -> None:
    sheet = make_sheet(tmp_path)
    run("history", "add", str(make_records(tmp_path, kind)), "--sheet", str(sheet), "--trace", str(tmp_path / "t"))
    counts = {name: len(run("history", "show", "--sheet", str(sheet), "--tab", name)) for name in TABS.values()}
    assert counts == {name: int(name == tab) for name in TABS.values()}


def test_apply_record_reports_already_applied(tmp_path: Path) -> None:
    store = RecordedSheet(make_sheet(tmp_path))
    record = Record("physical", "annual physical", "2025-12-20")
    assert [apply_record(store, record), apply_record(store, record)] == ["Applied", "AlreadyApplied"]


def test_add_without_token_needs_david(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    (home / "secrets").mkdir(parents=True)
    (home / "profile.toml").write_text("", encoding="utf-8")
    monkeypatch.setenv("MEDBOT_HOME", str(home))
    result = CliRunner().invoke(app, ["history", "add", str(make_records(tmp_path, "vaccine"))])
    assert result.exit_code != 0
    assert "NEEDS DAVID: Google login" in str(result.exception)


def test_live_failure_prints_failed_and_never_the_token(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    (home / "secrets").mkdir(parents=True)
    (home / "profile.toml").write_text("", encoding="utf-8")
    (home / "secrets" / "google_token").write_text("ya29.CANARY", encoding="utf-8")
    monkeypatch.setenv("MEDBOT_HOME", str(home))
    trace = tmp_path / "traces.jsonl"
    result = CliRunner().invoke(app, ["history", "add", str(make_records(tmp_path, "vaccine")), "--trace", str(trace)])
    assert result.output.startswith('{"result": "Failed"')
    assert "CANARY" not in result.output
    assert not trace.exists()


def test_fr11_an_unset_sheet_id_names_the_setting_and_where_it_goes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    (home / "secrets").mkdir(parents=True)
    (home / "profile.toml").write_text("", encoding="utf-8")
    (home / "secrets" / "google_token").write_text("ya29.CANARY", encoding="utf-8")
    monkeypatch.setenv("MEDBOT_HOME", str(home))
    monkeypatch.setattr("medbot.home.USER_CONFIG", tmp_path / "no-user-config.toml")
    added = CliRunner().invoke(
        app, ["history", "add", str(make_records(tmp_path, "vaccine")), "--trace", str(tmp_path / "t")]
    )
    assert "NEEDS DAVID: history sheet: set history_sheet_id in" in added.output
    assert "CANARY" not in added.output
    shown = CliRunner().invoke(app, ["history", "show", "--tab", "vaccines"])
    assert shown.exit_code != 0
    assert "NEEDS DAVID: history sheet" in str(shown.exception)


@pytest.mark.parametrize(
    ("summary", "start", "status", "expected"),
    [
        ("Physical — Example Clinic Fremont", "2026-12-08T08:25:00-08:00", "confirmed", "physical"),
        ("Vaccination — Example Clinic", "2026-12-01T08:25:00-08:00", "confirmed", "vaccine"),
        ("Dental cleaning — Bright Smile Dental", "2026-12-01T09:00:00-08:00", "confirmed", "dental"),
        ("Physical — Example Clinic Fremont", "2026-12-18T08:25:00-08:00", "confirmed", None),
        ("Physical — Example Clinic Fremont", "2026-12-08T08:25:00-08:00", "tentative", None),
        ("Immigration Biometrics Appointment", "2026-12-08T08:45:00-08:00", "confirmed", None),
        ("Showroom appointment", "2026-11-28T13:00:00-08:00", "confirmed", None),
    ],
)
def test_suggestion_only_for_past_confirmed_medical_events(
    summary: str, start: str, status: str, expected: str | None
) -> None:
    found = suggestion(event(summary, start, status), TODAY)
    assert (found.kind if found else None) == expected


def test_suggest_prints_one_line_for_the_past_physical(tmp_path: Path) -> None:
    calendar = tmp_path / "cal.json"
    events = [
        {
            "id": "ev-2",
            "summary": "Physical — Example Clinic Fremont",
            "start": {"dateTime": "2026-12-08T08:25:00-08:00"},
        },
        {"id": "ev-4", "summary": "Showroom appointment", "start": {"dateTime": "2026-11-28T13:00:00-08:00"}},
    ]
    calendar.write_text(json.dumps({"events": events}), encoding="utf-8")
    out = run("history", "suggest", "--calendar", str(calendar), "--today", "2026-12-11")
    assert out == ['{"kind": "physical", "date": "2026-12-08", "provider": "Example Clinic Fremont", "source": "ev-2"}']
