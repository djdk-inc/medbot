import hashlib
import re
from dataclasses import dataclass, replace
from datetime import date
from itertools import takewhile
from typing import Literal

from medbot.sources import Message, cents, normalize, parse_day

AMOUNT = r"\$?\s*([0-9][0-9,]*\.[0-9]{2})"
PROVIDER_LABEL = re.compile(r"^provider\s*:\s*(.*)$", re.IGNORECASE)
LABELED_LINE = re.compile(r"^[^:]{1,40}:")
PROVIDER_MAX_LINES = 3
SERVICE_DAY = re.compile(r"date\s*of\s*service\s*:\s*([0-9/\-]+)", re.IGNORECASE)
DATE_PAID = re.compile(r"date\s*paid\s*:\s*([0-9/\-]+)", re.IGNORECASE)
EOB_AMOUNT = re.compile(r"(?:patient\s*responsibility|you\s*owe|your\s*responsibility)\s*:\s*" + AMOUNT, re.IGNORECASE)
RECEIPT_AMOUNT = re.compile(
    r"(?:amount\s*paid|amount\s*due|total\s*paid|patient\s*paid)\s*:\s*" + AMOUNT, re.IGNORECASE
)
STATUS_AMOUNT = re.compile(
    r"(?:amount\s*reimbursed|reimbursed\s*amount|amount\s*paid|claim\s*amount|amount)\s*:\s*" + AMOUNT,
    re.IGNORECASE,
)
BILLED_AMOUNT = re.compile(r"amount\s*billed\s*:\s*" + AMOUNT, re.IGNORECASE)
NOT_BILLED = re.compile(r"provider\s*billed\s*insurance\s*:\s*no\b", re.IGNORECASE)
EOB_TITLE = re.compile(r"explanation\s*of\s*benefits", re.IGNORECASE)
MONEY = r"(?:\$|USD)\s*([0-9][0-9,]*\.[0-9]{2})"
MONEY_MENTION = re.compile(MONEY, re.IGNORECASE)
SENTENCE_END = re.compile(r"[.!?;\n](?:\s|$)")
LEAD_CHARS = 60
NOT_CLAIM_AMOUNT = re.compile(r"balance|remaining|available|deductible|limit|maximum|owe", re.IGNORECASE)
NOT_CLAIM_TRAIL = re.compile(r"\s*(?:is\s+|are\s+)?(?:remaining|remains|left|available|balance)\b", re.IGNORECASE)
MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
MONTH = r"\b(" + "|".join(MONTHS) + r")[a-z]*\.?"
DAY_FORMS: tuple[tuple[str, tuple[Literal["y", "m", "d", "month"], ...]], ...] = (
    (r"(\d{4})-(\d{1,2})-(\d{1,2})", ("y", "m", "d")),
    (r"(\d{1,2})[/-](\d{1,2})[/-](\d{4})", ("m", "d", "y")),
    (MONTH + r"\s+(\d{1,2}),?\s+(\d{4})", ("month", "d", "y")),
    (r"(\d{1,2})\s+" + MONTH + r",?\s+(\d{4})", ("d", "month", "y")),
)
SERVICE_WORD = (
    r"\b(?:date\s*of\s*service|service\s*date|dos|services?(?:\s+(?:rendered|provided|received|performed))?"
    r"|visits?|appointments?)"
)
SERVICE_LEAD = SERVICE_WORD + r"[\s:]*(?:on|of|dated|was|from)?[\s:]*"
SERVICE_DAYS = tuple((re.compile(SERVICE_LEAD + form, re.IGNORECASE), order) for form, order in DAY_FORMS) + tuple(
    (re.compile(r"\b" + form + r"\s+(?:visit|appointment|services?)\b", re.IGNORECASE), order)
    for form, order in DAY_FORMS
)
DAY_JOINER = r"\s*(?:,\s*(?:and\s+|or\s+)?|and\s+|or\s+|&\s*)"
JOINED_DAYS = tuple((re.compile(DAY_JOINER + form, re.IGNORECASE), order) for form, order in DAY_FORMS)


@dataclass(frozen=True)
class Document:
    message_id: str
    subject: str
    received: date
    kind: str
    provider: str | None
    service_day: date | None
    amount_cents: int | None
    status: str | None
    text: str
    attachment: str | None = None
    amounts: frozenset[int] = frozenset()
    service_days: frozenset[date] = frozenset()

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.text.encode()).hexdigest()

    @property
    def source_key(self) -> str:
        return self.message_id if self.attachment is None else f"{self.message_id}-{self.attachment}"

    @property
    def name(self) -> str:
        return f"{self.source_key}.txt"

    def names_provider(self, provider: str) -> bool:
        return names_provider(self.text, provider)

    @property
    def billed_cents(self) -> int | None:
        found = first(BILLED_AMOUNT, self.text)
        return cents(found) if found else None

    @property
    def provider_billed(self) -> bool:
        return NOT_BILLED.search(self.text) is None


def first(pattern: re.Pattern[str], text: str) -> str | None:
    found = pattern.search(text)
    return found.group(1) if found else None


def provider_readings(text: str) -> tuple[str, ...]:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    for index, line in enumerate(lines):
        found = PROVIDER_LABEL.match(line)
        if found is None:
            continue
        label_value = [found.group(1).strip()] if found.group(1).strip() else []
        wrapped = takewhile(lambda following: LABELED_LINE.match(following) is None, lines[index + 1 :])
        parts = [*label_value, *wrapped][:PROVIDER_MAX_LINES]
        return tuple(" ".join(parts[:count]) for count in range(1, len(parts) + 1))
    return ()


def provider_name(text: str) -> str | None:
    readings = provider_readings(text)
    return readings[0] if readings else None


def names_provider(text: str, provider: str) -> bool:
    return any(normalize(reading) == normalize(provider) for reading in provider_readings(text))


def claim_status(text: str) -> str | None:
    lowered = text.lower()
    if "additional information" in lowered or "more information" in lowered:
        return "needs_info"
    if "denied" in lowered:
        return "denied"
    if "reimbursed" in lowered or "approved" in lowered or "has been paid" in lowered:
        return "paid"
    if "received" in lowered:
        return "submitted"
    return None


def documented_amount(kind: str, text: str) -> int | None:
    pattern = {"eob": EOB_AMOUNT, "receipt": RECEIPT_AMOUNT, "status": STATUS_AMOUNT}[kind]
    found = first(pattern, text)
    return cents(found) if found else None


def service_day(text: str) -> date | None:
    found = first(SERVICE_DAY, text)
    return parse_day(found) if found else None


def lead_of(text: str) -> str:
    ends = list(SENTENCE_END.finditer(text))
    return (text[ends[-1].end() :] if ends else text)[-LEAD_CHARS:]


def prose_amounts(text: str) -> list[str]:
    found: list[str] = []
    previous = 0
    for mention in MONEY_MENTION.finditer(text):
        lead = lead_of(text[previous : mention.start()])
        previous = mention.end()
        if NOT_CLAIM_AMOUNT.search(lead) or NOT_CLAIM_TRAIL.match(text, mention.end()):
            continue
        found.append(mention.group(1))
    return found


def status_amounts(text: str) -> frozenset[int]:
    labelled = [found.group(1) for found in STATUS_AMOUNT.finditer(text)]
    return frozenset(cents(amount) for amount in (*labelled, *prose_amounts(text)))


def written_day(parts: tuple[str, ...], order: tuple[Literal["y", "m", "d", "month"], ...]) -> date | None:
    fields = dict(zip(order, parts, strict=True))
    month = MONTHS.index(fields["month"].lower()[:3]) + 1 if "month" in fields else int(fields["m"])
    try:
        return date(int(fields["y"]), month, int(fields["d"]))
    except ValueError:
        return None


def joined_days(text: str, position: int) -> list[date | None]:
    for pattern, order in JOINED_DAYS:
        found = pattern.match(text, position)
        if found is not None:
            return [written_day(found.groups(), order), *joined_days(text, found.end())]
    return []


def status_service_days(text: str) -> frozenset[date]:
    days = [
        day
        for pattern, order in SERVICE_DAYS
        for found in pattern.finditer(text)
        for day in (written_day(found.groups(), order), *joined_days(text, found.end()))
    ]
    return frozenset(day for day in days if day is not None)


def paid_day(text: str, received: date) -> date:
    found = first(DATE_PAID, text)
    return (parse_day(found) if found else None) or received


def document_kind(message: Message, status_senders: frozenset[str]) -> str | None:
    if any(sender in message.sender for sender in status_senders):
        return "status"
    text = f"{message.subject}\n{message.body}"
    if EOB_TITLE.search(text) and EOB_AMOUNT.search(text):
        return "eob"
    if RECEIPT_AMOUNT.search(text):
        return "receipt"
    return None


def extract(
    message: Message, status_senders: frozenset[str], attachment: str | None = None, text: str = ""
) -> Document | None:
    source = message if attachment is None else replace(message, body=text)
    kind = document_kind(source, status_senders)
    if kind is None:
        return None
    return Document(
        message_id=message.id,
        subject=message.subject,
        received=message.day,
        kind=kind,
        provider=provider_name(source.body),
        service_day=service_day(source.body) or (paid_day(source.body, message.day) if kind == "receipt" else None),
        amount_cents=documented_amount(kind, source.body),
        status=claim_status(f"{message.subject}\n{source.body}") if kind == "status" else None,
        text=source.body,
        attachment=attachment,
        amounts=status_amounts(source.body) if kind == "status" else frozenset(),
        service_days=status_service_days(source.body) if kind == "status" else frozenset(),
    )


def unreadable(message: Message, attachment: str) -> Document:
    return Document(
        message_id=message.id,
        subject=message.subject,
        received=message.day,
        kind="unreadable",
        provider=None,
        service_day=None,
        amount_cents=None,
        status=None,
        text=f"{message.sender}\n{message.subject}\n{message.body}",
        attachment=attachment,
    )
