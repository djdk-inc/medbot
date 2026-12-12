import calendar as pycalendar
import json
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Annotated, Any

import typer

from medbot import gcalendar
from medbot import rx as rxmod
from medbot.effects import emit, read_jsonl
from medbot.home import MedbotError, parse_day

WINDOW_DAYS = 30
FIELDS = ("service", "interval_months", "last_done")


@dataclass(frozen=True)
class Cadence:
    service: str
    interval_months: int
    last_done: date


@dataclass(frozen=True)
class Due:
    service: str
    next_due: date


def parse_cadence(raw: dict[str, Any]) -> Cadence:
    for name in FIELDS:
        if raw.get(name) in (None, ""):
            raise MedbotError(f"cadence is missing {name}: {json.dumps(raw)}")
    interval = raw["interval_months"]
    if isinstance(interval, bool) or not isinstance(interval, int) or interval < 1:
        raise MedbotError(f"cadence interval_months must be a positive integer: {json.dumps(raw)}")
    try:
        last_done = date.fromisoformat(str(raw["last_done"]))
    except ValueError as error:
        raise MedbotError(f"cadence last_done must be YYYY-MM-DD: {json.dumps(raw)}") from error
    return Cadence(str(raw["service"]), interval, last_done)


def load_cadences(path: Path) -> list[Cadence]:
    if not path.exists():
        raise MedbotError(f"cadences file {path} does not exist")
    return [parse_cadence(raw) for raw in read_jsonl(path)]


def add_months(start: date, months: int) -> date:
    year, month = divmod(start.year * 12 + start.month - 1 + months, 12)
    month += 1
    return date(year, month, min(start.day, pycalendar.monthrange(year, month)[1]))


def revoked_ids(trace: Path) -> frozenset[str]:
    return frozenset(
        str(row["event_id"])
        for row in read_jsonl(trace)
        if row.get("kind") == "visit_revoked" and row.get("result") == "Applied" and "event_id" in row
    )


def completed(
    cadence: Cadence, events: list[gcalendar.Event], today: date, revoked: frozenset[str] = frozenset()
) -> list[gcalendar.Event]:
    return [
        event
        for event in events
        if not event.is_hold
        and event.status == "confirmed"
        and event.id not in revoked
        and date.fromisoformat(event.finish[:10]) < today
        and gcalendar.matches(event, cadence.service)
    ]


def last_done(
    cadence: Cadence, events: list[gcalendar.Event], today: date, revoked: frozenset[str] = frozenset()
) -> date:
    return max([cadence.last_done, *(event.day for event in completed(cadence, events, today, revoked))])


def next_due(
    cadence: Cadence, events: list[gcalendar.Event], today: date, revoked: frozenset[str] = frozenset()
) -> date:
    return add_months(last_done(cadence, events, today, revoked), cadence.interval_months)


def is_scheduled(cadence: Cadence, events: list[gcalendar.Event], today: date) -> bool:
    return any(
        event.status != "cancelled" and event.day >= today and gcalendar.matches(event, cadence.service)
        for event in events
    )


def due_list(
    cadences: list[Cadence], events: list[gcalendar.Event], today: date, revoked: frozenset[str] = frozenset()
) -> list[Due]:
    horizon = today + timedelta(days=WINDOW_DAYS)
    found = [
        Due(c.service, next_due(c, events, today, revoked)) for c in cadences if not is_scheduled(c, events, today)
    ]
    return [item for item in found if item.next_due <= horizon]


def register(app: typer.Typer) -> None:
    @app.command("next-due")
    def next_due_command(
        file: Path,
        calendar: Annotated[Path | None, typer.Option("--calendar")] = None,
        today: Annotated[str | None, typer.Option("--today")] = None,
        trace: Annotated[Path, typer.Option("--trace")] = Path("traces.jsonl"),
    ) -> None:
        as_of = parse_day(today, "--today") if today else date.today()
        cadences = load_cadences(file)
        events = gcalendar.open_calendar(calendar).events() if calendar is not None else []
        revoked = revoked_ids(trace)
        for cadence in cadences:
            typer.echo(next_due(cadence, events, as_of, revoked).isoformat())

    @app.command("due")
    def due_command(
        today: Annotated[str, typer.Option("--today")],
        cadences: Annotated[Path, typer.Option("--cadences")],
        calendar: Annotated[Path | None, typer.Option("--calendar")] = None,
        trace: Annotated[Path, typer.Option("--trace")] = Path("traces.jsonl"),
        rx: Annotated[Path | None, typer.Option("--rx")] = None,
    ) -> None:
        as_of = parse_day(today, "--today")
        loaded = load_cadences(cadences)
        events = gcalendar.open_calendar(calendar).events()
        for item in due_list(loaded, events, as_of, revoked_ids(trace)):
            emit({"service": item.service, "next_due": item.next_due.isoformat()})
        if rx is not None:
            for row in rxmod.nudge_rows(rx, as_of):
                emit(row)
