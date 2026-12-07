import csv
import hashlib
import json
import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any, cast

from medbot.home import Home, MedbotError

DATE_FORMATS = (re.compile(r"(\d{4})-(\d{2})-(\d{2})"), re.compile(r"(\d{1,2})/(\d{1,2})/(\d{4})"))


@dataclass(frozen=True)
class Charge:
    charge_id: str
    source: str
    txn_id: str
    day: date
    amount_cents: int
    merchant: str
    card_last4: str


@dataclass(frozen=True)
class Message:
    id: str
    day: date
    sender: str
    subject: str
    body: str


def cents(text: str) -> int:
    cleaned = text.replace("$", "").replace(",", "").strip()
    try:
        return int((Decimal(cleaned) * 100).quantize(Decimal(1)))
    except InvalidOperation as error:
        raise MedbotError(f"not an amount: {text!r}") from error


def parse_day(text: str) -> date | None:
    iso = DATE_FORMATS[0].search(text)
    if iso:
        return date(int(iso.group(1)), int(iso.group(2)), int(iso.group(3)))
    us = DATE_FORMATS[1].search(text)
    if us:
        return date(int(us.group(3)), int(us.group(1)), int(us.group(2)))
    return None


def normalize(text: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", text.upper())


def charge_id(source: str, txn_id: str, day: date, amount_cents: int, merchant: str) -> str:
    key = f"{source}\0{txn_id}" if txn_id else f"{source}\0{day}\0{amount_cents}\0{normalize(merchant)}"
    return "C-" + hashlib.sha256(key.encode()).hexdigest()[:16]


def read_charges(home: Home) -> list[Charge]:
    if not home.charges.is_dir():
        raise MedbotError(f"no charges folder at {home.charges}")
    charges: list[Charge] = []
    for path in sorted(home.charges.glob("*.csv")):
        with path.open(newline="", encoding="utf-8") as handle:
            for line in csv.DictReader(handle):
                day = parse_day(line["date"])
                if day is None:
                    raise MedbotError(f"{path.name}: bad date {line['date']!r}")
                amount = cents(line["amount"])
                txn = (line.get("txn_id") or "").strip()
                merchant = line["merchant"].strip()
                charges.append(
                    Charge(
                        charge_id=charge_id(path.stem, txn, day, amount, merchant),
                        source=path.stem,
                        txn_id=txn,
                        day=day,
                        amount_cents=amount,
                        merchant=merchant,
                        card_last4=(line.get("card_last4") or "").strip(),
                    )
                )
    return charges


def read_messages(home: Home) -> list[Message]:
    if not home.mail.exists():
        return []
    messages: list[Message] = []
    for line in home.mail.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        raw = cast(dict[str, Any], json.loads(line))
        day = parse_day(str(raw.get("date", "")))
        if day is None:
            continue
        messages.append(
            Message(
                id=str(raw["id"]),
                day=day,
                sender=str(raw.get("from", "")).lower(),
                subject=str(raw.get("subject", "")),
                body=str(raw.get("body", "")),
            )
        )
    return messages
