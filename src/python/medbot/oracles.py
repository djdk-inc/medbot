from dataclasses import dataclass

from medbot.ledger import Row, charge_ids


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
    closed: set[str] = set()
    submitted: dict[str, str] = {}
    found: list[Violation] = []
    for index, row in enumerate(rows):
        event = row.get("event")
        charges = charge_ids(row)
        if event == "drafted":
            for charge in charges:
                if charge in closed:
                    found.append(Violation("E2.1", f"row {index}: {row.get('draft_id')} drafts claimed {charge}"))
        if event == "submitted":
            for charge in charges:
                other = submitted.get(charge)
                if other is not None and other != str(row.get("draft_id")):
                    found.append(Violation("E2.1", f"row {index}: {charge} submitted on {other} and {row['draft_id']}"))
                submitted[charge] = str(row.get("draft_id"))
                closed.add(charge)
        if event == "excluded_fsa_card":
            closed.update(charges)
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
        *needs_prior(rows, frozenset({"packaged", "submitted", "paid"}), "approved", "E1.1"),
        *needs_prior(rows, frozenset({"approval_requested"}), "judge_pass", "E1.2"),
        *no_redraft(rows),
        *no_fsa_card_draft(rows),
    ]
