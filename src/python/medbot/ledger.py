import hashlib
import json
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from medbot import readonly
from medbot.home import JsonProblem, MedbotError, kind_of, strict_json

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
TEXT_FIELDS = ("event", "draft_id", "draft_hash", "charge_id", "message_id", "claim_kind")


def canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def digest(value: object) -> str:
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def parsed_row(path: Path, number: int, line: bytes) -> Row:
    where = f"{path.name}: line {number} is not valid"
    kept = "fix or remove that line by hand; medbot left the ledger as it is"
    try:
        found: object = strict_json(line.decode("utf-8"))
    except UnicodeDecodeError:
        raise MedbotError(f"{where} UTF-8; {kept}") from None
    except JsonProblem as error:
        raise MedbotError(f"{where} JSON ({error}); {kept}") from None
    if not isinstance(found, dict):
        raise MedbotError(f"{where}: a ledger row is a JSON object, not {type(found).__name__}; {kept}")
    row = cast(Row, found)
    problem = field_problem(row)
    if problem is not None:
        raise MedbotError(f"{where} as a ledger row: {problem}; {kept}")
    return row


def field_problem(row: Row) -> str | None:
    for key in TEXT_FIELDS:
        if key in row and not isinstance(row[key], str):
            return f"{key} is {kind_of(row[key], 'an object')} (expected a string)"
    amount: object = row.get("amount_cents")
    if isinstance(amount, bool) or not isinstance(amount, int | None):
        return f"amount_cents is {kind_of(amount, 'an object')} (expected a whole number of cents or null)"
    if "charge_ids" not in row:
        return None
    found: object = row["charge_ids"]
    if not isinstance(found, list):
        return f"charge_ids is {kind_of(found, 'an object')} (expected an array of strings)"
    if not all(isinstance(item, str) for item in cast(list[object], found)):
        return "charge_ids holds something other than strings (expected an array of strings)"
    return None


def read(path: Path) -> list[Row]:
    if not path.exists():
        return []
    lines = path.read_bytes().splitlines()
    return [parsed_row(path, number, line) for number, line in enumerate(lines, start=1) if line.strip()]


def ends_open(path: Path) -> bool:
    if not path.is_file() or path.stat().st_size == 0:
        return False
    with path.open("rb") as handle:
        handle.seek(-1, 2)
        return handle.read(1) != b"\n"


def append(path: Path, rows: Iterable[Row]) -> None:
    stamped = [{"ts": datetime.now(UTC).isoformat(), **row} for row in rows]
    if not stamped or not readonly.allow("ledger_append", str(path)):
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    lead = "\n" if ends_open(path) else ""
    with path.open("a", encoding="utf-8") as handle:
        handle.write(lead + "".join(json.dumps(row, sort_keys=True) + "\n" for row in stamped))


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
