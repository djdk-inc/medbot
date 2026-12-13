import json
import re
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated, Any, Protocol, cast

import typer

from medbot import mailbox, readonly
from medbot.effects import Receipt, Result, append_jsonl, applied_ids, effect_id, emit, read_jsonl
from medbot.home import DEFAULT_CONFIG, Home, MedbotError, checked_profile, read_toml, resolve_home
from medbot.outbox import Draft, drafts

PORTAL_DOMAINS = {"kareo.com": "tebra", "tebra.com": "tebra"}
ATHENA_DOMAIN = "patient-message.com"
NOTIFICATION = re.compile(r"^New message from (?P<provider>.+?)\s*$", re.IGNORECASE)
ATHENA_SUBJECT = re.compile(r"^(?P<lead>[^:]+):.*\bappointment at (?P<provider>.+?)\s*$", re.IGNORECASE)
ATHENA_WHEN = re.compile(
    r"(?P<day>[A-Z][a-z]+, [A-Z][a-z]+ \d{1,2}, \d{4}) at (?P<time>\d{1,2}:\d{2} [ap]m) (?P<zone>[A-Z]{3,4})"
)
ZONES = {"PST": -8, "PDT": -7, "MST": -7, "MDT": -6, "CST": -6, "CDT": -5, "EST": -5, "EDT": -4}
TRACE_DEFAULT = Path("traces.jsonl")
SHIPPED_PORTALS = DEFAULT_CONFIG.with_name("portals.toml")


class PortalUnavailable(Exception):
    def __init__(self, expected: str, actual: str) -> None:
        super().__init__(actual)
        self.expected = expected
        self.actual = actual


@dataclass(frozen=True)
class PortalMessage:
    id: str
    sender: str
    subject: str
    body: str
    at: str


class Portal(Protocol):
    @property
    def name(self) -> str: ...

    def inbox(self) -> list[PortalMessage]: ...

    def sent(self) -> list[dict[str, Any]]: ...

    def send(self, draft: Draft) -> None: ...


def load_recorded(path: Path) -> dict[str, Any]:
    try:
        return cast(dict[str, Any], json.loads(path.read_text(encoding="utf-8")))
    except ValueError as error:
        raise MedbotError(f"recorded portal {path} is not JSON") from error


@dataclass(frozen=True)
class RecordedPortal:
    name: str
    path: Path

    def inbox(self) -> list[PortalMessage]:
        rows = cast(list[dict[str, Any]], load_recorded(self.path).get("inbox", []))
        return [
            PortalMessage(
                id=str(row["id"]),
                sender=str(row.get("from", "")),
                subject=str(row.get("subject", "")),
                body=str(row.get("body", "")),
                at=str(row.get("at", "")),
            )
            for row in rows
        ]

    def sent(self) -> list[dict[str, Any]]:
        return cast(list[dict[str, Any]], load_recorded(self.path).get("sent", []))

    def send(self, draft: Draft) -> None:
        if not readonly.allow("portal_send", f"{self.name} {draft.id}"):
            return
        data = load_recorded(self.path)
        data["sent"] = [*self.sent(), {"id": draft.id, "to": draft.provider, "kind": draft.kind, "text": draft.text}]
        self.path.write_text(json.dumps(data) + "\n", encoding="utf-8")


@dataclass(frozen=True)
class LivePortal:
    name: str
    session: Path

    def unavailable(self) -> PortalUnavailable:
        return PortalUnavailable(
            f"{self.name} patient API",
            f"{self.name} has no public patient API; the stored session is not used",
        )

    def inbox(self) -> list[PortalMessage]:
        raise self.unavailable()

    def sent(self) -> list[dict[str, Any]]:
        raise self.unavailable()

    def send(self, draft: Draft) -> None:
        if not readonly.allow("portal_send", f"{self.name} {draft.id}"):
            return
        raise self.unavailable()


@dataclass(frozen=True)
class Listed:
    name: str
    state: str


def listed_in(path: Path) -> list[Listed]:
    if not path.is_file():
        return []
    rows = cast(list[dict[str, Any]], read_toml(path).get("portal", []))
    return [Listed(str(row["name"]), str(row["state"])) for row in rows]


def optional_home() -> Home | None:
    try:
        return resolve_home()
    except MedbotError:
        return None


def portal_list(home: Home | None) -> list[Listed]:
    extra = listed_in(home.root / "portals.toml") if home else []
    return [*listed_in(SHIPPED_PORTALS), *extra]


def check_listed(name: str) -> None:
    found = {item.name.casefold(): item.state for item in portal_list(optional_home())}
    if name.casefold() not in found:
        raise MedbotError(f"{name} is not on the portal list; run medbot portal list")
    if found[name.casefold()] != "active":
        raise MedbotError(
            f"{name} is listed but not built yet; nothing was changed. "
            'Build it out, then set state = "active" in config/portals.toml'
        )


def open_portal(name: str, recorded: Path | None) -> Portal:
    check_listed(name)
    if recorded is not None:
        return RecordedPortal(name, recorded)
    session = resolve_home().portal_session(name)
    if not session.is_file():
        raise MedbotError(f"NEEDS DAVID: {name} login: put the portal session at {session}")
    return LivePortal(name, session)


def failed(error: PortalUnavailable) -> None:
    emit(Receipt("Failed", error.expected, error.actual).payload())


def waiting_notifications(mails: list[mailbox.Mail]) -> list[dict[str, Any]]:
    waiting: list[dict[str, Any]] = []
    for mail in mails:
        portal = PORTAL_DOMAINS.get(mailbox.sender_domain(mail.sender))
        found = NOTIFICATION.match(mail.subject)
        lead = mail.body.strip().split("\n\n")[0].strip().lower()
        if portal is None or found is None or lead not in ("", "null"):
            continue
        waiting.append(
            {
                "portal": portal,
                "provider": found["provider"],
                "message_id": mail.id,
                "date": mail.date,
                "body": None,
            }
        )
    return waiting


def appointments_from(mails: list[mailbox.Mail]) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for mail in mails:
        subject = ATHENA_SUBJECT.match(mail.subject)
        when = ATHENA_WHEN.search(mail.body)
        if mailbox.sender_domain(mail.sender) != ATHENA_DOMAIN or subject is None or when is None:
            continue
        if when["zone"] not in ZONES:
            continue
        local = datetime.strptime(f"{when['day']} {when['time'].upper()}", "%A, %B %d, %Y %I:%M %p")
        zone = timezone(timedelta(hours=ZONES[when["zone"]]))
        confirm = subject["lead"].strip().lower() == "confirmation required"
        found.append(
            {
                "provider": subject["provider"],
                "at": local.replace(tzinfo=zone).isoformat(),
                "portal": "athenahealth",
                "status": "confirmation_required" if confirm else "scheduled",
                "source": mail.id,
            }
        )
    return found


def sync_messages(portal: Portal, store: Path, trace: Path) -> list[dict[str, Any]]:
    stored = {str(row["id"]) for row in read_jsonl(store) if row.get("portal") == portal.name}
    already = applied_ids(trace)
    rows: list[dict[str, Any]] = []
    lines: list[dict[str, Any]] = []
    for message in portal.inbox():
        effect = effect_id("portal_message_read", portal.name, message.id)
        done = message.id in stored or effect in already
        if not done:
            rows.append({**asdict(message), "portal": portal.name})
        lines.append(
            {
                "id": effect,
                "kind": "portal_message_read",
                "portal": portal.name,
                "message_id": message.id,
                "result": "AlreadyApplied" if done else "Applied",
            }
        )
    append_jsonl(store, rows)
    append_jsonl(trace, lines)
    return lines


def send_draft(portal: Portal, draft: Draft, trace: Path) -> dict[str, Any]:
    effect = effect_id("portal_message_sent", portal.name, draft.id)
    done = effect in applied_ids(trace) or any(row.get("id") == draft.id for row in portal.sent())
    if not done:
        portal.send(draft)
    line = {
        "id": effect,
        "kind": "portal_message_sent",
        "portal": portal.name,
        "draft_id": draft.id,
        "result": "AlreadyApplied" if done else "Applied",
    }
    append_jsonl(trace, [line])
    return line


def receipt(line: dict[str, Any], **extra: str) -> dict[str, Any]:
    result = cast(Result, line["result"])
    return Receipt(result, extra={"id": line["id"], **extra}).payload()


portal_app = typer.Typer(add_completion=False, no_args_is_help=True, help="Patient portals.")


@portal_app.command("list")
def list_portals() -> None:
    home = optional_home()
    known = portal_list(home)
    for item in known:
        emit({"portal": item.name, "state": item.state})
    if home is None:
        return
    names = {item.name.casefold() for item in known}
    path = home.root / "portals.toml"
    providers = cast(list[dict[str, Any]], checked_profile(home.profile_path).get("provider", []))
    for provider in providers:
        name = provider.get("portal")
        if not isinstance(name, str) or name.casefold() in names:
            continue
        names.add(name.casefold())
        if readonly.allow("portal_list_add", str(path)):
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as out:
                out.write(
                    f'\n[[portal]]\nname = {json.dumps(name)}\nstate = "planned"\n'
                    f"added_from = {json.dumps(str(provider['name']))}\n"
                )
        emit({"portal": name, "state": "planned", "added": True, "provider": str(provider["name"])})


@portal_app.command("sync")
def sync(
    portal: str,
    recorded: Annotated[Path | None, typer.Option()] = None,
    store: Annotated[Path | None, typer.Option()] = None,
    trace: Annotated[Path, typer.Option()] = TRACE_DEFAULT,
) -> None:
    opened = open_portal(portal, recorded)
    if store is None:
        raise MedbotError("portal sync needs --store PATH")
    try:
        lines = sync_messages(opened, store, trace)
    except PortalUnavailable as error:
        failed(error)
        return
    for line in lines:
        emit(receipt(line, message_id=str(line["message_id"])))


@portal_app.command("approve")
def approve(
    draft_id: str,
    outbox: Annotated[Path, typer.Option()],
    recorded: Annotated[Path | None, typer.Option()] = None,
    trace: Annotated[Path, typer.Option()] = TRACE_DEFAULT,
) -> None:
    queued = {draft.id: draft for draft in drafts(outbox)}
    if draft_id not in queued:
        raise MedbotError(f"no draft {draft_id} in {outbox}")
    draft = queued[draft_id]
    opened = open_portal(draft.portal, recorded)
    try:
        line = send_draft(opened, draft, trace)
    except PortalUnavailable as error:
        failed(error)
        return
    emit(receipt(line, draft_id=draft_id))


@portal_app.command("sent")
def sent(portal: str, recorded: Annotated[Path | None, typer.Option()] = None) -> None:
    opened = open_portal(portal, recorded)
    try:
        rows = opened.sent()
    except PortalUnavailable as error:
        failed(error)
        return
    for row in rows:
        emit(row)


@portal_app.command("pending")
def pending(mail: Annotated[Path, typer.Option()]) -> None:
    for row in waiting_notifications(mailbox.load(mail)):
        emit(row)


def appointments(mail: Annotated[Path, typer.Option()]) -> None:
    for row in appointments_from(mailbox.load(mail)):
        emit(row)


def register(app: typer.Typer) -> None:
    app.add_typer(portal_app, name="portal")
    app.command("appointments")(appointments)
