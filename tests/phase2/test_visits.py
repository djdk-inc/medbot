from dataclasses import dataclass
from pathlib import Path

from tests.support.medcli import (
    Ran,
    empty_sheet,
    event,
    medbot,
    read_jsonl,
    sheet_tabs,
    snapshot,
    write_json,
    write_jsonl,
)

TODAY = "2026-12-12"
SERVICE = "dental cleaning"
PROVIDER = "Bright Smile Dental"
SUMMARY = f"Dental cleaning — {PROVIDER}"
CADENCE_LAST_DONE = "2025-05-01"
REVOCATIONS = {"visit_revoked", "history_row_revoked", "due_revoked"}


@dataclass(frozen=True)
class Home:
    cadences: Path
    calendar: Path
    sheet: Path
    trace: Path
    outbox: Path


def home(root: Path, events: list[dict[str, object]], interval: int = 6) -> Home:
    root.mkdir(parents=True, exist_ok=True)
    cadence = {"service": SERVICE, "interval_months": interval, "last_done": CADENCE_LAST_DONE}
    return Home(
        cadences=write_jsonl(root / "cadences.jsonl", [cadence]),
        calendar=write_json(root / "cal.json", {"events": events}),
        sheet=empty_sheet(root / "sheet.json"),
        trace=root / "traces.jsonl",
        outbox=root / "outbox.jsonl",
    )


def sync(h: Home) -> Ran:
    return medbot(
        "visit",
        "sync",
        "--today",
        TODAY,
        "--cadences",
        h.cadences,
        "--calendar",
        h.calendar,
        "--sheet",
        h.sheet,
        "--trace",
        h.trace,
    )


def undo(h: Home, event_id: str) -> Ran:
    return medbot(
        "visit",
        "undo",
        event_id,
        "--today",
        TODAY,
        "--cadences",
        h.cadences,
        "--calendar",
        h.calendar,
        "--sheet",
        h.sheet,
        "--trace",
        h.trace,
        "--outbox",
        h.outbox,
        "--portal",
        "tebra",
    )


def next_due(h: Home) -> list[str]:
    ran = medbot("next-due", h.cadences, "--calendar", h.calendar, "--today", TODAY, "--trace", h.trace)
    assert ran.code == 0, ran.stderr
    return ran.lines


def due_services(h: Home) -> list[str]:
    ran = medbot("due", "--today", TODAY, "--cadences", h.cadences, "--calendar", h.calendar, "--trace", h.trace)
    assert ran.code == 0, ran.stderr
    return [str(row["service"]) for row in ran.rows]


def applied_kinds(rows: list[dict[str, object]]) -> set[str]:
    return {str(row["kind"]) for row in rows if row.get("result") == "Applied"}


PAST = [
    ("2026-12-01T09:00", "2026-12-01T10:00", 6, "2027-06-01"),
    ("2026-08-31T09:00", "2026-08-31T10:00", 6, "2027-02-28"),
    ("2026-12-11T23:00", "2026-12-11T23:30", 12, "2027-12-11"),
    ("2026-01-31T14:00", "2026-01-31T15:00", 1, "2026-02-28"),
]


def test_fr27_an_appointment_whose_end_has_passed_counts_as_done_and_moves_next_due(tmp_path: Path) -> None:
    for index, (start, end, interval, expected) in enumerate(PAST):
        h = home(tmp_path / str(index), [event("ev-1", SUMMARY, start, end)], interval)
        ran = sync(h)
        assert ran.code == 0, ran.stderr
        done = [row for row in ran.rows if row.get("event_id") == "ev-1"]
        assert [row["result"] for row in done] == ["Applied"], (start, ran.rows)
        assert done[0]["next_due"] == expected, (start, done)
        assert next_due(h) == [expected], start
        assert "visit_done" in applied_kinds(read_jsonl(h.trace)), start


NOT_ENDED = [
    ("2026-12-12T08:00", "2026-12-12T09:00"),
    ("2026-12-11T23:00", "2026-12-12T01:00"),
    ("2026-12-13T09:00", "2026-12-13T10:00"),
    ("2027-03-01T09:00", "2027-03-01T10:00"),
]


def test_fr27_an_appointment_that_has_not_ended_before_today_does_not_count(tmp_path: Path) -> None:
    for index, (start, end) in enumerate(NOT_ENDED):
        h = home(tmp_path / str(index), [event("ev-1", SUMMARY, start, end)])
        ran = sync(h)
        assert ran.code == 0, ran.stderr
        assert [row for row in ran.rows if row.get("result") == "Applied"] == [], (start, ran.rows)
        assert "visit_done" not in applied_kinds(read_jsonl(h.trace)), start
        assert next_due(h) == ["2025-11-01"], start
        assert all(rows == [] for rows in sheet_tabs(h.sheet).values()), start


def test_fr27_undo_revokes_everything_derived_and_queues_a_booking_draft(tmp_path: Path) -> None:
    h = home(tmp_path, [event("ev-1", SUMMARY, "2026-12-01T09:00", "2026-12-01T10:00")])
    assert sync(h).code == 0
    assert len(sheet_tabs(h.sheet)["dental records"]) == 1
    assert due_services(h) == []
    before = len(read_jsonl(h.trace))
    ran = undo(h, "ev-1")
    assert ran.code == 0, ran.stderr
    revoked = [row for row in read_jsonl(h.trace)[before:] if row.get("result") == "Applied"]
    assert {str(row["kind"]) for row in revoked} >= REVOCATIONS
    assert all(row.get("event_id") == "ev-1" for row in revoked if row["kind"] in REVOCATIONS)
    assert sheet_tabs(h.sheet)["dental records"] == []
    assert next_due(h) == ["2025-11-01"]
    assert due_services(h) == [SERVICE]
    drafts = read_jsonl(h.outbox)
    assert [(d["kind"], d["service"], d["provider"], d["portal"]) for d in drafts] == [
        ("book", SERVICE, PROVIDER, "tebra")
    ]


def test_fr27_rerunning_sync_adds_nothing(tmp_path: Path) -> None:
    h = home(tmp_path, [event("ev-1", SUMMARY, "2026-12-01T09:00", "2026-12-01T10:00")])
    assert sync(h).code == 0
    before = snapshot(h.sheet, h.outbox, h.calendar)
    traced = len(read_jsonl(h.trace))
    ran = sync(h)
    assert ran.code == 0, ran.stderr
    assert [row["result"] for row in ran.rows if "result" in row] == ["AlreadyApplied"]
    assert snapshot(h.sheet, h.outbox, h.calendar) == before
    assert applied_kinds(read_jsonl(h.trace)[traced:]) == set()


def test_fr27_rerunning_undo_adds_nothing_and_a_revoked_visit_stays_revoked(tmp_path: Path) -> None:
    h = home(tmp_path, [event("ev-1", SUMMARY, "2026-12-01T09:00", "2026-12-01T10:00")])
    assert sync(h).code == 0
    assert undo(h, "ev-1").code == 0
    before = snapshot(h.sheet, h.outbox, h.calendar)
    traced = len(read_jsonl(h.trace))
    again = undo(h, "ev-1")
    assert again.code == 0, again.stderr
    assert {row["result"] for row in again.rows if "result" in row} == {"AlreadyApplied"}
    resynced = sync(h)
    assert resynced.code == 0, resynced.stderr
    assert [row for row in resynced.rows if row.get("result") == "Applied"] == []
    assert snapshot(h.sheet, h.outbox, h.calendar) == before
    assert applied_kinds(read_jsonl(h.trace)[traced:]) == set()
    assert due_services(h) == [SERVICE]


def test_fr27_a_hold_missing_its_service_does_not_stop_the_sync(tmp_path: Path) -> None:
    stray: dict[str, object] = {
        "id": "hold-x",
        "summary": "HOLD",
        "start": {"dateTime": "2026-11-01T09:00"},
        "status": "tentative",
        "extendedProperties": {"private": {"medbot": "hold"}},
    }
    h = home(tmp_path, [stray, event("ev-1", SUMMARY, "2026-12-01T09:00", "2026-12-01T10:00")])
    ran = sync(h)
    assert ran.code == 0, ran.stderr
    assert [row["event_id"] for row in ran.rows if row.get("result") == "Applied"] == ["ev-1"]
