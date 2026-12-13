import hashlib
import re
from dataclasses import dataclass, replace
from datetime import date
from email.utils import parseaddr
from itertools import takewhile
from typing import Literal

from medbot.sources import Message, cents, normalize, parse_day

AMOUNT = r"\$?\s*([0-9][0-9,]*\.[0-9]{2})"
PROVIDER_LABEL = re.compile(r"^provider\s*:\s*(.*)$", re.IGNORECASE)
LABELED_LINE = re.compile(r"^[^:]{1,40}:")
PROVIDER_MAX_LINES = 3
SERVICE_DAY = re.compile(r"date\s*of\s*service\s*:\s*([0-9/\-]++)(?!\w)", re.IGNORECASE)
DATE_PAID = re.compile(r"date\s*paid\s*:\s*([0-9/\-]++)(?!\w)", re.IGNORECASE)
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
NOT_CLAIM_WORD = (
    r"\b(?:balances?|remaining|available|deductibles?|limits?|maximum|ow(?:e|es|ed|ing)|allowed|allowable)\b"
)
NOT_CLAIM_GAP = (
    r"(?:\s+(?:amounts?|charges?|total|funds?|fsa|hsa|account|plan|year|annual|for|of|is|was|are|were|now"
    r"|currently|still|remains|at|the|your|\d{4}))*"
)
NOT_CLAIM_AMOUNT = re.compile(NOT_CLAIM_WORD + NOT_CLAIM_GAP + r"\s*:?\s*$", re.IGNORECASE)
NOT_CLAIM_TRAIL = re.compile(
    r"\s*(?:is\s+|are\s+)?(?:remaining|remains|left|available|balance|allowed)\b", re.IGNORECASE
)
NEEDS_INFO = re.compile(r"\b(?:additional|more)\s+information\b", re.IGNORECASE)
STATUS_LABEL = re.compile(r"^\s*(?:claim\s+)?status\s*:\s*(.*?)\s*$", re.IGNORECASE | re.MULTILINE)
LABEL_STATUS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"^(?:paid|approved|reimbursed|approved\s*(?:-|and)\s*paid)$", re.IGNORECASE), "paid"),
    (re.compile(r"^denied$", re.IGNORECASE), "denied"),
    (re.compile(r"^(?:received|submitted)$", re.IGNORECASE), "submitted"),
    (re.compile(r"^(?:pending|in\s+review|under\s+review|processing|in\s+process)$", re.IGNORECASE), "pending"),
)
STATUS_WORD = re.compile(
    r"\b(?:(?P<paid>reimbursed|approved|(?:been|was|were|is|are)\s+paid)|(?P<denied>denied)|(?P<received>received))\b",
    re.IGNORECASE,
)
NEGATION = re.compile(r"(?:\b(?:not|never|no|cannot)\b|n't\b)", re.IGNORECASE)
CONDITIONAL = re.compile(r"\b(?:will|once|if|until|would|should|may|might)\b", re.IGNORECASE)
DEFINITE_REFUSAL = re.compile(r"\b(?:was|were)\s+not\s+(?:\w+\s+)?$|\b(?:wasn't|weren't)\s+$", re.IGNORECASE)
PENDING = re.compile(
    r"\b(?:pending|yet|in\s+review|under\s+review|being\s+(?:processed|reviewed)|in\s+process|awaiting)\b",
    re.IGNORECASE,
)
NEGATION_WORDS = 4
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
NAME_WORD = r"[A-Za-z]+(?:[-'\u2019][A-Za-z]+)*\.?(?![A-Za-z0-9])"
PERSON = r"(?<![A-Za-z'\u2019-])(" + NAME_WORD + r"(?:[ \t]+" + NAME_WORD + r"){0,3})"
PERSON_ROLE = (
    r"(?<![A-Za-z])(?i:patient|member|participant|claimant|dependent|dependant|spouse|child|son|daughter"
    r"|subscriber|beneficiary|insured)"
)
ROLE_GAP = r"(?:[ \t]*[,:][ \t]*|[ \t]+)"
NOT_NAME_WORDS = frozenset(
    {
        *("a", "an", "the", "of", "for", "on", "in", "at", "to", "by", "from", "with", "and", "or", "but", "as"),
        *("is", "are", "was", "were", "be", "been", "being", "has", "have", "had", "will", "would", "may", "can"),
        *("should", "must", "this", "that", "these", "those", "your", "you", "our", "their", "his", "her", "its"),
        *("my", "we", "us", "it", "who", "which", "whose", "since", "not", "no", "all", "any", "each", "every"),
        *("only", "also", "please", "see", "here", "there", "today", "yesterday", "tomorrow", "day", "week"),
        *("month", "year", "date", "dated", "dates", "visit", "visits", "appointment", "appointments", "service"),
        *("services", "rendered", "provided", "received", "paid", "denied", "approved", "reimbursed", "pending"),
        *("processed", "submitted", "filed", "made", "visited", "seen", "care", "account", "accounts", "id"),
        *("number", "portal", "responsibility", "name", "names", "information", "info", "support", "benefit"),
        *("benefits", "plan", "plans", "claim", "claims", "reimbursement", "reimbursements", "expense"),
        *("expenses", "amount", "amounts", "total", "balance", "fsa", "hsa", "hra", "dos", "eob", "usd"),
        *("office", "dental", "medical", "vision", "pharmacy", "prescription", "prescriptions", "exam", "exams"),
        *("cleaning", "therapy", "treatment", "routine", "annual", "preventive", "lab", "labs", "test", "tests"),
        *("glasses", "lenses", "contacts", "eye", "health", "insurance", "coverage", "details", "status", "record"),
        *("records", "person", "people", "contact", "phone", "email", "address", "policy", "group", "card"),
    }
)
CLAIM_NOUN = r"(?i:claims?|reimbursements?|expenses?)"
PERSON_MENTIONS = (
    re.compile(PERSON_ROLE + ROLE_GAP + PERSON),
    re.compile(
        r"\b" + CLAIM_NOUN + r"(?:[ \t]+(?i:submitted|filed|made))?[ \t]+(?i:for|on[ \t]+behalf[ \t]+of)[ \t]+" + PERSON
    ),
    re.compile(r"(?i:\bon[ \t]+behalf[ \t]+of)[ \t]+" + PERSON),
)
POSSESSIVE_PERSON = re.compile(PERSON + r"[ \t]+" + CLAIM_NOUN + r"\b")
POSSESSIVE_END = re.compile(r"['\u2019][sS]$")
PERSON_LABEL = re.compile(
    r"^[ \t]*(?:patient|member|participant|claimant|dependent|dependant|subscriber|employee|beneficiary|insured)"
    r"(?:[ \t]+name)?[ \t]*(?::|[ \t]-)[ \t]*(.*?)[ \t]*$",
    re.IGNORECASE | re.MULTILINE,
)
PARENTHETICAL = re.compile(r"\([^)]*\)")
CALENDAR_WORDS = frozenset(
    {
        *("january", "february", "march", "april", "may", "june", "july", "august", "september"),
        *("october", "november", "december", "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep", "sept"),
        *("oct", "nov", "dec", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"),
    }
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


def clauses(text: str) -> list[str]:
    return [part for part in SENTENCE_END.split(text) if part.strip()]


def mention_status(clause: str, start: int, kind: str) -> str:
    before = " ".join(clause[:start].split()[-NEGATION_WORDS:])
    pending = PENDING.search(clause) is not None
    if NEGATION.search(before):
        if kind == "paid" and not pending and DEFINITE_REFUSAL.search(clause[:start]):
            return "denied"
        return "pending" if kind == "paid" else "unclear"
    if kind == "paid" and (pending or CONDITIONAL.search(before)):
        return "pending"
    return {"paid": "paid", "denied": "denied", "received": "submitted"}[kind]


def label_status(value: str) -> str:
    return next((status for pattern, status in LABEL_STATUS if pattern.match(value)), "unclear")


def claim_status(text: str) -> str | None:
    if NEEDS_INFO.search(text):
        return "needs_info"
    found = {label_status(label.group(1)) for label in STATUS_LABEL.finditer(text)}
    for clause in clauses(text):
        if PENDING.search(clause):
            found.add("pending")
        for word in STATUS_WORD.finditer(clause):
            kind = next(name for name, value in word.groupdict().items() if value is not None)
            found.add(mention_status(clause, word.start(), kind))
    if "unclear" in found or {"paid", "denied"} <= found:
        return None
    if "pending" in found:
        return None if "denied" in found else "submitted" if "submitted" in found else None
    return next((status for status in ("denied", "paid", "submitted") if status in found), None)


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


def sender_domain_matches(domain: str, configured: str) -> bool:
    return bool(configured) and (domain == configured or domain.endswith(f".{configured}"))


def is_status_sender(sender: str, status_senders: frozenset[str]) -> bool:
    address = parseaddr(sender)[1].strip().lower()
    local, at, domain = address.rpartition("@")
    if not (local and at and domain):
        return False
    for entry in (configured.strip().lower() for configured in status_senders):
        if entry.startswith("@") or "@" not in entry:
            if sender_domain_matches(domain, entry.removeprefix("@")):
                return True
        elif address == entry:
            return True
    return False


def document_kind(message: Message, status_senders: frozenset[str]) -> str | None:
    if is_status_sender(message.sender, status_senders):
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


def calendar_word(name: str) -> bool:
    words = name.lower().rstrip(".").split()
    return len(words) == 1 and words[0] in CALENDAR_WORDS


def name_word(word: str) -> str:
    return POSSESSIVE_END.sub("", word).rstrip(".").lower()


def leading_name(text: str) -> str:
    return " ".join(takewhile(lambda word: name_word(word) not in NOT_NAME_WORDS, text.split()))


def trailing_name(text: str) -> str:
    kept = takewhile(lambda word: name_word(word) not in NOT_NAME_WORDS, reversed(text.split()))
    return " ".join(reversed(list(kept)))


def named_persons(text: str) -> list[str]:
    found = [PARENTHETICAL.sub("", label.group(1)).strip() for label in PERSON_LABEL.finditer(text)]
    for pattern in PERSON_MENTIONS:
        names = (leading_name(mention.group(1)) for mention in pattern.finditer(text))
        found.extend(name for name in names if name and not calendar_word(name))
    found.extend(
        trailing_name(POSSESSIVE_END.sub("", mention.group(1)))
        for mention in POSSESSIVE_PERSON.finditer(text)
        if POSSESSIVE_END.search(mention.group(1))
    )
    return [POSSESSIVE_END.sub("", name.strip(" .,")) for name in found if re.search(r"[A-Za-z]", name)]
