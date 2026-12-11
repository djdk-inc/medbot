import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Annotated

import typer

from medbot import mailbox
from medbot.effects import emit
from medbot.home import resolve_home
from medbot.mailbox import Mail

STORE_IN_SUBJECT = re.compile(r"Walgreens\s+Drug Store\s+#(?P<store>\d+)")
STORE_IN_ORDER = re.compile(r"Rx:\s*\S+-(?P<store>\d+)")
STORE_IN_LOCATOR = re.compile(r"locator/store/id=(?P<store>\d+)")
PICKUP = re.compile(
    r"\*Pickup date and time\*\s*(?P<when>[A-Za-z]{3}, [A-Za-z]{3} \d{1,2}, \d{4} - \d{1,2}:\d{2} [AP]M)"
)
LAST_REFILL = re.compile(r"last refill", re.IGNORECASE)


@dataclass(frozen=True)
class Rule:
    brand: str
    domains: tuple[str, ...]
    subject: re.Pattern[str]
    status: str
    store: re.Pattern[str]
    store_from_subject: bool = False


@dataclass(frozen=True)
class Seen:
    mail: Mail
    status: str


@dataclass(frozen=True)
class Pickup:
    pharmacy: str
    status: str
    pickup_at: str | None
    last_refill: bool
    source: str | None

    def payload(self) -> dict[str, object]:
        return {
            "pharmacy": self.pharmacy,
            "status": self.status,
            "pickup_at": self.pickup_at,
            "last_refill": self.last_refill,
            "source": self.source,
        }


RULES: tuple[Rule, ...] = (
    Rule("Walgreens", (), re.compile(r"has been sent to Walgreens", re.IGNORECASE), "sent", STORE_IN_SUBJECT, True),
    Rule(
        "Walgreens",
        ("rxorder.walgreens.com",),
        re.compile(r"received your Rx order", re.IGNORECASE),
        "ordered",
        STORE_IN_ORDER,
    ),
    Rule(
        "Walgreens",
        ("rxorder.walgreens.com",),
        re.compile(r"Rx (is|are) ready for pickup", re.IGNORECASE),
        "ready",
        STORE_IN_LOCATOR,
    ),
    Rule(
        "Walgreens",
        ("eml.walgreens.com",),
        re.compile(r"time to refill your prescription", re.IGNORECASE),
        "refill_due",
        STORE_IN_LOCATOR,
    ),
)


def applies(rule: Rule, mail: Mail) -> bool:
    domain = mailbox.sender_domain(mail.sender)
    in_domain = not rule.domains or any(domain == d or domain.endswith("." + d) for d in rule.domains)
    return in_domain and rule.subject.search(mail.subject) is not None


def classify(mail: Mail) -> tuple[str, str] | None:
    for rule in RULES:
        if not applies(rule, mail):
            continue
        text = mail.subject if rule.store_from_subject else mail.body
        found = rule.store.search(text)
        if found is not None:
            return f"{rule.brand} #{found['store']}", rule.status
    return None


def pickup_at(mail: Mail) -> str | None:
    found = PICKUP.search(mail.body)
    if found is None:
        return None
    return datetime.strptime(found["when"], "%a, %b %d, %Y - %I:%M %p").strftime("%Y-%m-%dT%H:%M")


def summarize(pharmacy: str, history: list[Seen]) -> Pickup:
    if not history:
        return Pickup(pharmacy, "unknown", None, False, None)
    deciding = history[-1]
    last = any(LAST_REFILL.search(s.mail.subject + " " + s.mail.body) for s in history)
    return Pickup(pharmacy, deciding.status, pickup_at(deciding.mail), last, deciding.mail.id)


def track(mails: list[Mail], wanted: list[str]) -> list[Pickup]:
    seen: dict[str, list[Seen]] = {}
    for mail in sorted(mails, key=lambda m: m.date):
        hit = classify(mail)
        if hit is not None:
            seen.setdefault(hit[0], []).append(Seen(mail, hit[1]))
    names = {name.lower(): name for name in seen}
    pharmacies = [names.get(w.lower(), w) for w in wanted] if wanted else list(seen)
    return [summarize(name, seen.get(name, [])) for name in pharmacies]


def register(app: typer.Typer) -> None:
    @app.command()
    def pickups(
        mail: Annotated[Path | None, typer.Option(help="Mail jsonl; default is the home mailbox.")] = None,
        pharmacy: Annotated[list[str] | None, typer.Option(help="Pharmacy to report; repeatable.")] = None,
    ) -> None:
        path = mail if mail is not None else resolve_home().mail
        for row in track(mailbox.load(path), pharmacy or []):
            emit(row.payload())
