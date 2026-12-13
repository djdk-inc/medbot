import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, cast

from medbot import attachments, ledger, readonly
from medbot.eligibility import category_for, classify, is_refund, looks_medical
from medbot.extract import (
    Document,
    claim_status,
    extract,
    is_status_sender,
    named_persons,
    person_words,
    service_day,
    unreadable,
)
from medbot.home import ROOT, Home, MedbotError, Profile, load_profile
from medbot.ledger import Row
from medbot.reconcile import MATCH_WINDOW_DAYS, anchor, reconcile
from medbot.sources import (
    AttachmentRef,
    Charge,
    Message,
    UndatedMessage,
    merchant_key,
    normalize,
    provider_for,
    read_charges,
    read_mail,
    read_messages,
)
from medbot.splits import MAX_WAYS, Visit, paid_for, settle, ways

SERVICE_WINDOW_BEFORE = timedelta(days=120)
SERVICE_WINDOW_AFTER = timedelta(days=7)
UNREADABLE_BEFORE = timedelta(days=7)
UNREADABLE_AFTER = timedelta(days=120)
JUDGE_ORACLES = ["E3.1", "E4.1", "EJ.D"]
UNDATED_SHOWN = 40


@dataclass(frozen=True)
class Context:
    home: Home
    profile: Profile
    today: date
    run_dir: Path
    documents: list[Document]
    undated: list[UndatedMessage] = field(default_factory=list[UndatedMessage])


def unbilled(profile: Profile, doc: Document) -> bool:
    return (
        doc.kind == "eob" and not doc.provider_billed and bool(profile.insurance_payer) and doc.billed_cents is not None
    )


def charged_amount(profile: Profile, doc: Document) -> int | None:
    return doc.billed_cents if unbilled(profile, doc) else doc.amount_cents


def documents_for(context: Context, charge: Charge, provider: str | None, taken: set[str]) -> list[Document]:
    earliest = charge.day - SERVICE_WINDOW_BEFORE
    latest = charge.day + SERVICE_WINDOW_AFTER
    found: list[Document] = []
    for doc in context.documents:
        if doc.kind not in ("eob", "receipt") or doc.service_day is None or doc.sha256 in taken:
            continue
        if not earliest <= doc.service_day <= latest:
            continue
        same_provider = provider is not None and doc.names_provider(provider)
        unknown_provider_same_amount = provider is None and charged_amount(context.profile, doc) == charge.amount_cents
        if same_provider or unknown_provider_same_amount:
            found.append(doc)
    found.sort(
        key=lambda doc: (
            charged_amount(context.profile, doc) != charge.amount_cents,
            abs(((doc.service_day or charge.day) - charge.day).days),
            doc.kind != "eob",
        )
    )
    return found


def unreadable_for(context: Context, charge: Charge, provider: str | None) -> list[Document]:
    names = [merchant_key(charge.merchant)]
    for known in context.profile.providers:
        if known.name == provider:
            names = [known.name, *known.aliases]
    keys = [key for key in (normalize(name) for name in names) if key]
    earliest = charge.day - UNREADABLE_BEFORE
    latest = charge.day + UNREADABLE_AFTER
    return [
        doc
        for doc in context.documents
        if doc.kind == "unreadable"
        and earliest <= doc.received <= latest
        and any(key in normalize(doc.text) for key in keys)
    ]


def claimable(profile: Profile, service: date, today: date) -> bool:
    in_year = profile.plan_year_start <= service <= profile.plan_year_end
    return in_year and today <= profile.plan_year_end + timedelta(days=profile.runout_days)


def build_draft(context: Context, charges: list[Charge], provider: str, category: str, doc: Document, kind: str) -> Row:
    insurance = kind == "insurance"
    body: Row = {
        "claim_kind": kind,
        "charge_ids": [charge.charge_id for charge in charges],
        "provider": provider,
        "category": category,
        "date_of_service": str(doc.service_day),
        "amount_cents": doc.billed_cents if insurance else doc.amount_cents,
        "participant": context.profile.person,
        "administrator": context.profile.insurance_payer if insurance else context.profile.administrator,
        "attachments": [{"name": doc.name, "sha256": doc.sha256, "kind": doc.kind}],
    }
    draft_hash = ledger.digest(body)
    return {"draft_id": "D-" + draft_hash[:12], "draft_hash": draft_hash, **body}


def run_judge(context: Context, draft: Row, doc: Document) -> dict[str, Any]:
    payload = {
        "draft": draft,
        "documents": [{"name": doc.name, "kind": doc.kind, "text": doc.text, "sha256": doc.sha256}],
        "oracles": JUDGE_ORACLES,
    }
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src" / "python")}
    process = subprocess.Popen(
        [sys.executable, "-m", "medbot.judge"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    out, err = process.communicate(json.dumps(payload))
    lines = out.strip().splitlines()
    verdict: dict[str, Any] = (
        json.loads(lines[-1]) if lines else {"verdict": "REFUSED", "error": err.strip() or "judge printed nothing"}
    )
    record = {"input": payload, "output": verdict, "judge_pid": process.pid, "producer_pid": os.getpid()}
    path = context.run_dir / "judge" / f"{draft['draft_id']}.json"
    if not readonly.allow("judge_record", str(path)):
        return verdict
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return verdict


def judged_rows(context: Context, draft: Row, doc: Document, charges: list[Charge]) -> list[Row]:
    head = {
        "draft_id": draft["draft_id"],
        "draft_hash": draft["draft_hash"],
        "charge_ids": draft["charge_ids"],
        "claim_kind": draft["claim_kind"],
    }
    documents = [str(item["sha256"]) for item in draft["attachments"]]
    rows: list[Row] = [{**head, "event": "drafted", "amount_cents": draft["amount_cents"], "documents": documents}]
    verdict = run_judge(context, draft, doc)
    if verdict.get("verdict") == "PASS":
        approval = context.home.approvals / f"{draft['draft_id']}.json"
        if readonly.allow("approval_request", str(approval)):
            approval.parent.mkdir(parents=True, exist_ok=True)
            approval.write_text(json.dumps(draft, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        rows.append({**head, "event": "judge_pass"})
        rows.append({**head, "event": "approval_requested", "amount_cents": draft["amount_cents"]})
        return rows
    defects = verdict.get("defects") or [{"oracle": "EJ", "expected": "a verdict", "actual": verdict.get("error")}]
    rows.append({**head, "event": "judge_fail", "defects": defects})
    named = "; ".join(f"{d['oracle']} expected {d['expected']}, actual {d['actual']}" for d in defects)
    rows.extend({"charge_id": c.charge_id, "event": "needs_user", "reason": f"judge: {named}"} for c in charges)
    return rows


def evaluate(context: Context, charge: Charge, drafted: set[str], taken: set[str]) -> list[Row]:
    match = provider_for(context.profile, charge.merchant)
    provider, known_category = match if match else (None, None)
    category = category_for(charge.merchant, known_category)
    verdict = classify(charge.merchant, known_category)
    if verdict == "ineligible":
        return [{"charge_id": charge.charge_id, "event": "ineligible", "reason": f"category {category}"}]
    docs = documents_for(context, charge, provider, taken)
    if verdict == "needs_user" or category is None:
        return [
            {
                "charge_id": charge.charge_id,
                "event": "needs_user",
                "reason": "eligibility unknown: not a known provider",
            }
        ]
    matching = [doc for doc in docs if charged_amount(context.profile, doc) == charge.amount_cents]
    lost = unreadable_for(context, charge, provider)
    if not matching and lost:
        reason = f"unreadable attachment {lost[0].attachment}"
        return [{"charge_id": charge.charge_id, "event": "needs_user", "reason": reason}]
    if not docs:
        reason = "no documentation (EOB or itemized receipt) found in mail"
        return [{"charge_id": charge.charge_id, "event": "needs_user", "reason": reason}]
    doc = docs[0]
    if charged_amount(context.profile, doc) != charge.amount_cents:
        documented = charged_amount(context.profile, doc) or 0
        reason = f"amount differs: charge ${charge.amount_cents / 100:.2f}, documented ${documented / 100:.2f}"
        return [{"charge_id": charge.charge_id, "event": "needs_user", "reason": reason}]
    service = doc.service_day or charge.day
    if not claimable(context.profile, service, context.today):
        reason = f"date of service {service} is outside the claimable plan year"
        return [{"charge_id": charge.charge_id, "event": "needs_user", "reason": reason}]
    return drafts_for(context, [charge], provider or doc.provider or charge.merchant, category, doc, drafted)


def drafts_for(
    context: Context, charges: list[Charge], provider: str, category: str, doc: Document, drafted: set[str]
) -> list[Row]:
    kinds = ["insurance", "fsa"] if unbilled(context.profile, doc) else ["fsa"]
    rows: list[Row] = []
    for kind in kinds:
        draft = build_draft(context, charges, provider, category, doc, kind)
        if draft["draft_hash"] not in drafted:
            rows.extend(judged_rows(context, draft, doc, charges))
    return [*(r for r in rows if r["event"] != "needs_user"), *(r for r in rows if r["event"] == "needs_user")]


def own_document(context: Context, charge: Charge, provider: str, owners: dict[str, set[str]]) -> Document | None:
    taken = {sha for sha, charge_ids in owners.items() if charge_ids - {charge.charge_id}}
    docs = documents_for(context, charge, provider, taken)
    return next((doc for doc in docs if charged_amount(context.profile, doc) == charge.amount_cents), None)


def visit_rank(visit: Visit) -> tuple[int, bool]:
    first_paid = min(charge.day for charge in visit.charges)
    return abs(((visit.doc.service_day or first_paid) - first_paid).days), visit.doc.kind != "eob"


def dateless(doc: Document) -> bool:
    return service_day(doc.text) is None


def near_day(day: date, days: set[date]) -> bool:
    return any(abs((day - other).days) <= MATCH_WINDOW_DAYS for other in days)


def same_visit(doc: Document, doc_days: set[date], other: Document, other_days: set[date], provider: str) -> bool:
    if not doc.names_provider(provider) or doc.service_day is None or other.service_day is None:
        return False
    if dateless(other) and not dateless(doc):
        return paid_for(other, doc.service_day) and near_day(other.service_day, doc_days)
    if dateless(doc) and not dateless(other):
        return paid_for(doc, other.service_day) and near_day(doc.service_day, other_days)
    return doc.service_day == other.service_day


def alike(doc: Document, other: Document) -> bool:
    if doc.service_day is None or other.service_day is None:
        return False
    if dateless(doc) and not dateless(other):
        return paid_for(doc, other.service_day)
    if dateless(other) and not dateless(doc):
        return paid_for(other, doc.service_day)
    return doc.service_day == other.service_day


def one_per_visit(found: list[Visit]) -> list[Visit]:
    clusters: list[list[Visit]] = []
    for visit in sorted(found, key=lambda visit: dateless(visit.doc)):
        home = next(
            (cluster for cluster in clusters if any(alike(visit.doc, other.doc) for other in cluster)),
            None,
        )
        if home is None:
            clusters.append([visit])
        else:
            home.append(visit)
    return [min(cluster, key=visit_rank) for cluster in clusters]


def paid_days(charge_ids: set[str], known: dict[str, Row]) -> set[date]:
    return {date.fromisoformat(str(known[charge_id]["day"])) for charge_id in charge_ids if charge_id in known}


@dataclass(frozen=True)
class Splits:
    visits: dict[str, Visit]
    tangled: dict[str, str]
    covered: dict[str, Row]


def split_visits(context: Context, charges: list[Charge], owners: dict[str, set[str]], known: dict[str, Row]) -> Splits:
    pool: list[tuple[Charge, str, str]] = []
    spoken_for: list[tuple[Document, set[date], str, int | None]] = []
    for charge in charges:
        match = provider_for(context.profile, charge.merchant)
        if match is None or classify(charge.merchant, match[1]) != "eligible":
            continue
        own = own_document(context, charge, match[0], owners)
        if own is None:
            pool.append((charge, match[0], match[1]))
        else:
            spoken_for.append((own, {charge.day}, match[0], charged_amount(context.profile, own)))
    claimed = [
        (
            doc,
            owners[doc.sha256],
            {date.fromisoformat(str(known[cid]["day"])) for cid in owners[doc.sha256] if cid in known},
        )
        for doc in context.documents
        if owners.get(doc.sha256)
    ]

    by_parts: dict[frozenset[str], list[Visit]] = {}
    covers: dict[frozenset[str], tuple[Visit, frozenset[str]]] = {}
    flooded: set[str] = set()
    for doc in context.documents:
        target = charged_amount(context.profile, doc)
        if doc.kind not in ("eob", "receipt") or doc.service_day is None or target is None:
            continue
        for provider, category in {(p, c) for _, p, c in pool}:
            if not doc.names_provider(provider):
                continue
            near = [ch for ch, p, _ in pool if p == provider and paid_for(doc, ch.day)]
            combos = ways(target, near)
            if len(combos) > MAX_WAYS:
                flooded.add(doc.sha256)
            for combo in combos:
                ids = frozenset(charge.charge_id for charge in combo)
                days = {charge.day for charge in combo}
                parts = tuple(sorted(combo, key=lambda charge: (charge.day, charge.charge_id)))
                visit = Visit(doc, parts, provider, category)
                if any(
                    other.sha256 == doc.sha256 or (amount == target and same_visit(doc, days, other, own, provider))
                    for other, own, provider, amount in spoken_for
                ):
                    continue
                holders: list[str] = [
                    charge_id
                    for other, holder, held in claimed
                    if holder - ids
                    and (
                        other.sha256 == doc.sha256
                        or (
                            charged_amount(context.profile, other) == target
                            and same_visit(doc, days, other, held, provider)
                        )
                    )
                    for charge_id in holder
                ]
                if holders:
                    mailed = frozenset(holders)
                    if all(str(known.get(cid, {}).get("source_txn_id", "-")) == "" for cid in mailed):
                        covers.setdefault(ids, (visit, mailed))
                    continue
                by_parts.setdefault(ids, []).append(visit)
    options = [visit for found in by_parts.values() for visit in one_per_visit(found)]
    sure, unsure = settle(options, frozenset(flooded))
    twins = twin_visits(context, sure)
    sure = [visit for visit in sure if visit not in twins]
    unsure = [*unsure, *twins]
    visits = {charge.charge_id: visit for visit in sure for charge in visit.charges}
    tangled: dict[str, str] = {}
    for visit in sorted(unsure, key=lambda visit: -(charged_amount(context.profile, visit.doc) or 0)):
        amount = (charged_amount(context.profile, visit.doc) or 0) / 100
        reason = f"split payments: charges at {visit.provider} add up to the documented ${amount:.2f} more than one way"
        tangled.update({charge.charge_id: reason for charge in visit.charges if charge.charge_id not in visits})
    covered: dict[str, Row] = {}
    lone = [
        entry
        for entry in covers.values()
        if sum(not entry[0].charge_ids.isdisjoint(o[0].charge_ids) for o in covers.values()) == 1
    ]
    for visit, mailed in lone:
        if visit.charge_ids & (set(visits) | set(tangled)):
            continue
        reason = f"split payments: this visit at {visit.provider} is already claimed through its receipt"
        for charge in visit.charges:
            covered[charge.charge_id] = {
                "charge_id": charge.charge_id,
                "event": "covered",
                "covered_by": sorted(mailed),
                "reason": reason,
            }
    return Splits(visits, tangled, covered)


def twin_visits(context: Context, sure: list[Visit]) -> list[Visit]:
    twins: list[Visit] = []
    for index, visit in enumerate(sure):
        for other in sure[index + 1 :]:
            if (
                visit.provider == other.provider
                and visit.doc.sha256 != other.doc.sha256
                and charged_amount(context.profile, visit.doc) == charged_amount(context.profile, other.doc)
                and same_visit(
                    visit.doc,
                    {charge.day for charge in visit.charges},
                    other.doc,
                    {charge.day for charge in other.charges},
                    visit.provider,
                )
            ):
                twins.extend(item for item in (visit, other) if item not in twins)
    return twins


def evaluate_visit(context: Context, visit: Visit, drafted: set[str]) -> list[Row]:
    service = visit.doc.service_day or visit.charges[0].day
    if not claimable(context.profile, service, context.today):
        reason = f"date of service {service} is outside the claimable plan year"
        return [{"charge_id": charge.charge_id, "event": "needs_user", "reason": reason} for charge in visit.charges]
    return drafts_for(context, list(visit.charges), visit.provider, visit.category, visit.doc, drafted)


def document_owners(context: Context, rows: list[Row]) -> dict[str, set[str]]:
    owners: dict[str, set[str]] = {}
    for row in rows:
        if row.get("event") != "drafted":
            continue
        shas = [str(sha) for sha in row.get("documents", [])]
        saved = approval_file(context.home, str(row["draft_id"]))
        if not shas and saved is not None:
            shas = [str(item["sha256"]) for item in saved.get("attachments", [])]
        for sha in shas:
            owners.setdefault(sha, set()).update(ledger.charge_ids(row))
    return owners


def candidates(context: Context, rows: list[Row]) -> list[Charge]:
    charges = anchor(context.profile, reconcile(context.profile, read_charges(context.home), context.documents), rows)
    return [
        charge
        for charge in sorted(charges, key=lambda item: item.day)
        if (provider_for(context.profile, charge.merchant) is not None or looks_medical(charge.merchant))
        and not is_refund(charge.merchant, charge.amount_cents)
    ]


def require_tied(context: Context, rows: list[Row], missing: list[tuple[Document, AttachmentRef]]) -> None:
    if not missing:
        return
    lost: set[int] = set()
    for charge in candidates(context, rows):
        match = provider_for(context.profile, charge.merchant)
        lost |= {id(doc) for doc in unreadable_for(context, charge, match[0] if match else None)}
    for doc, ref in missing:
        if id(doc) not in lost:
            raise MedbotError(
                f"mail message {doc.message_id}: attachment {ref.name} at {ref.path} is not a file under "
                f"{context.home.mail.parent} or {context.home.root}, and the mail names no charge's provider"
            )


def approval_file(home: Home, draft_id: str) -> Row | None:
    try:
        found: object = json.loads((home.approvals / f"{draft_id}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return cast(Row, found) if isinstance(found, dict) else None


def draft_body(draft: Row) -> Row:
    return {key: value for key, value in draft.items() if key not in ("draft_id", "draft_hash")}


def judged_draft(home: Home, state: Row) -> Row | None:
    draft = approval_file(home, str(state["draft_id"]))
    if draft is None:
        return None
    return draft if ledger.digest(draft_body(draft)) == state["draft_hash"] else None


def approved_draft(home: Home, approved: Row | None, state: Row) -> Row | None:
    found: object = (approved or {}).get("draft")
    body = cast(Row, found) if isinstance(found, dict) else None
    if body is not None and ledger.digest(body) == state.get("draft_hash"):
        return {"draft_id": state["draft_id"], "draft_hash": state["draft_hash"], **body}
    return judged_draft(home, state)


def stale_requests(context: Context, rows: list[Row]) -> dict[str, list[str]]:
    return {
        str(state["draft_hash"]): ledger.charge_ids(state)
        for state in ledger.draft_status(rows).values()
        if state.get("event") in ("approval_requested", "approved") and judged_draft(context.home, state) is None
    }


def redrafted(result: list[Row], stale: set[str]) -> list[Row]:
    kept = [row for row in result if row.get("draft_hash") in stale]
    failed = any(row["event"] == "judge_fail" for row in kept)
    return [*kept, *(row for row in result if failed and row["event"] == "needs_user")]


def find(context: Context, rows: list[Row]) -> list[Row]:
    status = ledger.charge_status(rows)
    stale = stale_requests(context, rows)
    stale_charges = {charge_id for charge_ids in stale.values() for charge_id in charge_ids}
    drafted = {str(row["draft_hash"]) for row in rows if row.get("event") == "drafted"} - set(stale)
    new: list[Row] = []
    owners = document_owners(context, rows)
    waiting: list[Charge] = []
    for charge in candidates(context, rows):
        current = status.get(charge.charge_id)
        if current is None:
            seen = {"charge_id": charge.charge_id, "source_txn_id": charge.txn_id, "merchant": charge.merchant}
            seen |= {"amount_cents": charge.amount_cents, "day": str(charge.day)}
            if charge.card_last4 in context.profile.fsa_cards:
                new.append({**seen, "event": "excluded_fsa_card"})
                continue
            new.append({**seen, "event": "candidate"})
        elif current.get("event") != "needs_user":
            if charge.charge_id not in stale_charges or current.get("event") == "declined":
                continue
            taken = {sha for sha, charge_ids in owners.items() if charge_ids - {charge.charge_id}}
            new.extend(redrafted(evaluate(context, charge, drafted, taken), set(stale)))
            continue
        waiting.append(charge)
    known = {str(row["charge_id"]): row for row in rows if row.get("event") == "candidate"}
    splits = split_visits(context, waiting, owners, known)
    visits, tangled = splits.visits, splits.tangled
    for visit in set(visits.values()):
        owners.setdefault(visit.doc.sha256, set()).update(visit.charge_ids)
    seen_visits: set[str] = set()
    for charge in waiting:
        visit = visits.get(charge.charge_id)
        if charge.charge_id in splits.covered:
            result = [splits.covered[charge.charge_id]]
        elif visit is not None:
            if visit.charges[0].charge_id in seen_visits:
                continue
            seen_visits.add(visit.charges[0].charge_id)
            result = evaluate_visit(context, visit, drafted)
        elif charge.charge_id in tangled:
            result = [{"charge_id": charge.charge_id, "event": "needs_user", "reason": tangled[charge.charge_id]}]
        else:
            taken = {sha for sha, charge_ids in owners.items() if charge_ids - {charge.charge_id}}
            result = evaluate(context, charge, drafted, taken)
        for row in result:
            for sha in row.get("documents", []):
                owners.setdefault(str(sha), set()).update(ledger.charge_ids(row))
        new.extend(row for row in result if not repeated(row, status))
    return new


def claim_for(draft_id: str, draft: Row) -> Row:
    return {
        "draft_id": draft_id,
        "claim_kind": draft.get("claim_kind", "fsa"),
        "payer": draft["administrator"],
        "administrator": draft["administrator"],
        "participant": draft["participant"],
        "provider": draft["provider"],
        "date_of_service": draft["date_of_service"],
        "amount": draft["amount_cents"] / 100,
        "expense_type": draft["category"],
        "attachments": [str(item["name"]) for item in draft["attachments"]],
    }


def claim_text(claim: Row) -> str:
    return json.dumps(claim, indent=2) + "\n"


def repeated(row: Row, status: dict[str, Row]) -> bool:
    current = status.get(str(row.get("charge_id")))
    return (
        row.get("event") == "needs_user"
        and current is not None
        and current.get("event") == "needs_user"
        and current.get("reason") == row.get("reason")
    )


def package(context: Context, rows: list[Row]) -> list[Row]:
    approved = {str(row["draft_hash"]) for row in rows if row.get("event") == "approved"}
    passed = {str(row["draft_hash"]) for row in rows if row.get("event") == "judge_pass"}
    packaged = {str(row["draft_id"]) for row in rows if row.get("event") == "packaged"}
    new: list[Row] = []
    for draft_id, row in ledger.draft_status(rows).items():
        if row.get("event") != "approved" or draft_id in packaged:
            continue
        draft_hash = str(row["draft_hash"])
        if draft_hash not in approved or draft_hash not in passed:
            continue
        draft = judged_draft(context.home, row)
        if draft is None:
            continue
        folder = context.home.outbox / draft_id
        if not readonly.allow("package_claim", str(folder)):
            continue
        folder.mkdir(parents=True, exist_ok=True)
        for attachment in draft["attachments"]:
            doc = next(d for d in context.documents if d.sha256 == attachment["sha256"])
            (folder / str(attachment["name"])).write_bytes(doc.text.encode("utf-8"))
        claim = claim_for(draft_id, draft)
        (folder / "claim.json").write_bytes(claim_text(claim).encode("utf-8"))
        head = {"draft_id": draft_id, "draft_hash": draft_hash, "charge_ids": row["charge_ids"]}
        head["claim_kind"] = draft.get("claim_kind", "fsa")
        new.append({**head, "event": "packaged", "outbox": str(folder)})
    return new


def claims_word(count: int) -> str:
    return "1 claim" if count == 1 else f"{count} claims"


SELF_WORDS = frozenset(
    {"self", "you", "yourself", "employee", "subscriber", "participant", "member", "account", "holder"}
)


def is_participant(words: list[str], participant: str) -> bool:
    ours = set(re.findall(r"[a-z]+", participant.lower()))
    parts = [part for word in words for part in re.findall(r"[a-z]+", word) if part not in SELF_WORDS]
    return all(part in ours or (len(part) == 1 and any(own.startswith(part) for own in ours)) for part in parts)


def names_business(profile: Profile, name: str, words: list[str]) -> bool:
    names = [
        profile.administrator,
        *(alias for provider in profile.providers for alias in (provider.name, *provider.aliases)),
    ]
    parts = {part for word in words for part in re.findall(r"[a-z]+", word)}
    return provider_for(profile, name) is not None or any(
        parts <= set(re.findall(r"[a-z]+", known.lower())) for known in names
    )


def names_someone_else(profile: Profile, text: str) -> bool:
    for name in named_persons(text):
        words = person_words(name)
        if not is_participant(words, profile.person) and not names_business(profile, name, words):
            return True
    return False


def tie(
    context: Context, doc: Document, drafts: dict[str, Row], states: dict[str, Row], approved: dict[str, Row]
) -> tuple[str | None, str]:
    if names_someone_else(context.profile, f"{doc.subject}\n{doc.text}"):
        return None, "status mail names someone other than the profile's participant"
    if doc.status is None:
        return None, "status mail names no claim status"
    if len(doc.amounts) > 1:
        return None, f"status mail names {len(doc.amounts)} claim amounts"
    if len(doc.service_days) > 1:
        return None, f"status mail names {len(doc.service_days)} dates of service"
    open_count = 0
    matched: list[str] = []
    unsure: list[str] = []
    for draft_id, state in states.items():
        if state.get("event") not in {"packaged", "filed", "submitted", "needs_info"}:
            continue
        if ledger.claim_kind(drafts[draft_id]) != "fsa":
            continue
        open_count += 1
        claim = approved_draft(context.home, approved.get(str(state.get("draft_hash"))), state)
        amount = (claim or drafts[draft_id]).get("amount_cents")
        if doc.amounts and amount not in doc.amounts:
            continue
        if claim is None:
            unsure.append(draft_id)
        elif not doc.service_days or str(claim.get("date_of_service")) in {str(day) for day in doc.service_days}:
            matched.append(draft_id)
    if not doc.amounts and not doc.service_days:
        return None, f"status mail names no amount or date of service; {claims_word(open_count)} open"
    if unsure:
        return None, f"status mail may tie to {claims_word(len(unsure))} with no approved content on the ledger"
    if len(matched) == 1:
        return matched[0], ""
    if not matched:
        return None, "status mail ties to no open claim"
    return None, f"status mail ties to {claims_word(len(matched))}"


def whole_mail(docs: list[Document]) -> Document:
    text = "\n".join(doc.text for doc in docs)
    return replace(
        docs[0],
        status=claim_status(f"{docs[0].subject}\n{text}"),
        text=text,
        amounts=frozenset().union(*(doc.amounts for doc in docs)),
        service_days=frozenset().union(*(doc.service_days for doc in docs)),
    )


def watch(context: Context, rows: list[Row]) -> list[Row]:
    consumed = {str(row["message_id"]) for row in rows if "message_id" in row}
    drafts = {str(row["draft_id"]): row for row in rows if row.get("event") == "drafted"}
    approved = {str(row["draft_hash"]): row for row in rows if row.get("event") == "approved"}
    states = ledger.draft_status(rows)
    by_message: dict[str, list[Document]] = {}
    for doc in context.documents:
        if doc.kind == "status" and doc.message_id not in consumed:
            by_message.setdefault(doc.message_id, []).append(doc)
    new: list[Row] = []
    for message_id, docs in by_message.items():
        doc = whole_mail(docs)
        draft_id, reason = tie(context, doc, drafts, states, approved)
        if draft_id is None:
            flag: Row = {"event": "needs_user", "message_id": message_id, "reason": reason, "status": doc.status}
            new.append({**flag, "day": str(doc.received), "subject": doc.subject})
            continue
        draft = drafts[draft_id]
        head = {"draft_id": draft_id, "draft_hash": draft["draft_hash"], "charge_ids": draft["charge_ids"]}
        head["claim_kind"] = "fsa"
        event: Row = {**head, "event": doc.status, "message_id": message_id, "day": str(doc.received)}
        if doc.status == "paid":
            event["amount_cents"] = draft["amount_cents"] if draft["amount_cents"] in doc.amounts else None
        new.append(event)
        states[draft_id] = event
    for mail in context.undated:
        if (
            mail.id in consumed
            or mail.id in by_message
            or not is_status_sender(mail.sender, context.profile.status_senders)
        ):
            continue
        written = " ".join(mail.written_date.split())[:UNDATED_SHOWN] or "none"
        reason = f"status mail has no readable date ({written})"
        flag: Row = {"event": "needs_user", "message_id": mail.id, "reason": reason, "status": None}
        new.append({**flag, "day": "undated", "subject": mail.subject})
        consumed.add(mail.id)
    return new


def unbacked(context: Context, rows: list[Row]) -> list[Row]:
    present = {doc.sha256 for doc in context.documents}
    new: list[Row] = []
    flagged: set[str] = set()
    for draft_id, row in ledger.draft_status(rows).items():
        if row.get("event") not in ("approval_requested", "approved"):
            continue
        draft = judged_draft(context.home, row)
        if draft is None or all(str(item["sha256"]) in present for item in draft["attachments"]):
            continue
        head = {"draft_id": draft_id, "draft_hash": row["draft_hash"], "charge_ids": row["charge_ids"]}
        new.append({**head, "claim_kind": ledger.claim_kind(draft), "event": "source_changed"})
        reason = f"the EOB or receipt behind {draft_id} changed or is gone since it was judged; it was not packaged"
        for charge_id in ledger.charge_ids(row):
            if charge_id not in flagged:
                flagged.add(charge_id)
                new.append({"charge_id": charge_id, "event": "needs_user", "reason": reason})
    return new


def backed(home: Home, draft: Row) -> bool:
    names = frozenset(str(item["name"]) for item in draft["attachments"])
    found, _ = read_documents(load_profile(home), read_messages(home), home, None, names)
    present = {doc.sha256 for doc in found}
    return all(str(item["sha256"]) in present for item in draft["attachments"])


def read_documents(
    profile: Profile, messages: list[Message], home: Home, log: Path | None, names: frozenset[str] | None = None
) -> tuple[list[Document], list[tuple[Document, AttachmentRef]]]:
    documents: list[Document] = []
    missing: list[tuple[Document, AttachmentRef]] = []
    for message in messages:
        body = extract(message, profile.status_senders)
        if body is not None:
            documents.append(body)
        for item in message.attachments:
            if names is not None and f"{message.id}-{item.name}.txt" not in names:
                continue
            read = attachments.read(home.root, item, log)
            found = None if read.text is None else extract(message, profile.status_senders, read.name, read.text)
            if read.text is None:
                lost = unreadable(message, read.name)
                documents.append(lost)
                if not read.found:
                    missing.append((lost, item))
            elif found is not None:
                documents.append(found)
    return documents, missing


def start_run(home: Home) -> Path:
    run_dir = home.runs / datetime.now().strftime("%Y%m%dT%H%M%S%f")
    if readonly.allow("run_dir", str(run_dir)):
        run_dir.mkdir(parents=True, exist_ok=True)
    return run_dir


def run(home: Home, today: date, run_dir: Path) -> list[Row]:
    profile = load_profile(home)
    messages, undated = read_mail(home)
    documents, missing = read_documents(profile, messages, home, run_dir / "sandbox.jsonl")
    context = Context(home, profile, today, run_dir, documents, undated)
    rows = ledger.read(home.ledger)
    require_tied(context, rows, missing)
    for step in (find, unbacked, package, watch):
        new = step(context, rows)
        ledger.append(home.ledger, new)
        rows = [*rows, *new] if readonly.active() else ledger.read(home.ledger)
    return rows
