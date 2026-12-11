import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from medbot import cadence, gcalendar
from medbot.home import MedbotError

HOLD = {"medbot": "hold", "service": "dental cleaning", "provider": "Bright Smile Dental"}


def event(
    event_id: str, summary: str, start: str, status: str = "confirmed", private: dict[str, str] | None = None
) -> gcalendar.Event:
    raw: dict[str, Any] = {"id": event_id, "summary": summary, "start": {"dateTime": start}, "status": status}
    if private:
        raw["extendedProperties"] = {"private": private}
    return gcalendar.parse_event(raw)


DENTAL = cadence.Cadence("dental cleaning", 3, date(2026, 9, 1))
PHYSICAL = cadence.Cadence("physical", 12, date(2025, 12, 20))
TODAY = date(2026, 12, 11)


@pytest.mark.parametrize(
    ("start", "months", "expected"),
    [
        (date(2026, 9, 1), 3, date(2026, 12, 1)),
        (date(2026, 8, 31), 6, date(2027, 2, 28)),
        (date(2023, 8, 31), 6, date(2024, 2, 29)),
        (date(2026, 11, 30), 3, date(2027, 2, 28)),
        (date(2026, 1, 15), 24, date(2028, 1, 15)),
    ],
)
def test_add_months_clamps_to_month_end(start: date, months: int, expected: date) -> None:
    assert cadence.add_months(start, months) == expected


@pytest.mark.parametrize(
    ("today", "listed"),
    [(date(2026, 11, 20), True), (date(2026, 11, 19), False)],
)
def test_the_window_includes_day_thirty_and_excludes_day_thirty_one(today: date, listed: bool) -> None:
    assert bool(cadence.due_list([PHYSICAL], [], today)) is listed


def test_an_overdue_follow_up_is_listed() -> None:
    assert cadence.due_list([DENTAL], [], TODAY) == [cadence.Due("dental cleaning", date(2026, 12, 1))]


@pytest.mark.parametrize(
    "events",
    [
        [event("h", "HOLD: dental cleaning", "2026-12-18T09:00:00-08:00", "tentative", HOLD)],
        [event("e", "Dental cleaning — Bright Smile Dental", "2026-12-18T09:00:00-08:00")],
        [event("t", "Dental cleaning", "2026-12-11T09:00:00-08:00")],
    ],
)
def test_a_hold_or_event_on_or_after_today_suppresses_the_follow_up(events: list[gcalendar.Event]) -> None:
    assert cadence.due_list([DENTAL], events, TODAY) == []


def test_a_past_hold_does_not_suppress_the_follow_up() -> None:
    past = [event("h", "HOLD: dental cleaning", "2026-11-01T09:00:00-08:00", "tentative", HOLD)]
    assert [item.service for item in cadence.due_list([DENTAL], past, TODAY)] == ["dental cleaning"]


def test_a_non_medical_event_matches_no_follow_up() -> None:
    other = [event("b", "Immigration Biometrics Appointment", "2026-12-18T08:45:00-08:00")]
    assert [item.service for item in cadence.due_list([DENTAL], other, TODAY)] == ["dental cleaning"]


def test_a_past_confirmed_event_counts_as_last_done() -> None:
    past = [event("p", "Physical — Example Clinic Fremont", "2026-12-08T08:25:00-08:00")]
    assert cadence.next_due(PHYSICAL, past, TODAY) == date(2027, 12, 8)


def test_a_past_hold_never_counts_as_last_done() -> None:
    past = [event("h", "HOLD: dental cleaning", "2026-11-01T09:00:00-08:00", "tentative", HOLD)]
    assert cadence.next_due(DENTAL, past, TODAY) == date(2026, 12, 1)


def test_an_earlier_event_does_not_move_last_done_back() -> None:
    old = [event("o", "Dental cleaning", "2026-01-01T09:00:00-08:00")]
    assert cadence.next_due(DENTAL, old, TODAY) == date(2026, 12, 1)


@pytest.mark.parametrize("missing", ["service", "interval_months", "last_done"])
def test_a_cadence_missing_a_field_is_rejected_naming_it(missing: str) -> None:
    raw: dict[str, Any] = {"service": "dental cleaning", "interval_months": 3, "last_done": "2026-09-01"}
    del raw[missing]
    with pytest.raises(MedbotError, match=missing):
        cadence.parse_cadence(raw)


@pytest.mark.parametrize(("field", "value"), [("interval_months", 0), ("interval_months", "3"), ("last_done", "soon")])
def test_a_malformed_cadence_field_is_rejected_naming_it(field: str, value: object) -> None:
    raw: dict[str, Any] = {"service": "dental cleaning", "interval_months": 3, "last_done": "2026-09-01"}
    raw[field] = value
    with pytest.raises(MedbotError, match=field):
        cadence.parse_cadence(raw)


def test_load_cadences_reads_each_line(tmp_path: Path) -> None:
    path = tmp_path / "c.jsonl"
    path.write_text(json.dumps({"service": "physical", "interval_months": 12, "last_done": "2025-12-20"}) + "\n")
    assert cadence.load_cadences(path) == [PHYSICAL]


def test_load_cadences_rejects_a_missing_file(tmp_path: Path) -> None:
    with pytest.raises(MedbotError, match="does not exist"):
        cadence.load_cadences(tmp_path / "none.jsonl")
