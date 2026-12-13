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
    unreadable,
)
from medbot.home import ROOT, Home, MedbotError, Profile, load_profile
from medbot.ledger import Row
from medbot.reconcile import anchor, reconcile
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


def build_draft(context: Context, charge: Charge, provider: str, category: str, doc: Document, kind: str) -> Row:
    insurance = kind == "insurance"
    body: Row = {
        "claim_kind": kind,
        "charge_ids": [charge.charge_id],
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


def judged_rows(context: Context, draft: Row, doc: Document, charge: Charge) -> list[Row]:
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
    rows.append({"charge_id": charge.charge_id, "event": "needs_user", "reason": f"judge: {named}"})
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
    kinds = ["insurance", "fsa"] if unbilled(context.profile, doc) else ["fsa"]
    rows: list[Row] = []
    for kind in kinds:
        draft = build_draft(context, charge, provider or doc.provider or charge.merchant, category, doc, kind)
        if draft["draft_hash"] not in drafted:
            rows.extend(judged_rows(context, draft, doc, charge))
    return [*(r for r in rows if r["event"] != "needs_user"), *(r for r in rows if r["event"] == "needs_user")]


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
        taken = {sha for sha, charge_ids in owners.items() if charge_ids - {charge.charge_id}}
        result = evaluate(context, charge, drafted, taken)
        for row in result:
            for sha in row.get("documents", []):
                owners.setdefault(str(sha), set()).add(charge.charge_id)
        unchanged = len(result) == 1 and result[0].get("reason") == (current or {}).get("reason")
        if current is not None and unchanged and result[0]["event"] == "needs_user":
            continue
        new.extend(result)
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


def write_package_file(path: Path, data: bytes) -> None:
    if path.is_symlink():
        path.unlink()
    handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o666)
    with os.fdopen(handle, "wb") as stream:
        stream.write(data)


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
        if folder.is_symlink():
            folder.unlink()
        folder.mkdir(parents=True, exist_ok=True)
        for attachment in draft["attachments"]:
            doc = next(d for d in context.documents if d.sha256 == attachment["sha256"])
            write_package_file(folder / str(attachment["name"]), doc.text.encode("utf-8"))
        claim = claim_for(draft_id, draft)
        write_package_file(folder / "claim.json", claim_text(claim).encode("utf-8"))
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
