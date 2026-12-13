import hashlib
import re
from dataclasses import dataclass, replace
from datetime import date
from itertools import takewhile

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
