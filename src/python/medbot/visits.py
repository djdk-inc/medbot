from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Annotated, Any

import typer

from medbot import cadence, gcalendar, history
from medbot.effects import append_jsonl, applied_ids, effect_id, emit, read_jsonl
from medbot.gcalendar import Event, open_calendar
from medbot.historysync import sync_record_id
from medbot.home import MedbotError
from medbot.outbox import Draft, queue
from medbot.sheet import SheetStore, open_sheet


@dataclass(frozen=True)
class Visit:
    event: Event
    service: str
    provider: str

    @property
    def kind(self) -> str | None:
        words = self.service.split()
        word = "".join(ch for ch in words[0].lower() if ch.isalnum()) if words else ""
        return history.KIND_WORDS.get(word)

    @property
    def done(self) -> str:
        return self.event.start[:10]


def provider_of(event: Event) -> str:
    _, separator, tail = event.summary.partition(history.DASH)
    if separator:
        return tail.strip()
    return event.hold_provider or ""


def write_row(store: SheetStore, record: history.Record, record_id: str) -> str:
    if any(row and row[0] == record_id for row in store.rows(record.tab)):
        return "AlreadyApplied"
    store.append(record.tab, [record_id, record.kind, record.name, record.date])
    return "Applied"


def trace_row(row_id: str, kind: str, event_id: str, result: str, **fields: str) -> dict[str, Any]:
    return {"id": row_id, "kind": kind, "event_id": event_id, **fields, "result": result}


def settle(trace: Path, row_id: str, kind: str, event_id: str, **fields: str) -> str:
    result = "AlreadyApplied" if row_id in applied_ids(trace) else "Applied"
    append_jsonl(trace, [trace_row(row_id, kind, event_id, result)])
    return result


def sync_visit(
    visit: Visit, item: cadence.Cadence, events: list[Event], today: date, store: SheetStore, trace: Path
) -> dict[str, Any]:
    event = visit.event
    revoked = cadence.revoked_ids(trace)
    others = [other for other in events if other.id != event.id]
    previous = cadence.next_due(item, others, today, revoked)
    following = cadence.add_months(date.fromisoformat(visit.done), item.interval_months)
    results = [
        settle(trace, effect_id("visit_done", event.id), "visit_done", event.id, service=visit.service, done=visit.done)
    ]
    results.append(
        settle(
            trace,
            effect_id("due_moved", event.id),
            "due_moved",
            event.id,
            service=visit.service,
            from_due=previous.isoformat(),
            to_due=following.isoformat(),
        )
    )
    kind = visit.kind
    if kind is not None:
        record = history.Record(kind, visit.provider, visit.done)
        record_id = sync_record_id(record)
        row_id = effect_id("visit_history_row", event.id)
        outcome = "AlreadyApplied" if row_id in applied_ids(trace) else write_row(store, record, record_id)
        append_jsonl(
            trace,
            [trace_row(row_id, "history_row", event.id, outcome, tab=record.tab, record_id=record_id)],
        )
        results.append(outcome)
    result = "Applied" if "Applied" in results else "AlreadyApplied"
    return {
        "result": result,
        "event_id": event.id,
        "service": visit.service,
        "done": visit.done,
        "next_due": following.isoformat(),
    }


def find_visit(events: list[Event], cadences: list[cadence.Cadence], event_id: str) -> Visit:
    for event in events:
        if event.id == event_id:
            service = next((c.service for c in cadences if gcalendar.matches(event, c.service)), "")
            label = event.summary.partition(history.DASH)[0].strip().lower()
            return Visit(event, service or label, provider_of(event))
    raise MedbotError(f"no calendar event {event_id}; nothing was changed")


def register(app: typer.Typer) -> None:
    group = typer.Typer(help="Visits that happened or did not.", no_args_is_help=True)

    @group.command("sync")
    def sync(
        today: Annotated[str, typer.Option("--today")],
        cadences: Annotated[Path, typer.Option("--cadences")],
        calendar: Annotated[Path | None, typer.Option("--calendar")] = None,
        sheet: Annotated[Path | None, typer.Option("--sheet")] = None,
        trace: Annotated[Path, typer.Option("--trace")] = Path("traces.jsonl"),
    ) -> None:
        as_of = date.fromisoformat(today)
        loaded = cadence.load_cadences(cadences)
        events = open_calendar(calendar).events()
        store = open_sheet(sheet)
        revoked = cadence.revoked_ids(trace)
        for item in loaded:
            for event in sorted(cadence.completed(item, events, as_of, revoked), key=lambda e: e.start):
                visit = Visit(event, item.service, provider_of(event))
                emit(sync_visit(visit, item, events, as_of, store, trace))

    @group.command("undo")
    def undo(
        event_id: str,
        today: Annotated[str, typer.Option("--today")],
        cadences: Annotated[Path, typer.Option("--cadences")],
        outbox: Annotated[Path, typer.Option("--outbox")],
        portal: Annotated[str, typer.Option("--portal")],
        calendar: Annotated[Path | None, typer.Option("--calendar")] = None,
        sheet: Annotated[Path | None, typer.Option("--sheet")] = None,
        trace: Annotated[Path, typer.Option("--trace")] = Path("traces.jsonl"),
    ) -> None:
        date.fromisoformat(today)
        visit = find_visit(open_calendar(calendar).events(), cadence.load_cadences(cadences), event_id)
        traced = [
            row for row in read_jsonl(trace) if row.get("event_id") == event_id and row.get("result") == "Applied"
        ]

        def receipt(kind: str, result: str) -> None:
            emit({"result": result, "kind": kind, "event_id": event_id})

        first = effect_id("visit_revoked", event_id) not in applied_ids(trace)
        for source, revoke in (("history_row", "history_row_revoked"), ("due_moved", "due_revoked")):
            rows = [row for row in traced if row["kind"] == source]
            if not rows:
                continue
            if source == "history_row" and first:
                store = open_sheet(sheet)
                for row in rows:
                    store.remove(str(row["tab"]), str(row["record_id"]))
            row_id = effect_id(revoke, event_id)
            result = "AlreadyApplied" if row_id in applied_ids(trace) else "Applied"
            append_jsonl(trace, [trace_row(row_id, revoke, event_id, result)])
            receipt(revoke, result)
        row_id = effect_id("visit_revoked", event_id)
        result = "Applied" if first else "AlreadyApplied"
        append_jsonl(trace, [trace_row(row_id, "visit_revoked", event_id, result, service=visit.service)])
        receipt("visit_revoked", result)
        draft_id = effect_id("booking_draft_queued", event_id)
        text = (
            f"Request to book {visit.service} with {visit.provider}: the visit on {visit.done} did not happen "
            "and needs a new time. Nothing is sent until approved."
        )
        queued = queue(outbox, Draft(draft_id, "book", portal, visit.provider, visit.service, "", text))
        draft_result = "Applied" if queued else "AlreadyApplied"
        append_jsonl(trace, [trace_row(draft_id, "booking_draft_queued", event_id, draft_result, draft_id=draft_id)])
        receipt("booking_draft_queued", draft_result)

    app.add_typer(group, name="visit")
