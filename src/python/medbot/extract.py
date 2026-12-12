import hashlib
import re
from dataclasses import dataclass
from datetime import date

from medbot.sources import Message, cents, parse_day

AMOUNT = r"\$?\s*([0-9][0-9,]*\.[0-9]{2})"
PROVIDER = re.compile(r"^\s*provider\s*:\s*(.+?)\s*$", re.IGNORECASE | re.MULTILINE)
SERVICE_DAY = re.compile(r"date of service\s*:\s*([0-9/\-]+)", re.IGNORECASE)
EOB_AMOUNT = re.compile(r"(?:patient responsibility|you owe|your responsibility)\s*:\s*" + AMOUNT, re.IGNORECASE)
RECEIPT_AMOUNT = re.compile(r"(?:amount paid|amount due|total paid|patient paid)\s*:\s*" + AMOUNT, re.IGNORECASE)
STATUS_AMOUNT = re.compile(
    r"(?:amount reimbursed|reimbursed amount|amount paid|claim amount|amount)\s*:\s*" + AMOUNT, re.IGNORECASE
)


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

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.text.encode()).hexdigest()

    @property
    def name(self) -> str:
        return f"{self.message_id}.txt"


def first(pattern: re.Pattern[str], text: str) -> str | None:
    found = pattern.search(text)
    return found.group(1) if found else None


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


def document_kind(message: Message, status_senders: frozenset[str]) -> str | None:
    if any(sender in message.sender for sender in status_senders):
        return "status"
    text = f"{message.subject}\n{message.body}"
    if "explanation of benefits" in text.lower() and EOB_AMOUNT.search(text):
        return "eob"
    if RECEIPT_AMOUNT.search(text):
        return "receipt"
    return None


def extract(message: Message, status_senders: frozenset[str]) -> Document | None:
    kind = document_kind(message, status_senders)
    if kind is None:
        return None
    return Document(
        message_id=message.id,
        subject=message.subject,
        received=message.day,
        kind=kind,
        provider=first(PROVIDER, message.body),
        service_day=service_day(message.body),
        amount_cents=documented_amount(kind, message.body),
        status=claim_status(f"{message.subject}\n{message.body}") if kind == "status" else None,
        text=message.body,
    )
