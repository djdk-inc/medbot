from dataclasses import dataclass

from medbot.ledger import Row, charge_ids, claim_kind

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
