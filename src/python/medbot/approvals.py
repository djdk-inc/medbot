from typing import Any

from medbot import ledger, pipeline
from medbot.home import Home, MedbotError
from medbot.ledger import Row


def waiting(home: Home) -> list[tuple[str, Row | None]]:
    return [
        (draft_id, pipeline.judged_draft(home, state))
        for draft_id, state in ledger.draft_status(ledger.read(home.ledger)).items()
        if state.get("event") == "approval_requested"
    ]


def unreadable(home: Home) -> list[str]:
    return [draft_id for draft_id, draft in waiting(home) if draft is None]


def pending(home: Home) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for draft_id, draft in waiting(home):
        if draft is None:
            continue
        found.append(
            {
                "draft_id": draft_id,
                "claim_kind": draft.get("claim_kind", "fsa"),
                "charge_ids": draft["charge_ids"],
                "provider": draft["provider"],
                "date_of_service": draft["date_of_service"],
                "amount": draft["amount_cents"] / 100,
            }
        )
    return found


def open_request(home: Home, draft_id: str) -> Row:
    state = ledger.draft_status(ledger.read(home.ledger)).get(draft_id)
    if state is None or state.get("event") != "approval_requested":
        raise MedbotError(f"no approval request open for {draft_id}")
    return state


def requested(home: Home, draft_id: str) -> tuple[Row, Row]:
    state = open_request(home, draft_id)
    draft = pipeline.judged_draft(home, state)
    if draft is None:
        raise MedbotError(f"no approval request open for {draft_id}")
    return state, draft


def approve(home: Home, draft_id: str) -> None:
    state, draft = requested(home, draft_id)
    if not pipeline.backed(home, draft):
        raise MedbotError(f"no approval request open for {draft_id}")
    head = {"draft_id": draft_id, "draft_hash": state["draft_hash"], "charge_ids": state["charge_ids"]}
    approved = {"event": "approved", "actor": "user", "draft": pipeline.draft_body(draft)}
    ledger.append(home.ledger, [{**head, **approved}])


def rejection(draft_id: str, state: Row) -> Row:
    head = {"draft_id": draft_id, "draft_hash": state["draft_hash"], "charge_ids": state["charge_ids"]}
    return {**head, "event": "rejected", "actor": "user"}


def unfiled_on(rows: list[Row], charges: set[str], skip: str) -> list[Row]:
    return [
        rejection(draft_id, state)
        for draft_id, state in ledger.draft_status(rows).items()
        if draft_id != skip and state.get("event") in ledger.UNFILED and charges & set(ledger.charge_ids(state))
    ]


def left_claim(rows: list[Row], charge: str) -> tuple[str, str] | None:
    left = {str(row["draft_id"]) for row in rows if row.get("event") in ledger.LEFT and "draft_id" in row}
    for draft_id, state in ledger.draft_status(rows).items():
        if draft_id in left and charge in ledger.charge_ids(state):
            return draft_id, str(state.get("event")).replace("_", " ")
    return None


def decline(home: Home, item: str) -> list[str]:
    rows = ledger.read(home.ledger)
    if item.startswith("D-"):
        state = open_request(home, item)
        new = [rejection(item, state)]
        if ledger.claim_kind(state if "claim_kind" in state else pipeline.judged_draft(home, state) or {}) == "fsa":
            charges = ledger.charge_ids(state)
            new.extend(unfiled_on(rows, set(charges), item))
            new.extend({"charge_id": c, "event": "declined", "actor": "user"} for c in charges)
        ledger.append(home.ledger, new)
        return [str(row["draft_id"]) for row in new[1:] if "draft_id" in row]
    if item in {str(row.get("charge_id")) for row in rows}:
        left = left_claim(rows, item)
        if left is not None:
            raise MedbotError(
                f"{item} is on claim {left[0]}, already {left[1]}; a claim that has left cannot be declined"
            )
        new = [*unfiled_on(rows, {item}, ""), {"charge_id": item, "event": "declined", "actor": "user"}]
        ledger.append(home.ledger, new)
        return [str(row["draft_id"]) for row in new if "draft_id" in row]
    if item in ledger.flagged_status_mail(rows):
        ledger.append(home.ledger, [{"message_id": item, "event": "declined", "actor": "user"}])
        return []
    raise MedbotError(f"no charge, draft or status mail named {item}")
