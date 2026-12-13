import json
import os
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Annotated

import typer

from medbot import (
    approvals,
    attachments,
    cadence,
    eligibility,
    gcalendar,
    gmail,
    history,
    historysync,
    ledger,
    mailbox,
    oracles,
    payers,
    pickups,
    pipeline,
    portal,
    providers,
    readonly,
    reconcile,
    report,
    rx,
    sandbox,
    slots,
    sources,
)
from medbot.directory import Directory, PublicDirectory, RecordedDirectory, RecordedPages
from medbot.effects import read_jsonl
from medbot.extract import extract, is_status_sender
from medbot.home import Home, MedbotError, Profile, access_token, config, home_root, load_profile
from medbot.sheet import open_sheet

NEEDS_DAVID = "NEEDS DAVID"


@dataclass(frozen=True)
class Context:
    home: Home
    today: date
    fixtures: Path | None


@dataclass(frozen=True)
class Entry:
    fr: str
    feature: str
    read: Callable[[Context], None]


REGISTRY: dict[str, Entry] = {}

NOT_READ: dict[str, str] = {
    "FR-4": "the judge grades drafts offline; it reads no live service",
    "FR-10": "it scans this repo, not a live source; the gate runs it",
    "FR-17": "the dry run composes the read steps of FR-11 to FR-16, each checked by its own entry",
    "FR-22": "it is the live check itself",
}


def step(fr: str, feature: str) -> Callable[[Callable[[Context], None]], Callable[[Context], None]]:
    def register_step(read: Callable[[Context], None]) -> Callable[[Context], None]:
        if fr in REGISTRY:
            raise ValueError(f"{fr} already has a live read step")
        REGISTRY[fr] = Entry(fr, feature, read)
        return read

    return register_step


def fixture(context: Context, name: str) -> Path | None:
    if context.fixtures is None:
        return None
    path = context.fixtures / name
    if not path.is_file():
        raise MedbotError(f"fixture stand-in missing: {path}")
    return path


def profile(context: Context) -> Profile:
    if not context.home.profile_path.is_file():
        raise MedbotError(f"{NEEDS_DAVID}: data home {context.home.root} has no profile.toml; run medbot init")
    return load_profile(context.home)


def require_mailbox(context: Context) -> None:
    if not context.home.mail.is_file():
        raise MedbotError(f"{NEEDS_DAVID}: mailbox: no mail at {context.home.mail}; run medbot gmail-sync")


def home_mail(context: Context) -> list[mailbox.Mail]:
    require_mailbox(context)
    return mailbox.load(context.home.mail)


@step("FR-1", "find off-FSA charges")
def read_charges(context: Context) -> None:
    profile(context)
    sources.read_charges(context.home)


@step("FR-2", "match documentation")
def read_documents(context: Context) -> None:
    require_mailbox(context)
    sources.read_messages(context.home)


@step("FR-3", "classify eligibility")
def read_eligibility(context: Context) -> None:
    found_profile = profile(context)
    for charge in sources.read_charges(context.home):
        found = pipeline.provider_for(found_profile, charge.merchant)
        eligibility.classify(charge.merchant, found[1] if found else None)


@step("FR-5", "approval")
def read_approvals(context: Context) -> None:
    profile(context)
    approvals.pending(context.home)


@step("FR-6", "status mail")
def read_status_mail(context: Context) -> None:
    found_profile = profile(context)
    require_mailbox(context)
    [m for m in sources.read_messages(context.home) if is_status_sender(m.sender, found_profile.status_senders)]


@step("FR-7", "metric")
def read_metric(context: Context) -> None:
    profile(context)
    report.unclaimed(ledger.read(context.home.ledger), context.today)


@step("FR-8", "no duplicates")
def read_ledger(context: Context) -> None:
    profile(context)
    oracles.check_ledger(ledger.read(context.home.ledger))


@step("FR-9", "Gmail")
def read_gmail(context: Context) -> None:
    recorded = fixture(context, "gmail.jsonl")
    if recorded is not None:
        mailbox.load(recorded)
        return
    token = access_token(context.home, context.home.gmail_token, "Gmail")
    settings = config()
    query = urllib.parse.quote(str(settings["gmail_query"]))
    root = str(settings["gmail_base_url"]).rstrip("/")
    gmail.fetch(f"{root}/gmail/v1/users/me/messages?q={query}&maxResults=1", token)


@step("FR-11", "history sheet")
def read_sheet(context: Context) -> None:
    store = open_sheet(fixture(context, "sheet.json"))
    for tab in history.TAB_FOR_KIND.values():
        store.rows(tab)


@step("FR-12", "cadences and due list")
def read_cadences(context: Context) -> None:
    path = context.home.root / "cadences.jsonl"
    if not path.exists():
        raise MedbotError(f"{NEEDS_DAVID}: cadences: put cadences.jsonl at {path}")
    events = gcalendar.open_calendar(fixture(context, "calendar.json")).events()
    cadence.due_list(cadence.load_cadences(path), events, context.today)


@step("FR-13", "booking holds")
def read_holds(context: Context) -> None:
    [event for event in gcalendar.open_calendar(fixture(context, "calendar.json")).events() if event.is_hold]


@step("FR-14", "portals")
def read_portals(context: Context) -> None:
    problems: list[str] = []
    for name in [item.name for item in portal.portal_list(context.home) if item.state == "active"]:
        try:
            portal.open_portal(name, fixture(context, f"portals/{name}.json")).inbox()
        except Exception as error:
            problems.append(str(error) if isinstance(error, MedbotError) else f"{type(error).__name__}: {error}")
    try:
        mails = home_mail(context)
        portal.waiting_notifications(mails)
        portal.appointments_from(mails)
    except MedbotError as error:
        problems.append(str(error))
    if problems:
        raise MedbotError("; ".join(sorted(problems, key=lambda problem: not problem.startswith(NEEDS_DAVID))))


@step("FR-29", "portal list")
def read_portal_list(context: Context) -> None:
    portal.portal_list(context.home)


def rx_status(context: Context) -> list[rx.Prescription]:
    recorded = fixture(context, "rx/status.json")
    backend: rx.RxBackend = rx.RecordedBackend(recorded) if recorded is not None else rx.WalgreensAppBackend()
    try:
        return backend.prescriptions()
    except rx.RxUnavailable as error:
        raise MedbotError(f"Mac-only: {error.actual}") from error


@step("FR-31", "Walgreens prescription status")
def read_rx_status(context: Context) -> None:
    rx_status(context)


@step("FR-32", "pickup nudge")
def read_rx_nudges(context: Context) -> None:
    rx.nudges(rx_status(context), context.today, rx.nudge_days())


@step("FR-33", "refill loop")
def read_refills(context: Context) -> None:
    refills = fixture(context, "rx/refills.jsonl") or context.home.root / "rx" / "refills.jsonl"
    if not refills.is_file():
        raise MedbotError(f"{NEEDS_DAVID}: refills: list prescriptions to refill at {refills}")
    rx.refill_rows(refills)
    rx_status(context)


@step("FR-15", "providers and network")
def read_providers(context: Context) -> None:
    found_profile = profile(context)
    plan = context.home.root / "plan.json"
    if not plan.exists():
        raise MedbotError(f"{NEEDS_DAVID}: plan: put plan.json with directory_url at {plan}")
    directory_url = providers.plan_directory(plan)
    found_profile = profile(context)
    networks = providers.plan_networks(plan)
    if context.fixtures is not None and (context.fixtures / "pages.jsonl").is_file():
        directory: Directory = PublicDirectory(networks, RecordedPages(context.fixtures / "pages.jsonl"))
    else:
        recorded_directory = fixture(context, "directory.jsonl")
        directory = (
            RecordedDirectory(recorded_directory) if recorded_directory is not None else PublicDirectory(networks)
        )
    for provider in found_profile.providers:
        directory.network(directory_url, provider.name)
    recorded_sites = fixture(context, "sites.jsonl")
    if recorded_sites is not None:
        for provider in found_profile.providers:
            providers.RecordedSites(recorded_sites, "no site").find(provider.name, "")
        return
    for row in read_jsonl(context.home.root / "sites.jsonl"):
        providers.PublicSite(str(row["url"])).find(str(row.get("provider", "")), "")


@step("FR-16", "pickups")
def read_pickups(context: Context) -> None:
    pickups.track(home_mail(context), [])


@step("FR-27", "visits done by time")
def read_visits(context: Context) -> None:
    path = context.home.root / "cadences.jsonl"
    if not path.exists():
        raise MedbotError(f"{NEEDS_DAVID}: cadences: put cadences.jsonl at {path}")
    events = gcalendar.open_calendar(fixture(context, "calendar.json")).events()
    for item in cadence.load_cadences(path):
        cadence.last_done(item, events, context.today)


@step("FR-28", "open slots")
def read_slots(context: Context) -> None:
    events = gcalendar.open_calendar(fixture(context, "calendar.json")).events()
    for slot in slots.load_slots(context.home.root / slots.SLOTS_FILE):
        slots.is_open(slot, events)


@step("FR-30", "unclear provider pages")
def read_provider_pages(context: Context) -> None:
    found_profile = profile(context)
    recorded_sites = fixture(context, "sites.jsonl")
    if recorded_sites is not None:
        for provider in found_profile.providers:
            providers.RecordedSites(recorded_sites, "no site").find(provider.name, "")
        return
    for row in read_jsonl(context.home.root / "sites.jsonl"):
        providers.PublicSite(str(row["url"])).find(str(row.get("provider", "")), str(row.get("service", "")))


@step("FR-34", "history sync")
def read_history_sources(context: Context) -> None:
    require_mailbox(context)
    _, problems = historysync.gather(
        context.today, fixture(context, "calendar.json"), context.home.mail, fixture(context, "drive.json")
    )
    blocked = [f"{row['source']}: {row['blocked']}" for row in problems if "blocked" in row]
    if blocked:
        prefix = f"{NEEDS_DAVID}: history sync sources: " if any(NEEDS_DAVID in item for item in blocked) else ""
        raise MedbotError(prefix + "; ".join(blocked))


@step("FR-21", "data home")
def read_data_home(context: Context) -> None:
    profile(context)
    missing = [
        name
        for name, path in (("charges", context.home.charges), ("mail", context.home.mail.parent))
        if not path.is_dir()
    ]
    if missing:
        raise MedbotError(f"data home {context.home.root} is missing: {', '.join(missing)}")


@step("FR-23", "reconcile charges")
def read_reconciled(context: Context) -> None:
    found_profile = profile(context)
    require_mailbox(context)
    messages = sources.read_messages(context.home)
    documents = [doc for doc in (extract(m, found_profile.status_senders) for m in messages) if doc is not None]
    reconcile.reconcile(found_profile, sources.read_charges(context.home), documents)


@step("FR-24", "PDF and scanned EOBs")
def read_attachments(context: Context) -> None:
    require_mailbox(context)
    for message in sources.read_messages(context.home):
        for attachment in message.attachments:
            attachments.read(context.home.root, attachment, None)


@step("FR-25", "insurance and FSA claims")
def read_claims(context: Context) -> None:
    profile(context)
    for item in approvals.pending(context.home):
        if str(item.get("claim_kind", "fsa")) not in payers.ADAPTERS:
            raise MedbotError(f"no payer adapter for draft {item.get('draft_id')}")


@step("FR-26", "throwaway sandbox")
def read_sandbox(context: Context) -> None:
    run = sandbox.execute(sandbox.Job(kind="attachment", name="live-check.bin"), None)
    if not run.destroyed:
        raise MedbotError(f"sandbox {run.dir} was not destroyed after its job")


def fr_number(fr: str) -> int:
    return int(fr.removeprefix("FR-"))


def run_entry(entry: Entry, context: Context, sources_name: str) -> dict[str, object]:
    before = len(readonly.planned())
    failed = ""
    needs_david = ""
    try:
        entry.read(context)
    except MedbotError as error:
        message = str(error)
        failed = message if message.startswith(NEEDS_DAVID) else f"{type(error).__name__}: {error}"
        needs_david = message if message.startswith(NEEDS_DAVID) else ""
    except Exception as error:
        failed = f"{type(error).__name__}: {error}"
    writes = readonly.planned()[before:]
    if writes:
        attempted = "attempted write: " + "; ".join(f"{plan['would']} {plan['target']}" for plan in writes)
        failed = f"{failed}; {attempted}" if failed else attempted
    line: dict[str, object] = {"fr": entry.fr, "feature": entry.feature, "sources": sources_name}
    if not failed:
        return {**line, "result": "fixture_pass" if context.fixtures is not None else "pass"}
    line = {**line, "result": "fail", "failed": failed}
    return {**line, "needs_david": needs_david} if needs_david else line


def register(app: typer.Typer) -> None:
    @app.command("live-check")
    def live_check(
        today: Annotated[str, typer.Option(help="Check as of this date (YYYY-MM-DD).")],
        fixtures: Annotated[
            Path | None,
            typer.Option(
                help="Read stand-ins from this folder (calendar.json, sheet.json, gmail.jsonl, directory.jsonl, "
                "sites.jsonl, drive.json, portals/<name>.json) instead of live services; "
                "such a run reports fixture_pass, never pass."
            ),
        ] = None,
    ) -> None:
        os.environ[readonly.ENV] = "1"
        try:
            day = date.fromisoformat(today)
        except ValueError:
            raise MedbotError(f"live-check: --today must be a date as YYYY-MM-DD, not {today!r}") from None
        today = day.isoformat()
        home = Home(home_root())
        sources_name = "fixtures" if fixtures is not None else "live"
        context = Context(home, day, fixtures)
        lines = [
            run_entry(entry, context, sources_name)
            for entry in sorted(REGISTRY.values(), key=lambda entry: fr_number(entry.fr))
        ]
        failing = [str(line["fr"]) for line in lines if line["result"] == "fail"]
        summary: dict[str, object] = {
            "summary": True,
            "date": today,
            "sources": sources_name,
            "features": len(lines),
            "pass": sum(line["result"] == "pass" for line in lines),
            "fixture_pass": sum(line["result"] == "fixture_pass" for line in lines),
            "fail": len(failing),
            "failing": failing,
        }
        out = home.runs / "live" / today
        out.mkdir(parents=True, exist_ok=True)
        text = "".join(json.dumps(line) + "\n" for line in [*lines, summary])
        (out / "results.jsonl").write_text(text, encoding="utf-8")
        typer.echo(text, nl=False)
        if failing:
            raise typer.Exit(1)
