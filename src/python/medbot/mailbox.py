import re
from dataclasses import dataclass
from pathlib import Path

from medbot.effects import read_jsonl

RELAY = re.compile(r"^(?P<user>.+?)_at_(?P<domain>[a-z0-9_]+)_(?P<tag>[a-z0-9]+_[a-z0-9]+)@icloud\.com$")


@dataclass(frozen=True)
class Mail:
    id: str
    date: str
    sender: str
    subject: str
    body: str


def original_sender(address: str) -> str:
    found = RELAY.match(address.strip().lower())
    if found is None:
        return address.strip().lower()
    return f"{found['user']}@{found['domain'].replace('_', '.')}"


def sender_domain(address: str) -> str:
    return original_sender(address).rpartition("@")[2]


def load(path: Path) -> list[Mail]:
    return [
        Mail(
            id=str(row["id"]),
            date=str(row["date"]),
            sender=original_sender(str(row.get("from", ""))),
            subject=str(row.get("subject", "")),
            body=str(row.get("body", "")),
        )
        for row in read_jsonl(path)
    ]
