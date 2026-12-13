import json
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Protocol, cast

from medbot import readonly
from medbot.home import access_token, resolve_home

EVENTS = "https://www.googleapis.com/calendar/v3/calendars/primary/events"


@dataclass(frozen=True)
class Event:
    id: str
    summary: str
    start: str
    status: str
    hold_service: str | None
    hold_provider: str | None
    end: str = ""

    @property
    def day(self) -> date:
        return date.fromisoformat(self.start[:10])

    @property
    def finish(self) -> str:
        return self.end or self.start

    @property
    def is_hold(self) -> bool:
        return self.hold_service is not None


def parse_event(raw: dict[str, Any]) -> Event:
    start = cast(dict[str, Any], raw.get("start", {}))
    end = cast(dict[str, Any], raw.get("end", {}))
    start_text = str(start.get("dateTime") or start.get("date") or "")
    private = cast(dict[str, Any], cast(dict[str, Any], raw.get("extendedProperties", {})).get("private", {}))
    medbot_hold = private.get("medbot") == "hold"
    return Event(
        id=str(raw["id"]),
        summary=str(raw.get("summary", "")),
        start=start_text,
        end=str(end.get("dateTime") or end.get("date") or start_text),
        status=str(raw.get("status", "confirmed")),
        hold_service=str(private.get("service", "")) if medbot_hold else None,
        hold_provider=str(private.get("provider", "")) if medbot_hold else None,
    )


def matches(event: Event, service: str) -> bool:
    if event.is_hold:
        return event.hold_service == service
    return service.lower() in event.summary.lower()


def hold_event(event_id: str, service: str, provider: str, at: str, end: str) -> dict[str, Any]:
    return {
        "id": event_id,
        "summary": f"HOLD: {service}, {provider}",
        "start": {"dateTime": at},
        "end": {"dateTime": end},
        "status": "tentative",
        "extendedProperties": {"private": {"medbot": "hold", "service": service, "provider": provider}},
    }


class Calendar(Protocol):
    def events(self) -> list[Event]: ...

    def place_hold(self, event_id: str, service: str, provider: str, at: str, end: str) -> None: ...

    def move_hold(self, event_id: str, at: str, end: str) -> None: ...


@dataclass(frozen=True)
class RecordedCalendar:
    path: Path

    def raw(self) -> list[dict[str, Any]]:
        data = cast(dict[str, Any], json.loads(self.path.read_text(encoding="utf-8")))
        return cast(list[dict[str, Any]], data.get("events", []))

    def save(self, events: list[dict[str, Any]]) -> None:
        if not readonly.allow("calendar_write", str(self.path)):
            return
        self.path.write_text(json.dumps({"events": events}) + "\n", encoding="utf-8")

    def events(self) -> list[Event]:
        return [parse_event(raw) for raw in self.raw()]

    def place_hold(self, event_id: str, service: str, provider: str, at: str, end: str) -> None:
        self.save([*self.raw(), hold_event(event_id, service, provider, at, end)])

    def move_hold(self, event_id: str, at: str, end: str) -> None:
        moved = {"start": {"dateTime": at}, "end": {"dateTime": end}}
        self.save([{**raw, **moved} if raw.get("id") == event_id else raw for raw in self.raw()])


@dataclass(frozen=True)
class LiveCalendar:
    token: str

    def call(self, method: str, url: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"}
        request = urllib.request.Request(url, data=data, method=method, headers=headers)
        with urllib.request.urlopen(request, timeout=30) as response:
            return cast(dict[str, Any], json.loads(response.read().decode("utf-8") or "{}"))

    def events(self) -> list[Event]:
        found: list[Event] = []
        page = ""
        while True:
            params = {"singleEvents": "true", "maxResults": "2500", **({"pageToken": page} if page else {})}
            listing = self.call("GET", f"{EVENTS}?{urllib.parse.urlencode(params)}")
            found += [parse_event(raw) for raw in cast(list[dict[str, Any]], listing.get("items", []))]
            page = str(listing.get("nextPageToken", ""))
            if not page:
                return found

    def place_hold(self, event_id: str, service: str, provider: str, at: str, end: str) -> None:
        body = hold_event(event_id, service, provider, at, end)
        if not readonly.allow("calendar_hold", f"{service} at {at}"):
            return
        self.call("POST", EVENTS, {**{k: v for k, v in body.items() if k != "id"}, "end": body["end"]})

    def move_hold(self, event_id: str, at: str, end: str) -> None:
        window = {"start": {"dateTime": at}, "end": {"dateTime": end}}
        if not readonly.allow("calendar_move", f"{event_id} to {at}"):
            return
        self.call("PATCH", f"{EVENTS}/{urllib.parse.quote(event_id)}", window)


def open_calendar(path: Path | None) -> Calendar:
    if path is not None:
        return RecordedCalendar(path)
    home = resolve_home()
    return LiveCalendar(access_token(home, home.google_token, "Google"))
