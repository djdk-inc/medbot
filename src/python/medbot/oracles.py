import hashlib
import os
import stat
from dataclasses import dataclass
from pathlib import Path

from medbot.home import Home
from medbot.ledger import Row, charge_ids, claim_kind, draft_status
from medbot.pipeline import approved_draft, claim_for, claim_text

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


def package_problem(folder: Path, draft: Row | None) -> str | None:
    if draft is None:
        return "no approved draft with its hash to compare the package against"
    where = f"outbox/{draft['draft_id']}"
    if folder.is_symlink():
        return f"{where} is a symlink, not the folder packaging wrote"
    try:
        handle = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return f"claim.json is missing from {where}"
    except OSError:
        return f"{where} is not the folder packaging wrote"
    try:
        return folder_problem(handle, where, draft)
    finally:
        os.close(handle)


def folder_problem(folder: int, where: str, draft: Row) -> str | None:
    approved = str(draft["draft_hash"])[:12]
    kind = entry_kind(folder, "claim.json")
    if kind == "missing":
        return f"claim.json is missing from {where}"
    if kind is not None:
        return f"claim.json in {where} is {kind}, not the file packaging wrote"
    found = entry_bytes(folder, "claim.json")
    if found is None:
        return "claim.json is unreadable"
    if found != claim_text(claim_for(str(draft["draft_id"]), draft)).encode():
        return f"claim.json differs from the approved draft {approved}"
    for item in draft["attachments"]:
        name = str(item["name"])
        kind = entry_kind(folder, name)
        if kind not in (None, "missing"):
            return f"attachment {name} in {where} is {kind}, not the file packaging wrote"
        data = entry_bytes(folder, name)
        if data is None or hashlib.sha256(data).hexdigest() != item["sha256"]:
            return f"attachment {name} differs from the approved draft {approved}"
    written = {"claim.json", *(str(item["name"]) for item in draft["attachments"])}
    with os.scandir(folder) as entries:
        extra = sorted(entry.name for entry in entries if entry.name not in written and not finder_file(entry))
    if extra:
        return f"{where} holds {', '.join(extra)}, which packaging did not write"
    return None


def finder_file(entry: os.DirEntry[str]) -> bool:
    return entry.name == ".DS_Store" and entry.is_file(follow_symlinks=False)


def entry_kind(folder: int, name: str) -> str | None:
    try:
        mode = os.stat(name, dir_fd=folder, follow_symlinks=False).st_mode
    except FileNotFoundError:
        return "missing"
    except OSError:
        return None
    if stat.S_ISLNK(mode):
        return "a symlink"
    return None if stat.S_ISREG(mode) else "not a regular file"


def entry_bytes(folder: int, name: str) -> bytes | None:
    try:
        handle = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(handle).st_mode):
            return None
        with os.fdopen(os.dup(handle), "rb") as stream:
            return stream.read()
    except OSError:
        return None
    finally:
        os.close(handle)


def check_packages(home: Home, rows: list[Row]) -> list[Violation]:
    approved = {str(row.get("draft_hash")): row for row in rows if row.get("event") == "approved"}
    awaiting = {draft_id for draft_id, state in draft_status(rows).items() if state.get("event") == "packaged"}
    found: list[Violation] = []
    for index, row in enumerate(rows):
        folder = home.outbox / str(row.get("draft_id"))
        if row.get("event") != "packaged":
            continue
        gone = not folder.is_symlink() and not os.path.lexists(folder / "claim.json")
        if gone and row.get("draft_id") not in awaiting:
            continue
        problem = package_problem(folder, approved_draft(home, approved.get(str(row.get("draft_hash"))), row))
        if problem is not None:
            found.append(Violation("E1.3", f"row {index}: packaged {row.get('draft_id')}: {problem}"))
    return found
