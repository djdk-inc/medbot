import hashlib
import json
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from medbot import readonly

Row = dict[str, Any]

CHARGE_EVENTS = frozenset({"candidate", "excluded_fsa_card", "ineligible", "needs_user", "declined"})
DRAFT_EVENTS = frozenset(
    {
        "drafted",
        "judge_pass",
        "judge_fail",
        "approval_requested",
        "approved",
        "rejected",
        "packaged",
        "submitted",
        "paid",
        "denied",
        "needs_info",
        "filed",
        "source_changed",
    }
)
CLAIMED = frozenset({"submitted", "filed", "paid"})


def canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def digest(value: object) -> str:
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def read(path: Path) -> list[Row]:
    if not path.exists():
        return []
    lines = path.read_text(encoding="utf-8").splitlines()
    return [cast(Row, json.loads(line)) for line in lines if line.strip()]


def append(path: Path, rows: Iterable[Row]) -> None:
    stamped = [{"ts": datetime.now(UTC).isoformat(), **row} for row in rows]
    if not stamped or not readonly.allow("ledger_append", str(path)):
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write("".join(json.dumps(row, sort_keys=True) + "\n" for row in stamped))


def charge_ids(row: Row) -> list[str]:
    if "charge_ids" in row:
        return [str(item) for item in cast(list[Any], row["charge_ids"])]
    if "charge_id" in row:
        return [str(row["charge_id"])]
    return []


def charge_status(rows: list[Row]) -> dict[str, Row]:
    latest: dict[str, Row] = {}
    for row in rows:
        for charge in charge_ids(row):
            if latest.get(charge, {}).get("event") == "declined":
                continue
            latest[charge] = row
    return latest


def flagged_status_mail(rows: list[Row]) -> dict[str, Row]:
    flagged: dict[str, Row] = {}
    for row in rows:
        if "message_id" not in row or "draft_id" in row:
            continue
        if row.get("event") == "needs_user":
            flagged[str(row["message_id"])] = row
        elif row.get("event") == "declined":
            flagged.pop(str(row["message_id"]), None)
    return flagged


def draft_status(rows: list[Row]) -> dict[str, Row]:
    latest: dict[str, Row] = {}
    for row in rows:
        if row.get("event") in DRAFT_EVENTS and "draft_id" in row:
            latest[str(row["draft_id"])] = row
    return latest


def claim_kind(row: Row) -> str:
    return str(row.get("claim_kind", "fsa"))


def claimed_charges(rows: list[Row]) -> set[str]:
    return {
        charge for row in rows if row.get("event") in CLAIMED and claim_kind(row) == "fsa" for charge in charge_ids(row)
    }
