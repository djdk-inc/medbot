import json
from typing import Any

from medbot import ledger, pipeline
from medbot.home import Home, MedbotError
from medbot.ledger import Row


def pending(home: Home) -> list[dict[str, Any]]:
    rows = ledger.read(home.ledger)
    found: list[dict[str, Any]] = []
    for draft_id, state in ledger.draft_status(rows).items():
        if state.get("event") != "approval_requested":
            continue
        draft = json.loads((home.approvals / f"{draft_id}.json").read_text(encoding="utf-8"))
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


def requested(home: Home, draft_id: str) -> tuple[Row, Row]:
    state = ledger.draft_status(ledger.read(home.ledger)).get(draft_id)
    path = home.approvals / f"{draft_id}.json"
    if state is None or state.get("event") != "approval_requested" or not path.exists():
        raise MedbotError(f"no approval request open for {draft_id}")
    draft: Row = json.loads(path.read_text(encoding="utf-8"))
    body = {key: value for key, value in draft.items() if key not in ("draft_id", "draft_hash")}
    if ledger.digest(body) != state["draft_hash"]:
        raise MedbotError(f"{draft_id} changed after it was judged; it will be drafted again")
    return state, draft


def approve(home: Home, draft_id: str) -> None:
    try:
        state, draft = requested(home, draft_id)
    except MedbotError as error:
        raise MedbotError(f"no approval request open for {draft_id}") from error
    if not pipeline.backed(home, draft):
        raise MedbotError(f"no approval request open for {draft_id}")
    head = {"draft_id": draft_id, "draft_hash": state["draft_hash"], "charge_ids": state["charge_ids"]}
    ledger.append(home.ledger, [{**head, "event": "approved", "actor": "user"}])


def decline(home: Home, item: str) -> None:
    if item.startswith("D-"):
        state, draft = requested(home, item)
        head = {"draft_id": item, "draft_hash": state["draft_hash"], "charge_ids": state["charge_ids"]}
        rows = [{**head, "event": "rejected", "actor": "user"}]
        if ledger.claim_kind(draft) == "fsa":
            charges = set(ledger.charge_ids(state))
            for other_id, other in ledger.draft_status(ledger.read(home.ledger)).items():
                if (
                    other_id != item
                    and other.get("event") == "approval_requested"
                    and charges & set(ledger.charge_ids(other))
                ):
                    other_head = {
                        "draft_id": other_id,
                        "draft_hash": other["draft_hash"],
                        "charge_ids": other["charge_ids"],
                    }
                    rows.append({**other_head, "event": "rejected", "actor": "user"})
            rows.extend({"charge_id": c, "event": "declined", "actor": "user"} for c in ledger.charge_ids(state))
        ledger.append(home.ledger, rows)
        return
    rows = ledger.read(home.ledger)
    if item in {str(row.get("charge_id")) for row in rows}:
        ledger.append(home.ledger, [{"charge_id": item, "event": "declined", "actor": "user"}])
        return
    if item in ledger.flagged_status_mail(rows):
        ledger.append(home.ledger, [{"message_id": item, "event": "declined", "actor": "user"}])
        return
    raise MedbotError(f"no charge, draft or status mail named {item}")
