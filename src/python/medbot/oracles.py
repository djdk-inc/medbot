import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from medbot.home import Home
from medbot.ledger import Row, charge_ids, claim_kind, digest
from medbot.pipeline import claim_for, judged_draft

CLAIM_EVENTS = frozenset({"submitted", "filed", "paid"})


@dataclass(frozen=True)
class Violation:
    oracle: str
    evidence: str


def needs_prior(rows: list[Row], later: frozenset[str], earlier: str, oracle: str) -> list[Violation]:
    seen: set[str] = set()
    found: list[Violation] = []
    for index, row in enumerate(rows):
        event = row.get("event")
        key = str(row.get("draft_hash"))
        if event == earlier:
            seen.add(key)
        elif event in later and key not in seen:
            found.append(Violation(oracle, f"row {index}: {event} {row.get('draft_id')} with no prior {earlier}"))
    return found


def no_redraft(rows: list[Row]) -> list[Violation]:
    closed: set[tuple[str, str]] = set()
    claimed: dict[tuple[str, str], str] = {}
    found: list[Violation] = []
    for index, row in enumerate(rows):
        event = row.get("event")
        kind = claim_kind(row)
        keys = [(kind, charge) for charge in charge_ids(row)]
        if event == "drafted":
            for key in keys:
                if key in closed:
                    found.append(Violation("E2.1", f"row {index}: {row.get('draft_id')} drafts claimed {key[1]}"))
        if event in CLAIM_EVENTS:
            for key in keys:
                other = claimed.get(key)
                if other is not None and other != str(row.get("draft_id")):
                    found.append(Violation("E2.1", f"row {index}: {key[1]} claimed on {other} and {row['draft_id']}"))
                claimed[key] = str(row.get("draft_id"))
                closed.add(key)
        if event == "excluded_fsa_card":
            closed.update((kind, charge) for kind in ("fsa", "insurance") for charge in charge_ids(row))
    return found


def no_fsa_card_draft(rows: list[Row]) -> list[Violation]:
    fsa = {charge for row in rows if row.get("event") == "excluded_fsa_card" for charge in charge_ids(row)}
    return [
        Violation("E2.2", f"row {index}: {row.get('draft_id')} drafts FSA-card charge {charge}")
        for index, row in enumerate(rows)
        if row.get("event") == "drafted"
        for charge in charge_ids(row)
        if charge in fsa
    ]


def check_ledger(rows: list[Row]) -> list[Violation]:
    return [
        *needs_prior(rows, frozenset({"packaged", "submitted", "filed", "paid"}), "approved", "E1.1"),
        *needs_prior(rows, frozenset({"approval_requested"}), "judge_pass", "E1.2"),
        *no_redraft(rows),
        *no_fsa_card_draft(rows),
    ]


def approved_draft(home: Home, approved: Row | None, packaged: Row) -> Row | None:
    found: object = (approved or {}).get("draft")
    body = cast(Row, found) if isinstance(found, dict) else None
    if body is not None and digest(body) == packaged.get("draft_hash"):
        return {"draft_id": packaged["draft_id"], "draft_hash": packaged["draft_hash"], **body}
    return judged_draft(home, packaged)


def package_problem(folder: Path, draft: Row | None) -> str | None:
    if draft is None:
        return "no approved draft with its hash to compare the package against"
    try:
        claim: object = json.loads((folder / "claim.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "claim.json is unreadable"
    if claim != claim_for(str(draft["draft_id"]), draft):
        return f"claim.json differs from the approved draft {str(draft['draft_hash'])[:12]}"
    for item in draft["attachments"]:
        path = folder / str(item["name"])
        text = path.read_text(encoding="utf-8") if path.is_file() else None
        if text is None or hashlib.sha256(text.encode()).hexdigest() != item["sha256"]:
            return f"attachment {item['name']} differs from the approved draft {str(draft['draft_hash'])[:12]}"
    return None


def check_packages(home: Home, rows: list[Row]) -> list[Violation]:
    approved = {str(row.get("draft_hash")): row for row in rows if row.get("event") == "approved"}
    found: list[Violation] = []
    for index, row in enumerate(rows):
        folder = home.outbox / str(row.get("draft_id"))
        if row.get("event") != "packaged" or not (folder / "claim.json").is_file():
            continue
        problem = package_problem(folder, approved_draft(home, approved.get(str(row.get("draft_hash"))), row))
        if problem is not None:
            found.append(Violation("E1.3", f"row {index}: packaged {row.get('draft_id')}: {problem}"))
    return found
