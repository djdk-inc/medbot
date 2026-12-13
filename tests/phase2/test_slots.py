from dataclasses import dataclass
from pathlib import Path

from tests.support.medcli import Ran, event, medbot, read_jsonl, snapshot, write_json

SERVICE = "dental cleaning"
PROVIDER = "Bright Smile Dental"
FREE = "2026-12-18T09:00"
BUSY = "2026-12-18T10:00"
TOUCHING = "2026-12-18T11:30"
FREED_BY_CANCEL = "2026-12-20T09:00"
OTHER_PROVIDER_ONLY = "2026-12-18T13:00"
OTHER_SERVICE_ONLY = "2026-12-18T14:00"
OUT_OF_RANGE = "2026-12-30T09:00"
NOT_A_SLOT = "2026-12-18T09:30"


def slot(start: str, end: str, provider: str = PROVIDER, service: str = SERVICE) -> dict[str, str]:
    return {"provider": provider, "service": service, "start": start, "end": end}


SLOTS = [
    slot(FREE, "2026-12-18T10:00"),
    slot(BUSY, "2026-12-18T11:00"),
    slot(TOUCHING, "2026-12-18T12:30"),
    slot(FREED_BY_CANCEL, "2026-12-20T10:00"),
    slot(OTHER_PROVIDER_ONLY, "2026-12-18T14:00", provider="Harbor Ortho"),
    slot(OTHER_SERVICE_ONLY, "2026-12-18T15:00", service="fillings"),
    slot(OUT_OF_RANGE, "2026-12-30T10:00"),
]
EVENTS = [
    event("ev-busy", "Team meeting", "2026-12-18T10:30", "2026-12-18T11:30"),
    event("ev-gone", "Cancelled lunch", "2026-12-20T09:15", "2026-12-20T09:45", status="cancelled"),
]


@dataclass(frozen=True)
class Paths:
    slots: Path
    calendar: Path
    outbox: Path
    trace: Path
    portal: Path


def paths(root: Path) -> Paths:
    return Paths(
        slots=write_json(root / "slots.json", {"slots": SLOTS}),
        calendar=write_json(root / "cal.json", {"events": EVENTS}),
        outbox=root / "outbox.jsonl",
        trace=root / "traces.jsonl",
        portal=write_json(root / "tebra.json", {"portal": "tebra", "inbox": [], "sent": []}),
    )


def book(p: Paths, at: str) -> Ran:
    return medbot(
        "book",
        "--service",
        SERVICE,
        "--provider",
        PROVIDER,
        "--at",
        at,
        "--portal",
        "tebra",
        "--slots",
        p.slots,
        "--calendar",
        p.calendar,
        "--outbox",
        p.outbox,
        "--trace",
        p.trace,
    )


def reschedule(p: Paths, at: str) -> Ran:
    return medbot(
        "reschedule",
        "--service",
        SERVICE,
        "--at",
        at,
        "--portal",
        "tebra",
        "--slots",
        p.slots,
        "--calendar",
        p.calendar,
        "--outbox",
        p.outbox,
        "--trace",
        p.trace,
    )


def sent(p: Paths) -> list[dict[str, object]]:
    ran = medbot("portal", "sent", "tebra", "--recorded", p.portal)
    assert ran.code == 0, ran.stderr
    return ran.rows


def test_fr28_slots_lists_the_providers_open_slots_minus_calendar_overlaps(tmp_path: Path) -> None:
    p = paths(tmp_path)
    ran = medbot(
        "slots",
        "--service",
        SERVICE,
        "--provider",
        PROVIDER,
        "--from",
        "2026-12-15",
        "--to",
        "2026-12-21",
        "--slots",
        p.slots,
        "--calendar",
        p.calendar,
    )
    assert ran.code == 0, ran.stderr
    assert sorted(str(row["at"]) for row in ran.rows) == [FREE, TOUCHING, FREED_BY_CANCEL]


REFUSED = [BUSY, NOT_A_SLOT, OTHER_PROVIDER_ONLY, OTHER_SERVICE_ONLY]


def test_fr28_book_refuses_a_time_outside_the_offered_slots_and_changes_nothing(tmp_path: Path) -> None:
    for index, at in enumerate(REFUSED):
        p = paths(tmp_path / str(index))
        before = snapshot(p.calendar, p.outbox, p.trace, p.portal)
        ran = book(p, at)
        assert ran.code == 1, (at, ran.rows)
        assert at in ran.stderr, (at, ran.stderr)
        assert [row for row in ran.rows if row.get("result") in ("Applied", "AlreadyApplied")] == [], at
        assert snapshot(p.calendar, p.outbox, p.trace, p.portal) == before, at


def test_fr28_reschedule_refuses_a_time_outside_the_offered_slots_and_changes_nothing(tmp_path: Path) -> None:
    for index, at in enumerate(REFUSED):
        p = paths(tmp_path / str(index))
        assert book(p, FREE).code == 0
        before = snapshot(p.calendar, p.outbox, p.trace, p.portal)
        ran = reschedule(p, at)
        assert ran.code == 1, (at, ran.rows)
        assert at in ran.stderr, (at, ran.stderr)
        assert snapshot(p.calendar, p.outbox, p.trace, p.portal) == before, at


def test_fr28_a_booking_from_an_offered_slot_is_a_draft_until_portal_approve(tmp_path: Path) -> None:
    p = paths(tmp_path)
    ran = book(p, FREE)
    assert ran.code == 0, ran.stderr
    [receipt] = ran.rows
    assert receipt["result"] == "Applied"
    assert [(d["id"], d["at"]) for d in read_jsonl(p.outbox)] == [(receipt["draft_id"], FREE)]
    assert sent(p) == []
    moved = reschedule(p, TOUCHING)
    assert moved.code == 0, moved.stderr
    assert sent(p) == []
    approved = medbot(
        "portal", "approve", str(receipt["draft_id"]), "--outbox", p.outbox, "--recorded", p.portal, "--trace", p.trace
    )
    assert approved.code == 0, approved.stderr
    assert [row["id"] for row in sent(p)] == [receipt["draft_id"]]


def test_fr28_a_booked_hold_blocks_its_slot_for_every_service(tmp_path: Path) -> None:
    p = paths(tmp_path)
    same_time = slot(FREE, "2026-12-18T10:00", service="dental exam")
    write_json(p.slots, {"slots": [*SLOTS, same_time]})
    assert book(p, FREE).code == 0
    listed = medbot(
        "slots",
        "--service",
        SERVICE,
        "--provider",
        PROVIDER,
        "--from",
        "2026-12-15",
        "--to",
        "2026-12-21",
        "--slots",
        p.slots,
        "--calendar",
        p.calendar,
    )
    assert listed.code == 0, listed.stderr
    assert FREE not in [row["at"] for row in listed.rows]
    before = snapshot(p.calendar, p.outbox, p.trace)
    other = medbot(
        "book",
        "--service",
        "dental exam",
        "--provider",
        PROVIDER,
        "--at",
        FREE,
        "--portal",
        "tebra",
        "--slots",
        p.slots,
        "--calendar",
        p.calendar,
        "--outbox",
        p.outbox,
        "--trace",
        p.trace,
    )
    assert other.code == 1, other.rows
    assert snapshot(p.calendar, p.outbox, p.trace) == before


def test_fr28_a_malformed_date_or_time_is_refused_not_a_traceback(tmp_path: Path) -> None:
    p = paths(tmp_path)
    cases = [
        (
            "slots",
            "--service",
            SERVICE,
            "--provider",
            PROVIDER,
            "--from",
            "notadate",
            "--to",
            "2026-12-21",
            "--slots",
            p.slots,
            "--calendar",
            p.calendar,
        ),
        (
            "slots",
            "--service",
            SERVICE,
            "--provider",
            PROVIDER,
            "--from",
            "2026-12-15",
            "--to",
            "12/21/2026",
            "--slots",
            p.slots,
            "--calendar",
            p.calendar,
        ),
        (
            "book",
            "--service",
            SERVICE,
            "--provider",
            PROVIDER,
            "--at",
            "tomorrow",
            "--portal",
            "tebra",
            "--slots",
            p.slots,
            "--calendar",
            p.calendar,
            "--outbox",
            p.outbox,
            "--trace",
            p.trace,
        ),
        (
            "visit",
            "sync",
            "--today",
            "12/12/2026",
            "--cadences",
            write_json(tmp_path / "c.jsonl", {}),
            "--calendar",
            p.calendar,
            "--trace",
            p.trace,
        ),
        ("history", "sync", "--today", "bad", "--calendar", p.calendar, "--trace", p.trace),
    ]
    for args in cases:
        ran = medbot(*args)
        assert ran.code == 1, args
        assert "Traceback" not in ran.stderr, (args, ran.stderr)
