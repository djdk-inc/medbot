from dataclasses import asdict, dataclass
from pathlib import Path

from medbot.effects import append_jsonl, read_jsonl


@dataclass(frozen=True)
class Draft:
    id: str
    kind: str
    portal: str
    provider: str
    service: str
    at: str
    text: str


def drafts(path: Path) -> list[Draft]:
    return [Draft(**{key: str(row[key]) for key in Draft.__dataclass_fields__}) for row in read_jsonl(path)]


def queue(path: Path, draft: Draft) -> bool:
    if any(known.id == draft.id for known in drafts(path)):
        return False
    append_jsonl(path, [asdict(draft)])
    return True
