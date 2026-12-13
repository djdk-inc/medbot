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
NAME_PART = r"[A-Za-z]+(?:[-'\u2019][A-Za-z]+)*"
FIRST_NAME_PART = re.compile(r"(" + NAME_PART + r"\.?)(?![A-Za-z0-9])")
NEXT_NAME_PART = re.compile(r"[ \t]+(" + NAME_PART + r"\.?)(?![A-Za-z0-9])")
NAME_PARTS_BEFORE = re.compile(r"(?<![A-Za-z0-9'\u2019.-])((?:" + NAME_PART + r"\.?[ \t]+){0,4})$")
NAME_RUN_LIMIT = 6
DAY_NUMBER_NEXT = re.compile(r"[ \t]*\d")
PERSON_ROLE = (
    r"(?<![A-Za-z])(?i:patient|member|participant|claimant|dependent|dependant|spouse|child|son|daughter"
    r"|subscriber|beneficiary|insured)"
)
NAME_GAP = r"(?:[ \t]*[,:;(][ \t]*|[ \t]+[-\u2013\u2014][ \t]+|[ \t]*[\u2013\u2014][ \t]*|[ \t]+)"
CLAIM_NOUN = r"(?i:claims?|reimbursements?|expenses?)"
NAME_INTRODUCERS = (
    re.compile(PERSON_ROLE + NAME_GAP),
    re.compile(
        r"\b" + CLAIM_NOUN + r"(?:[ \t]+(?i:submitted|filed|made))?[ \t]+(?i:for|on[ \t]+behalf[ \t]+of)" + NAME_GAP
    ),
    re.compile(r"(?i:\bon[ \t]+behalf[ \t]+of)" + NAME_GAP),
)
POSSESSIVE_CLAIM = re.compile(r"(?<![A-Za-z0-9'\u2019-])(" + NAME_PART + r")['\u2019][sS][ \t]+" + CLAIM_NOUN + r"\b")
POSSESSIVE_END = re.compile(r"['\u2019][sS]$")
PERSON_LABEL = re.compile(
    r"^[ \t]*(?:patient|member|participant|claimant|dependent|dependant|subscriber|employee|beneficiary|insured)"
    r"(?:[ \t]+name)?[ \t]*(?:[:;]|[ \t][-\u2013\u2014]|[\u2013\u2014])[ \t]*(.*?)[ \t]*$",
    re.IGNORECASE | re.MULTILINE,
)
TITLE_ABBREVIATIONS = frozenset({"dr", "mr", "mrs", "ms", "mx", "jr", "sr", "st"})
CONNECTOR_WORDS = frozenset({"and", "or", "&"})
NAME_LIKE_FUNCTION_WORDS = frozenset({"a", "an", "do", "to", "so", "no", "on", "in"})
FUNCTION_WORDS = frozenset(
    {
        *("of", "for", "at", "by", "from", "with", "as", "is", "are", "was", "were", "be", "been", "being", "has"),
        *("have", "had", "does", "did", "the", "your", "you", "our", "their", "his", "her", "its", "this", "that"),
        *("these", "those", "which", "who", "whose", "it", "we", "us", "not", "per", "via", "since", "until", "after"),
        *("before", "about", "under", "during", "into", "than", "then", "if", "because", "please", "now", "here"),
        *("there", "also", "only", "all", "any", "each", "every", "other", "new", "more", "same", "below", "above"),
    }
)
RUN_END_WORDS = frozenset(
    {
        *("claim", "claims", "reimbursement", "reimbursements", "expense", "expenses", "paid", "denied", "approved"),
        *("reimbursed", "pending", "received", "processed", "submitted", "filed", "dated", "totaling", "totalling"),
    }
)
NOT_A_PERSON_WORDS = frozenset(
    {
        *("account", "accounts", "id", "number", "portal", "website", "site", "app", "login", "online", "profile"),
        *("services", "service", "relations", "affairs", "support", "help", "helpline", "hotline", "line", "desk"),
        *("team", "department", "dept", "center", "centre", "unit", "office", "hub", "group", "staff", "agent"),
        *("agents", "representative", "representatives", "specialist", "specialists", "coordinator", "liaison"),
        *("navigator", "concierge", "advocate", "advocates", "advocacy", "financial", "finance", "billing", "pay"),
        *("pays", "payment", "payments", "owes", "owe", "owed", "due", "responsibility", "liability", "portion"),
        *("share", "cost", "costs", "amount", "amounts", "total", "totals", "balance", "balances", "deductible"),
        *("deductibles", "coinsurance", "copay", "copays", "copayment", "copayments", "out-of-pocket", "pocket"),
        *("maximum", "limit", "limits", "allowed", "allowance", "eligible", "eligibility", "coverage", "covered"),
        *("benefit", "benefits", "plan", "plans", "policy", "policies", "insurance", "insurer", "network", "fsa"),
        *("hsa", "hra", "dcfsa", "lpfsa", "eob", "dos", "usd", "name", "names", "dob", "birth", "date", "dates"),
        *("day", "days", "week", "weeks", "month", "months", "year", "years", "today", "yesterday", "tomorrow"),
        *("status", "update", "updates", "record", "records", "history", "information", "info", "details"),
        *("summary", "statement", "statements", "letter", "notice", "notices", "document", "documents"),
        *("documentation", "form", "forms", "receipt", "receipts", "invoice", "invoices", "itemized", "attached"),
        *("attachment", "attachments", "copy", "communications", "newsletter", "survey", "feedback", "satisfaction"),
        *("experience", "education", "resources", "resource", "rights", "responsibilities", "privacy", "handbook"),
        *("guide", "card", "cards", "request", "requests", "inquiry", "inquiries", "question", "questions"),
        *("assistance", "processing", "review", "reviewed", "submission", "submissions", "rendered", "provided"),
        *("visit", "visits", "appointment", "appointments", "provider", "providers", "physician", "physicians"),
        *("dentist", "optometrist", "therapist", "pharmacist", "medical", "dental", "vision", "pharmacy"),
        *("prescription", "prescriptions", "rx", "medication", "medications", "drug", "drugs", "supplies"),
        *("supply", "equipment", "device", "devices", "glasses", "eyeglasses", "sunglasses", "frames", "contacts"),
        *("contact", "lenses", "lens", "eye", "eyes", "exam", "exams", "examination", "checkup", "check-up"),
        *("physical", "therapy", "therapies", "occupational", "speech", "massage", "chiropractic", "chiropractor"),
        *("acupuncture", "orthodontia", "orthodontic", "orthodontics", "braces", "aligners", "cleaning"),
        *("cleanings", "filling", "fillings", "crown", "crowns", "extraction", "implant", "implants", "x-ray"),
        *("x-rays", "xray", "imaging", "mri", "ct", "scan", "scans", "ultrasound", "lab", "labs", "laboratory"),
        *("test", "tests", "testing", "screening", "screenings", "bloodwork", "blood", "work", "vaccine"),
        *("vaccines", "vaccination", "vaccinations", "immunization", "immunizations", "flu", "shot", "shots"),
        *("urgent", "emergency", "er", "room", "hospital", "hospitalization", "clinic", "outpatient", "inpatient"),
        *("surgery", "surgical", "procedure", "procedures", "treatment", "treatments", "care", "health"),
        *("healthcare", "mental", "behavioral", "counseling", "psychiatry", "psychology", "dermatology"),
        *("pediatric", "pediatrics", "maternity", "prenatal", "postnatal", "fertility", "hearing", "aid", "aids"),
        *("routine", "annual", "preventive", "preventative", "wellness", "primary", "specialty", "general"),
        *("family", "additional", "following", "full", "partial"),
    }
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


def bare_word(word: str) -> str:
    return POSSESSIVE_END.sub("", word).rstrip(".").lower()


def is_title_case(word: str) -> bool:
    letters = POSSESSIVE_END.sub("", word).rstrip(".")
    return len(letters) > 1 and letters[0].isupper() and letters[1:].islower()


def is_function_word(word: str) -> bool:
    bare = bare_word(word)
    if bare in NAME_LIKE_FUNCTION_WORDS:
        return not is_title_case(word)
    return bare in FUNCTION_WORDS or bare in CONNECTOR_WORDS


def ends_name_run(word: str) -> bool:
    return bare_word(word) in RUN_END_WORDS or (is_function_word(word) and bare_word(word) not in CONNECTOR_WORDS)


def run_goes_on(word: str) -> bool:
    if POSSESSIVE_END.search(word):
        return False
    return not word.endswith(".") or len(word) == 2 or bare_word(word) in TITLE_ABBREVIATIONS


def name_run_after(text: str, start: int) -> str:
    first = FIRST_NAME_PART.match(text, start)
    if first is None or is_function_word(first.group(1)):
        return ""
    if bare_word(first.group(1)) in CALENDAR_WORDS and DAY_NUMBER_NEXT.match(text, first.end()):
        return ""
    parts = [first.group(1)]
    end = first.end()
    while len(parts) < NAME_RUN_LIMIT and run_goes_on(parts[-1]):
        following = NEXT_NAME_PART.match(text, end)
        if following is None or ends_name_run(following.group(1)):
            break
        parts.append(following.group(1))
        end = following.end()
    return " ".join(parts)


def name_run_before(text: str, possessive: re.Match[str]) -> str:
    line_start = text.rfind("\n", 0, possessive.start()) + 1
    before = NAME_PARTS_BEFORE.search(text, line_start, possessive.start())
    parts = before.group(1).split() if before else []
    kept = list(takewhile(lambda word: not ends_name_run(word) and run_goes_on(word), reversed(parts)))
    return " ".join([*reversed(kept[: NAME_RUN_LIMIT - 1]), possessive.group(1)])


def person_words(name: str) -> list[str]:
    words = re.findall(r"[A-Za-z]+(?:[-'\u2019][A-Za-z]+)*\.?|&", name)
    kept = [word for word in words if not is_function_word(word)]
    return [bare_word(word) for word in kept if bare_word(word) not in NOT_A_PERSON_WORDS | RUN_END_WORDS]


def named_persons(text: str) -> list[str]:
    found = [PARENTHETICAL.sub("", label.group(1)).strip() for label in PERSON_LABEL.finditer(text)]
    for pattern in NAME_INTRODUCERS:
        found.extend(name_run_after(text, mention.end()) for mention in pattern.finditer(text))
    found.extend(name_run_before(text, mention) for mention in POSSESSIVE_CLAIM.finditer(text))
    return [name for name in found if person_words(name)]
