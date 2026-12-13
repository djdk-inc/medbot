import re
from dataclasses import replace
from datetime import timedelta

from medbot.extract import Document, first, paid_day
from medbot.home import Profile
from medbot.ledger import Row
from medbot.sources import Charge, parse_day, same_merchant, stable_id
from medbot.splits import paid_for, ways

MATCH_WINDOW_DAYS = 3
CARD_ENDING = re.compile(r"card ending(?: in)?\s*(\d{4})", re.IGNORECASE)


def receipt_charge(doc: Document) -> Charge | None:
    if doc.kind != "receipt" or doc.amount_cents is None:
        return None
    return Charge(
        charge_id=stable_id("mail", doc.source_key),
        source="mail",
        txn_id="",
        day=paid_day(doc.text, doc.received),
        amount_cents=doc.amount_cents,
        merchant=doc.provider or doc.subject,
        card_last4=first(CARD_ENDING, doc.text) or "",
    )


def gap(left: Charge, right: Charge) -> int:
    return abs((left.day - right.day).days)


def visit_total(profile: Profile, doc: Document, receipt: Charge, others: list[Charge]) -> bool:
    pool = [
        other
        for other in others
        if same_merchant(profile, other.merchant, receipt.merchant)
        and paid_for(doc, other.day)
        and other.day <= receipt.day + timedelta(days=MATCH_WINDOW_DAYS)
    ]
    return bool(ways(receipt.amount_cents, pool))


def reconcile(profile: Profile, cards: list[Charge], documents: list[Document]) -> list[Charge]:
    found = [(doc, charge) for doc in documents if (charge := receipt_charge(doc)) is not None]
    receipts = [charge for _, charge in found]
    pairs = sorted(
        (gap(card, receipt), c, r)
        for c, card in enumerate(cards)
        for r, receipt in enumerate(receipts)
        if card.amount_cents == receipt.amount_cents
        and gap(card, receipt) <= MATCH_WINDOW_DAYS
        and same_merchant(profile, card.merchant, receipt.merchant)
    )
    merged_cards: set[int] = set()
    merged_receipts: set[int] = set()
    for _, c, r in pairs:
        if c not in merged_cards and r not in merged_receipts:
            merged_cards.add(c)
            merged_receipts.add(r)
    lone = [(found[r][0], receipt) for r, receipt in enumerate(receipts) if r not in merged_receipts]
    payments = [*cards, *(receipt for _, receipt in lone)]
    kept = [
        receipt
        for doc, receipt in lone
        if not visit_total(profile, doc, receipt, [other for other in payments if other is not receipt])
    ]
    return [*cards, *kept]


def anchor(profile: Profile, charges: list[Charge], rows: list[Row]) -> list[Charge]:
    known = {str(row["charge_id"]): row for row in rows if row.get("event") == "candidate"}
    taken = {charge.charge_id for charge in charges if charge.charge_id in known}
    anchored: list[Charge] = []
    for charge in charges:
        if charge.charge_id not in known:
            match = next(
                (
                    identity
                    for identity, row in known.items()
                    if identity not in taken and matches_known(profile, charge, row)
                ),
                None,
            )
            if match is not None:
                taken.add(match)
                charge = replace(charge, charge_id=match)
        anchored.append(charge)
    return anchored


def matches_known(profile: Profile, charge: Charge, row: Row) -> bool:
    day = parse_day(str(row["day"]))
    return (
        day is not None
        and int(row["amount_cents"]) == charge.amount_cents
        and abs((charge.day - day).days) <= MATCH_WINDOW_DAYS
        and same_merchant(profile, charge.merchant, str(row["merchant"]))
    )
