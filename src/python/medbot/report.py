import json
import re
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from medbot import ledger, pipeline, readonly
from medbot.home import Home, MedbotError, Profile
from medbot.ledger import Row
from medbot.oracles import check_ledger, check_packages

OLDER_THAN = timedelta(days=30)
STALE_AFTER = timedelta(days=30)
NOT_OWED = frozenset({"excluded_fsa_card", "ineligible", "declined"})
RUN_NAME = re.compile(r"[0-9]{8}T[0-9]{12}")


def money(amount_cents: int) -> str:
    return f"${amount_cents / 100:,.2f}"


def payer_for(home: Home, profile: Profile, draft_id: str) -> str:
    payer = str((pipeline.approval_file(home, draft_id) or {}).get("administrator", ""))
    return payer or profile.administrator


def candidates(rows: list[Row]) -> dict[str, Row]:
    return {str(row["charge_id"]): row for row in rows if row.get("event") in ("candidate", "excluded_fsa_card")}


def require_finished_run(home: Home) -> None:
    runs = sorted(path for path in home.runs.glob("*") if RUN_NAME.fullmatch(path.name)) if home.runs.is_dir() else []
    if not runs:
        raise MedbotError("no run has finished yet; run `medbot run` first")
    if not (runs[-1] / "report.json").is_file():
        raise MedbotError(
            f"the last run, runs/{runs[-1].name}, did not finish; fix what stopped it and run `medbot run` again"
        )


def unclaimed(rows: list[Row], today: date) -> tuple[int, list[Row]]:
    status = ledger.charge_status(rows)
    claimed = ledger.claimed_charges(rows)
    total = 0
    owed: list[Row] = []
    for charge_id, seen in candidates(rows).items():
        state = status.get(charge_id, seen)
        if state.get("event") in NOT_OWED or charge_id in claimed:
            continue
        if today - date.fromisoformat(str(seen["day"])) <= OLDER_THAN:
            continue
        total += int(seen["amount_cents"])
        owed.append(seen)
    return total, owed


def open_items(home: Home, profile: Profile, rows: list[Row], today: date) -> list[str]:
    seen = candidates(rows)
    items: list[str] = []
    for charge_id, state in ledger.charge_status(rows).items():
        charge = seen.get(charge_id)
        if charge is None:
            continue
        label = f"{charge['day']} {charge['merchant']} {money(int(charge['amount_cents']))}"
        if state.get("event") == "needs_user":
            items.append(
                f"- needs you: {label}: {state['reason']}. Add the EOB or receipt, or `medbot decline {charge_id}`."
            )
        if state.get("event") == "declined":
            items.append(f"- declined: {label}")
    for message_id, row in ledger.flagged_status_mail(rows).items():
        items.append(
            f"- needs you: status mail {message_id} ({row.get('day')} {row.get('subject')}): "
            f"{row['reason']}; no claim was changed. Read it and update the claim with the administrator, "
            f"then `medbot decline {message_id}`."
        )
    for draft_id, state in ledger.draft_status(rows).items():
        event = state.get("event")
        amount = money(int(state.get("amount_cents") or 0))
        if event == "approval_requested":
            items.append(f"- awaiting your approval: {draft_id} {amount}. `medbot approve {draft_id}` or `decline`.")
        elif event == "packaged":
            folder = home.outbox / draft_id
            items.append(
                f"- ready to upload: {draft_id} at {folder} to the {payer_for(home, profile, draft_id)} portal."
            )
        elif event == "submitted" and today - date.fromisoformat(str(state.get("day"))) > STALE_AFTER:
            items.append(f"- stale: {draft_id} submitted {state.get('day')} with no decision for 30 days.")
        elif event in ("needs_info", "denied"):
            items.append(f"- {event.replace('_', ' ')}: {draft_id}; read message {state.get('message_id')}.")
    return items


def write(
    home: Home, profile: Profile, run_dir: Path, rows: list[Row], today: date, extra: list[str] | None = None
) -> dict[str, Any]:
    total, _ = unclaimed(rows, today)
    violations = [*check_ledger(rows), *check_packages(home, rows)]
    items = [*open_items(home, profile, rows, today), *(extra or [])]
    lines = [f"Unclaimed FSA $ (older than 30 days): {money(total)}", f"Run: {today}", ""]
    lines += items or ["Nothing needs you."]
    if violations:
        lines += ["", "Ledger oracle violations:", *(f"- {v.oracle}: {v.evidence}" for v in violations)]
    text = "\n".join(lines) + "\n"
    summary: dict[str, Any] = {
        "unclaimed_fsa_usd_gt30d": total / 100,
        "open_items": len(items),
        "violations": [v.oracle for v in violations],
        "report": str(home.reports / "latest.md"),
    }
    if not readonly.allow("report", str(home.reports / "latest.md")):
        return summary
    try:
        home.reports.mkdir(parents=True, exist_ok=True)
        (home.reports / "latest.md").write_text(text, encoding="utf-8")
    except OSError as error:
        raise MedbotError(
            f"reports/latest.md: cannot write the report ({error.strerror or type(error).__name__}); "
            "move what is there aside and run again"
        ) from None
    (run_dir / "report.md").write_text(text, encoding="utf-8")
    (run_dir / "report.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary
