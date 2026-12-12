import re
from dataclasses import replace

from medbot.extract import Document, first
from medbot.home import Profile
from medbot.ledger import Row
from medbot.sources import Charge, parse_day, same_merchant, stable_id

MATCH_WINDOW_DAYS = 3
DATE_PAID = re.compile(r"date\s*paid\s*:\s*([0-9/\-]+)", re.IGNORECASE)
CARD_ENDING = re.compile(r"card ending(?: in)?\s*(\d{4})", re.IGNORECASE)


def receipt_charge(doc: Document) -> Charge | None:
    if doc.kind != "receipt" or doc.amount_cents is None:
        return None
    paid = first(DATE_PAID, doc.text)
    day = (parse_day(paid) if paid else None) or doc.received
    return Charge(
        charge_id=stable_id("mail", doc.source_key),
        source="mail",
        txn_id="",
        day=day,
        amount_cents=doc.amount_cents,
        merchant=doc.provider or doc.subject,
        card_last4=first(CARD_ENDING, doc.text) or "",
    )


def gap(left: Charge, right: Charge) -> int:
    return abs((left.day - right.day).days)


def reconcile(profile: Profile, cards: list[Charge], documents: list[Document]) -> list[Charge]:
    receipts = [charge for doc in documents if (charge := receipt_charge(doc)) is not None]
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
    lone = [receipt for r, receipt in enumerate(receipts) if r not in merged_receipts]
    return [*cards, *lone]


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
