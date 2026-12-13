from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any

import typer

from medbot.effects import Receipt, append_jsonl, applied_ids, effect_id, emit, read_jsonl
from medbot.gcalendar import Calendar, Event, open_calendar
from medbot.home import MedbotError
from medbot.outbox import Draft, queue
from medbot.slots import require_offered


@dataclass(frozen=True)
class Booking:
    id: str
    draft: Draft


@dataclass(frozen=True)
class Move:
    id: str
    hold_id: str
    from_at: str
    draft: Draft
    moved: bool


def plan_booking(service: str, provider: str, at: str, portal: str) -> Booking:
    booking_id = effect_id("hold_placed", service, provider, at)
    text = f"Request to book {service} with {provider} at {at}. Held tentatively; nothing is sent until approved."
    return Booking(booking_id, Draft(booking_id, "book", portal, provider, service, at, text))


def find_hold(events: list[Event], service: str) -> Event:
    holds = sorted(
        (event for event in events if event.is_hold and event.hold_service == service), key=lambda e: e.start
    )
    if not holds:
        raise MedbotError(f"no hold for {service}; book it first")
    return holds[-1]


def move_draft(move_id: str, hold: Event, at: str, portal: str) -> Draft:
    service = str(hold.hold_service)
    provider = str(hold.hold_provider)
    text = f"Request to reschedule {service} with {provider} to {at}. Held tentatively; nothing is sent until approved."
    return Draft(move_id, "reschedule", portal, provider, service, at, text)


def plan_move(hold: Event, at: str, portal: str, traced: list[dict[str, Any]]) -> Move:
    if hold.start != at:
        move_id = effect_id("hold_moved", hold.id, hold.start, at)
        return Move(move_id, hold.id, hold.start, move_draft(move_id, hold, at, portal), True)
    prior = [
        r for r in traced if r.get("kind") == "hold_moved" and r.get("hold_id") == hold.id and r.get("to_at") == at
    ]
    if prior:
        move_id = str(prior[-1]["id"])
        return Move(move_id, hold.id, str(prior[-1]["from_at"]), move_draft(move_id, hold, at, portal), False)
    move_id = effect_id("hold_moved", hold.id, at, at)
    return Move(move_id, hold.id, at, move_draft(move_id, hold, at, portal), False)


def receipt(result: str, draft: Draft) -> Receipt:
    extra = {"draft_id": draft.id, "draft": draft.text}
    return Receipt("AlreadyApplied" if result == "AlreadyApplied" else "Applied", extra=extra)


def failed(error: Exception) -> Receipt:
    return Receipt("Failed", expected="calendar hold written", actual=type(error).__name__)


def row(row_id: str, kind: str, result: str, **fields: str) -> dict[str, Any]:
    return {"id": row_id, "kind": kind, **fields, "result": result}


def apply_book(calendar: Calendar, plan: Booking, end: str, outbox: Path, trace: Path) -> Receipt:
    draft = plan.draft
    fields = {"service": draft.service, "provider": draft.provider, "at": draft.at}
    if plan.id in applied_ids(trace):
        append_jsonl(trace, [row(plan.id, "hold_placed", "AlreadyApplied", **fields)])
        return receipt("AlreadyApplied", draft)
    try:
        if not any(event.id == plan.id for event in calendar.events()):
            calendar.place_hold(plan.id, draft.service, draft.provider, draft.at, end)
    except (OSError, ValueError) as error:
        return failed(error)
    queue(outbox, draft)
    append_jsonl(trace, [row(plan.id, "hold_placed", "Applied", **fields)])
    return receipt("Applied", draft)


def apply_move(calendar: Calendar, plan: Move, end: str, outbox: Path, trace: Path) -> Receipt:
    draft = plan.draft
    fields = {"hold_id": plan.hold_id, "service": draft.service, "from_at": plan.from_at, "to_at": draft.at}
    if plan.id in applied_ids(trace):
        append_jsonl(trace, [row(plan.id, "hold_moved", "AlreadyApplied", **fields)])
        return receipt("AlreadyApplied", draft)
    try:
        if plan.moved:
            calendar.move_hold(plan.hold_id, draft.at, end)
    except (OSError, ValueError) as error:
        return failed(error)
    queue(outbox, draft)
    append_jsonl(trace, [row(plan.id, "hold_moved", "Applied", **fields)])
    return receipt("Applied", draft)


def register(app: typer.Typer) -> None:
    @app.command()
    def book(
        service: Annotated[str, typer.Option()],
        provider: Annotated[str, typer.Option()],
        at: Annotated[str, typer.Option()],
        portal: Annotated[str, typer.Option()],
        outbox: Annotated[Path, typer.Option()],
        trace: Annotated[Path, typer.Option()],
        calendar: Annotated[Path | None, typer.Option()] = None,
        slots: Annotated[Path | None, typer.Option("--slots")] = None,
    ) -> None:
        opened = open_calendar(calendar)
        plan = plan_booking(service, provider, at, portal)
        chosen = require_offered(slots, opened.events(), provider, service, at, plan.id)
        emit(apply_book(opened, plan, chosen.end, outbox, trace).payload())

    @app.command()
    def reschedule(
        service: Annotated[str, typer.Option()],
        at: Annotated[str, typer.Option()],
        portal: Annotated[str, typer.Option()],
        outbox: Annotated[Path, typer.Option()],
        trace: Annotated[Path, typer.Option()],
        calendar: Annotated[Path | None, typer.Option()] = None,
        slots: Annotated[Path | None, typer.Option("--slots")] = None,
    ) -> None:
        opened = open_calendar(calendar)
        hold = find_hold(opened.events(), service)
        chosen = require_offered(slots, opened.events(), str(hold.hold_provider), service, at, hold.id)
        plan = plan_move(hold, at, portal, read_jsonl(trace))
        emit(apply_move(opened, plan, chosen.end, outbox, trace).payload())

    @app.command()
    def holds(calendar: Annotated[Path | None, typer.Option()] = None) -> None:
        for event in open_calendar(calendar).events():
            if event.is_hold:
                emit({"service": event.hold_service, "at": event.start, "status": event.status})
