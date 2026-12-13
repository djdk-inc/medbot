import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, cast

import typer

from medbot.directory import norm
from medbot.effects import emit
from medbot.gcalendar import Event, open_calendar
from medbot.home import MedbotError, home_root, parse_day, parse_moment

SLOTS_FILE = "slots.json"


@dataclass(frozen=True)
class Slot:
    provider: str
    service: str
    start: str
    end: str


def slots_path(path: Path | None) -> Path:
    return path if path is not None else home_root() / SLOTS_FILE


def load_slots(path: Path | None) -> list[Slot]:
    target = slots_path(path)
    if not target.exists():
        return []
    try:
        data = cast(dict[str, Any], json.loads(target.read_text(encoding="utf-8")))
        raw = cast(list[dict[str, Any]], data.get("slots", []))
        return [Slot(str(r["provider"]), str(r["service"]), str(r["start"]), str(r["end"])) for r in raw]
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        raise MedbotError(f"slots file {target} is not valid: {error}") from error


def moment(value: str) -> datetime:
    try:
        return datetime.fromisoformat(value)
    except ValueError as error:
        raise MedbotError(f"{value} is not an ISO date or time") from error


def aligned(left: str, right: str) -> tuple[datetime, datetime]:
    a, b = moment(left), moment(right)
    if (a.tzinfo is None) != (b.tzinfo is None):
        return a.replace(tzinfo=None), b.replace(tzinfo=None)
    return a, b


def before(left: str, right: str) -> bool:
    a, b = aligned(left, right)
    return a < b


def same_time(left: str, right: str) -> bool:
    a, b = aligned(left, right)
    return a == b


def overlaps(slot: Slot, event: Event) -> bool:
    return before(event.start, slot.end) and before(slot.start, event.finish)


def is_open(slot: Slot, events: list[Event]) -> bool:
    return not any(event.status != "cancelled" and overlaps(slot, event) for event in events)


def offered(
    slots: list[Slot], events: list[Event], provider: str, service: str, ignore_event: str | None = None
) -> list[Slot]:
    busy = [event for event in events if event.id != ignore_event]
    matching = [s for s in slots if norm(s.provider) == norm(provider) and norm(s.service) == norm(service)]
    return sorted((s for s in matching if is_open(s, busy)), key=lambda s: moment(s.start).replace(tzinfo=None))


def require_offered(
    path: Path | None,
    events: list[Event],
    provider: str,
    service: str,
    at: str,
    ignore_event: str | None = None,
) -> Slot:
    parse_moment(at, "--at")
    found = offered(load_slots(path), events, provider, service, ignore_event)
    chosen = next((slot for slot in found if same_time(slot.start, at)), None)
    if chosen is None:
        raise MedbotError(f"{at} is not an offered open slot for {provider} {service}; nothing was changed")
    return chosen


def register(app: typer.Typer) -> None:
    @app.command("slots")
    def slots(
        service: Annotated[str, typer.Option("--service")],
        provider: Annotated[str, typer.Option("--provider")],
        from_day: Annotated[str, typer.Option("--from")],
        to_day: Annotated[str, typer.Option("--to")],
        slots_file: Annotated[Path | None, typer.Option("--slots")] = None,
        calendar: Annotated[Path | None, typer.Option("--calendar")] = None,
    ) -> None:
        first, last = parse_day(from_day, "--from"), parse_day(to_day, "--to")
        events = open_calendar(calendar).events()
        for slot in offered(load_slots(slots_file), events, provider, service):
            if first <= moment(slot.start).date() <= last:
                emit({"provider": slot.provider, "service": slot.service, "at": slot.start, "end": slot.end})
