import json
import shutil
import sys
from datetime import date
from pathlib import Path
from typing import Annotated, Any

import typer

from medbot import (
    approvals,
    booking,
    cadence,
    dryrun,
    gmail,
    history,
    ledger,
    live,
    payers,
    pickups,
    pipeline,
    portal,
    providers,
    readonly,
    report,
    rx,
    sandbox,
    slots,
    visits,
)
from medbot.cleanse import scan_repo
from medbot.home import ROOT, MedbotError, config, home_root, load_profile, parse_day, resolve_home
from medbot.oracles import check_ledger, check_packages
from medbot.sources import read_charges, read_messages

app = typer.Typer(add_completion=False, no_args_is_help=True)


def emit(payload: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload) + "\n")


def day(value: str | None) -> date:
    return parse_day(value, "--today") if value else date.today()


@app.command()
def run(
    today: Annotated[str | None, typer.Option(help="Run as of this date (YYYY-MM-DD).")] = None,
    rx_file: Annotated[Path | None, typer.Option("--rx")] = None,
) -> None:
    home = resolve_home()
    run_dir = pipeline.start_run(home)
    as_of = day(today)
    status = rx_file if rx_file is not None else home.root / "rx" / "status.json"
    nudged = rx.nudge_lines(status, as_of) if rx_file is not None or status.is_file() else []
    rows = pipeline.run(home, as_of, run_dir)
    summary = report.write(home, load_profile(home), run_dir, rows, as_of, nudged)
    if not readonly.active():
        sys.stdout.write((home.reports / "latest.md").read_text(encoding="utf-8"))
    emit(summary)


@app.command()
def metric(today: Annotated[str | None, typer.Option()] = None) -> None:
    home = resolve_home()
    as_of = day(today)
    load_profile(home)
    read_charges(home)
    read_messages(home)
    report.require_finished_run(home)
    total, owed = report.unclaimed(ledger.read(home.ledger), as_of)
    emit({"unclaimed_fsa_usd_gt30d": total / 100, "charges": [row["charge_id"] for row in owed]})


@app.command()
def pending(as_json: Annotated[bool, typer.Option("--json")] = False) -> None:
    home = resolve_home()
    for draft_id in approvals.unreadable(home):
        sys.stderr.write(
            f"medbot: no approval request open for {draft_id}: its approval file changed, is gone or is unreadable "
            "since judging; the next run drafts it again\n"
        )
    items = approvals.pending(home)
    if not as_json:
        for item in items:
            sys.stdout.write(f"{item['draft_id']} {item['provider']} {item['date_of_service']} ${item['amount']:.2f}\n")
    emit({"pending": items})


@app.command()
def approve(draft_id: str) -> None:
    approvals.approve(resolve_home(), draft_id)
    sys.stdout.write(f"approved {draft_id}; the next run packages it\n")


@app.command()
def decline(item: str) -> None:
    rejected = approvals.decline(resolve_home(), item)
    sys.stdout.write(f"declined {item}\n" + "".join(f"rejected {draft_id}\n" for draft_id in rejected))


@app.command()
def check(as_json: Annotated[bool, typer.Option("--json")] = False) -> None:
    home = resolve_home()
    rows = ledger.read(home.ledger)
    violations = [*check_ledger(rows), *check_packages(home, rows)]
    if not as_json:
        for violation in violations:
            sys.stdout.write(f"{violation.oracle}: {violation.evidence}\n")
    emit({"violations": [{"oracle": v.oracle, "evidence": v.evidence} for v in violations]})
    if violations:
        raise typer.Exit(1)


@app.command("gmail-sync")
def gmail_sync(base_url: Annotated[str | None, typer.Option()] = None) -> None:
    settings = config()
    added = gmail.sync(resolve_home(), base_url or str(settings["gmail_base_url"]), str(settings["gmail_query"]))
    emit({"added": added})


@app.command()
def cleanse() -> None:
    extra: list[str] = []
    try:
        profile = load_profile(resolve_home())
        extra = [profile.person, *(p.name for p in profile.providers)]
    except MedbotError:
        extra = []
    found = scan_repo(ROOT, extra)
    emit({"personal_items": [{"kind": f.kind, "where": f.where} for f in found]})
    if found:
        raise typer.Exit(1)


@app.command()
def init() -> None:
    root = home_root()
    if readonly.active():
        raise MedbotError(f"read-only: init would create {root}; nothing was changed")
    if (root / "profile.toml").exists():
        raise MedbotError(f"data home {root} already has a profile.toml; nothing was changed")
    for name in ("charges", "mail", "secrets"):
        (root / name).mkdir(parents=True, exist_ok=True)
    (root / "secrets").chmod(0o700)
    shutil.copyfile(ROOT / "docs" / "profile.example.toml", root / "profile.toml")
    sys.stdout.write(
        f"created {root}\n"
        f"next: replace the sample values in {root / 'profile.toml'}\n"
        f"next: put card or bank exports in {root / 'charges'} as date,amount,merchant,card_last4,txn_id\n"
        f"next: put a Gmail read-only OAuth access token at {root / 'secrets' / 'gmail_token'}\n"
        "then: medbot gmail-sync && medbot run\n"
    )
    emit({"home": str(root)})


for module in (history, cadence, booking, portal, providers, pickups, dryrun, slots, visits, live, sandbox, payers, rx):
    module.register(app)


def main() -> None:
    try:
        app()
    except MedbotError as error:
        sys.stderr.write(f"medbot: {error}\n")
        raise SystemExit(1) from error
    finally:
        if readonly.active():
            emit({"read_only": True, "planned": readonly.planned()})
