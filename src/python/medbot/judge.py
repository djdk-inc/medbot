import hashlib
import json
import sys
from typing import Any, cast

from medbot.eligibility import ELIGIBLE_CATEGORIES, ineligible_services
from medbot.extract import (
    BILLED_AMOUNT,
    EOB_AMOUNT,
    RECEIPT_AMOUNT,
    first,
    names_provider,
    provider_name,
    service_day,
)
from medbot.sources import cents

ALLOWED_INPUT = frozenset({"draft", "documents", "oracles"})
ORACLES = ("E3.1", "E4.1", "EJ.D")
REQUIRED_FIELDS = ("draft_id", "provider", "date_of_service", "amount_cents", "participant", "category")

Defect = dict[str, str]


def dollars(amount: int | None) -> str:
    return "none" if amount is None else f"{amount / 100:.2f}"


def documented(text: str, claim_kind: str) -> int | None:
    if claim_kind == "insurance":
        found = first(BILLED_AMOUNT, text)
    else:
        found = first(EOB_AMOUNT, text) or first(RECEIPT_AMOUNT, text)
    return cents(found) if found else None


def check_complete(draft: dict[str, Any], documents: list[dict[str, Any]]) -> list[Defect]:
    defects: list[Defect] = []
    missing = [field for field in REQUIRED_FIELDS if draft.get(field) in (None, "", 0)]
    if missing:
        defects.append({"oracle": "EJ.D", "expected": "every claim field filled", "actual": f"missing {missing}"})
    attachments = cast(list[dict[str, Any]], draft.get("attachments", []))
    if not attachments:
        defects.append({"oracle": "EJ.D", "expected": "at least one attachment", "actual": "none"})
    by_sha = {str(doc["sha256"]): doc for doc in documents}
    for attachment in attachments:
        doc = by_sha.get(str(attachment.get("sha256")))
        if doc is None:
            defects.append(
                {"oracle": "EJ.D", "expected": "attachment matches a document", "actual": str(attachment.get("name"))}
            )
            continue
        actual_sha = hashlib.sha256(str(doc["text"]).encode()).hexdigest()
        if actual_sha != str(doc["sha256"]):
            defects.append({"oracle": "EJ.D", "expected": str(doc["sha256"]), "actual": actual_sha})
    for doc in documents:
        text = str(doc["text"])
        day = service_day(text)
        if day is not None and day.isoformat() != str(draft.get("date_of_service")):
            defects.append({"oracle": "EJ.D", "expected": day.isoformat(), "actual": str(draft.get("date_of_service"))})
        provider = provider_name(text)
        if provider is not None and not names_provider(text, str(draft.get("provider"))):
            defects.append({"oracle": "EJ.D", "expected": provider, "actual": str(draft.get("provider"))})
    return defects


def check_amount(draft: dict[str, Any], documents: list[dict[str, Any]]) -> list[Defect]:
    kind = str(draft.get("claim_kind", "fsa"))
    amounts = [documented(str(doc["text"]), kind) for doc in documents]
    known = [amount for amount in amounts if amount is not None]
    claimed = int(draft.get("amount_cents") or 0)
    if not known:
        return [{"oracle": "E3.1", "expected": "a documented amount", "actual": "none in documents"}]
    if claimed != known[0]:
        return [{"oracle": "E3.1", "expected": dollars(known[0]), "actual": dollars(claimed)}]
    return []


def check_eligible(draft: dict[str, Any], documents: list[dict[str, Any]]) -> list[Defect]:
    defects: list[Defect] = []
    category = str(draft.get("category"))
    if category not in ELIGIBLE_CATEGORIES:
        defects.append({"oracle": "E4.1", "expected": "an eligible category", "actual": f"category {category}"})
    services = sorted({s for doc in documents for s in ineligible_services(str(doc["text"]))})
    if services:
        defects.append({"oracle": "E4.1", "expected": "no ineligible service", "actual": ", ".join(services)})
    return defects


def grade(payload: dict[str, Any]) -> dict[str, Any]:
    unexpected = sorted(set(payload) - ALLOWED_INPUT)
    if unexpected:
        return {"verdict": "REFUSED", "error": f"unexpected input {unexpected}; the judge sees outputs only"}
    draft = cast(dict[str, Any], payload["draft"])
    documents = cast(list[dict[str, Any]], payload["documents"])
    defects = [*check_amount(draft, documents), *check_eligible(draft, documents), *check_complete(draft, documents)]
    return {"verdict": "FAIL" if defects else "PASS", "defects": defects, "oracles": list(ORACLES)}


def main() -> None:
    try:
        payload = cast(dict[str, Any], json.loads(sys.stdin.read()))
        verdict = grade(payload)
    except (ValueError, KeyError, TypeError) as error:
        verdict = {"verdict": "REFUSED", "error": f"unreadable input: {error}"}
    sys.stdout.write(json.dumps(verdict) + "\n")
    raise SystemExit(2 if verdict["verdict"] == "REFUSED" else 0)


if __name__ == "__main__":
    main()
