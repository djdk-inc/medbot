import csv
import hashlib
import io
import json
import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import PurePosixPath
from typing import Any, cast

from medbot.home import Home, JsonProblem, MedbotError, Profile, iso_day, strict_json, utf8_text

PROCESSOR_PREFIX = re.compile(
    r"^\s*(?:" + "|".join(re.escape(p) for p in ("SQ", "SQU", "TST", "SP", "PAYPAL", "PP", "CLV")) + r")\s*\*\s*",
    re.IGNORECASE,
)
STORE_NUMBER = re.compile(r"#?\d+")
COMPANY_SUFFIXES = frozenset({"INC", "LLC", "LLP", "LTD", "CORP", "CO", "PLLC", "PC", "PA"})
SHORTEST_PREFIX_NAME = 5
US_DAY = re.compile(r"([0-9]{1,2})/([0-9]{1,2})/([0-9]{4})")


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
class AttachmentRef:
    name: str
    path: str


@dataclass(frozen=True)
class Message:
    id: str
    day: date
    sender: str
    subject: str
    body: str
    attachments: tuple[AttachmentRef, ...] = ()


REQUIRED_COLUMNS = ("date", "amount", "merchant")
LARGEST_AMOUNT = Decimal(1_000_000_000)


def cents(text: str) -> int:
    cleaned = text.replace("$", "").replace(",", "").strip()
    try:
        value = Decimal(cleaned)
    except InvalidOperation as error:
        raise MedbotError(f"not an amount: {text!r}") from error
    if not value.is_finite() or value.copy_abs() >= LARGEST_AMOUNT:
        raise MedbotError(f"not an amount: {text!r}")
    return int((value * 100).quantize(Decimal(1)))


def parse_day(text: str) -> date | None:
    us = US_DAY.fullmatch(text.strip())
    if us is None:
        return iso_day(text.strip())
    try:
        return date(int(us.group(3)), int(us.group(1)), int(us.group(2)))
    except ValueError:
        return None


def normalize(text: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", text.upper())


def merchant_key(merchant: str) -> str:
    return normalize(PROCESSOR_PREFIX.sub("", merchant))


def business_words(merchant: str) -> tuple[str, ...]:
    words = re.sub(r"[^A-Z0-9#]+", " ", PROCESSOR_PREFIX.sub("", merchant).upper().replace("-", "")).split()
    kept: list[str] = []
    for word in words:
        if kept and STORE_NUMBER.fullmatch(word):
            break
        kept.append(word.replace("#", ""))
    while len(kept) > 1 and kept[-1] in COMPANY_SUFFIXES:
        kept.pop()
    return tuple(word for word in kept if word)


def same_business(left: str, right: str) -> bool:
    shorter, longer = sorted((business_words(left), business_words(right)), key=len)
    if not shorter:
        return False
    if shorter == longer:
        return True
    return len("".join(shorter)) >= SHORTEST_PREFIX_NAME and longer[: len(shorter)] == shorter


def provider_for(profile: Profile, merchant: str) -> tuple[str, str] | None:
    key = merchant_key(merchant)
    for provider in profile.providers:
        names = (provider.name, *provider.aliases)
        if any(normalize(name) and normalize(name) in key for name in names):
            return provider.name, provider.category
    return None


def same_merchant(profile: Profile, left: str, right: str) -> bool:
    if merchant_key(left) == merchant_key(right) or same_business(left, right):
        return True
    provider = provider_for(profile, left)
    return provider is not None and provider == provider_for(profile, right)


def stable_id(*parts: object) -> str:
    return "C-" + hashlib.sha256("\0".join(str(part) for part in parts).encode()).hexdigest()[:16]


def card_charge_id(txn_id: str, card_last4: str, day: date, amount_cents: int, merchant: str) -> str:
    if txn_id:
        return stable_id("card", txn_id, card_last4)
    return stable_id("card", day, amount_cents, merchant_key(merchant), card_last4)


def read_charges(home: Home) -> list[Charge]:
    if not home.charges.is_dir():
        raise MedbotError(f"no charges folder at {home.charges}")
    charges: dict[str, Charge] = {}
    for path in sorted(home.charges.glob("*.csv")):
        with io.StringIO(utf8_text(path, path.name), newline="") as handle:
            reader = csv.DictReader(handle)
            missing = [name for name in REQUIRED_COLUMNS if name not in csv_columns(reader, path.name)]
            if missing:
                raise MedbotError(
                    f"{path.name}: missing column {', '.join(missing)} (needs {','.join(REQUIRED_COLUMNS)})"
                )
            for line in csv_rows(reader, path.name):
                text = line["date"] or ""
                day = parse_day(text)
                where = f"{path.name}: row {reader.line_num}"
                if day is None:
                    raise MedbotError(f"{where}: bad date {text!r}")
                try:
                    amount = cents(line["amount"] or "")
                except MedbotError as error:
                    raise MedbotError(f"{where}: {error}") from error
                txn = (line.get("txn_id") or "").strip()
                merchant = (line["merchant"] or "").strip()
                last4 = (line.get("card_last4") or "").strip()
                key = card_charge_id(txn, last4, day, amount, merchant)
                charges.setdefault(key, Charge(key, path.stem, txn, day, amount, merchant, last4))
    return drop_bare_twins(list(charges.values()))


def csv_columns(reader: csv.DictReader[str], name: str) -> Sequence[str]:
    try:
        return reader.fieldnames or []
    except csv.Error as error:
        raise MedbotError(f"{name}: row {reader.line_num}: {error}") from None


def csv_rows(reader: csv.DictReader[str], name: str) -> Iterator[dict[str, str | None]]:
    try:
        yield from reader
    except csv.Error as error:
        raise MedbotError(f"{name}: row {reader.line_num}: {error}") from None


def fingerprint(charge: Charge) -> tuple[date, int, str, str]:
    return charge.day, charge.amount_cents, merchant_key(charge.merchant), charge.card_last4


def drop_bare_twins(charges: list[Charge]) -> list[Charge]:
    identified = {fingerprint(charge) for charge in charges if charge.txn_id}
    return [charge for charge in charges if charge.txn_id or fingerprint(charge) not in identified]


def attachment_ref(entry: object, where: str) -> AttachmentRef:
    if isinstance(entry, str) and entry.strip():
        return AttachmentRef(PurePosixPath(entry.replace("\\", "/")).name, entry)
    if isinstance(entry, dict):
        fields = cast(dict[str, Any], entry)
        path = fields.get("path")
        if isinstance(path, str) and path.strip():
            name = fields.get("name")
            label = name if isinstance(name, str) and name.strip() else PurePosixPath(path.replace("\\", "/")).name
            return AttachmentRef(label, path)
    raise MedbotError(f"{where}: an attachment is a path or {{name, path}}, not {json.dumps(entry)}")


def attachment_refs(entries: object, where: str) -> tuple[AttachmentRef, ...]:
    if entries is None:
        return ()
    if not isinstance(entries, list):
        raise MedbotError(f"{where}: attachments is a list, not {json.dumps(entries)}")
    return tuple(attachment_ref(entry, where) for entry in cast(list[object], entries))


@dataclass(frozen=True)
class UndatedMessage:
    id: str
    written_date: str
    sender: str
    subject: str


def read_mail(home: Home) -> tuple[list[Message], list[UndatedMessage]]:
    if not home.mail.exists():
        return [], []
    messages: list[Message] = []
    undated: list[UndatedMessage] = []
    for number, line in enumerate(utf8_text(home.mail, str(home.mail)).splitlines(), start=1):
        if not line.strip():
            continue
        where = f"{home.mail} line {number}"
        try:
            parsed: object = strict_json(line)
        except JsonProblem as error:
            raise MedbotError(f"{where}: not JSON ({error})") from None
        if not isinstance(parsed, dict):
            raise MedbotError(f"{where}: a message is a JSON object")
        raw = cast(dict[str, Any], parsed)
        if not str(raw.get("id") or "").strip():
            raise MedbotError(f"{where}: the message has no id")
        sender = str(raw.get("from", "")).lower()
        subject = str(raw.get("subject", ""))
        day = parse_day(str(raw.get("date", "")))
        if day is None:
            undated.append(UndatedMessage(str(raw["id"]), str(raw.get("date", "")), sender, subject))
            continue
        messages.append(
            Message(
                id=str(raw["id"]),
                day=day,
                sender=sender,
                subject=subject,
                body=str(raw.get("body", "")),
                attachments=attachment_refs(raw.get("attachments"), f"{where} (message {raw['id']})"),
            )
        )
    return messages, undated


def read_messages(home: Home) -> list[Message]:
    return read_mail(home)[0]
