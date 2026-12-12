from datetime import date
from pathlib import Path
from typing import Annotated, Any

import typer

from medbot import cadence, gcalendar, history, mailbox, pickups, portal
from medbot.effects import emit
from medbot.home import MedbotError, resolve_home
from medbot.sheet import SheetStore, open_sheet


def booking_plans(
    cadences: Path, events: list[gcalendar.Event], today: date, revoked: frozenset[str]
) -> list[dict[str, Any]]:
    if not cadences.exists():
        return [{"would": "book", "blocked": f"no cadences file at {cadences}"}]
    return [
        {"would": "book", "service": due.service, "next_due": due.next_due.isoformat()}
        for due in cadence.due_list(cadence.load_cadences(cadences), events, today, revoked)
    ]


def history_plans(store: SheetStore, events: list[gcalendar.Event], today: date) -> list[dict[str, Any]]:
    plans: list[dict[str, Any]] = []
    for event in events:
        found = history.suggestion(event, today)
        if found is None:
            continue
        rows = store.rows(history.TAB_FOR_KIND[found.kind])
        if any(len(row) > 3 and row[3] == found.date for row in rows):
            continue
        plans.append({"would": "add_history", "kind": found.kind, "date": found.date, "provider": found.provider})
    return plans


def sync_plans(recorded: Path | None, name: str) -> list[dict[str, Any]]:
    try:
        inbox = portal.open_portal(name, recorded).inbox()
    except (portal.PortalUnavailable, MedbotError) as error:
        return [{"would": "sync", "portal": name, "blocked": str(error)}]
    return [{"would": "sync", "portal": name, "message_id": message.id} for message in inbox]


def register(app: typer.Typer) -> None:
    @app.command("dry-run")
    def dry_run(
        today: Annotated[str, typer.Option()],
        cadences: Annotated[Path | None, typer.Option(help="Default: cadences.jsonl in the data home.")] = None,
        mail: Annotated[Path | None, typer.Option(help="Default: the home mailbox.")] = None,
        calendar: Annotated[Path | None, typer.Option()] = None,
        sheet: Annotated[Path | None, typer.Option()] = None,
        recorded: Annotated[Path | None, typer.Option()] = None,
        portal_name: Annotated[str, typer.Option("--portal")] = "tebra",
        outbox: Annotated[Path | None, typer.Option(help="Accepted for parity; never written.")] = None,
        trace: Annotated[Path | None, typer.Option(help="Accepted for parity; never written.")] = None,
    ) -> None:
        del outbox
        revoked = cadence.revoked_ids(trace) if trace is not None else frozenset[str]()
        day = date.fromisoformat(today)
        events = gcalendar.open_calendar(calendar).events()
        mail_path = mail or resolve_home().mail
        mails = mailbox.load(mail_path) if mail is not None or mail_path.exists() else []
        plans = [
            *booking_plans(cadences or resolve_home().root / "cadences.jsonl", events, day, revoked),
            *history_plans(open_sheet(sheet), events, day),
            *sync_plans(recorded, portal_name),
            *portal.waiting_notifications(mails),
            *portal.appointments_from(mails),
            *(row.payload() for row in pickups.track(mails, [])),
        ]
        for plan in plans:
            emit(plan)
