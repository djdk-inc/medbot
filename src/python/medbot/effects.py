import hashlib
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from medbot import readonly
from medbot.home import MedbotError

Result = Literal["Applied", "AlreadyApplied", "Failed"]


@dataclass(frozen=True)
class Receipt:
    result: Result
    expected: str = ""
    actual: str = ""
    extra: dict[str, Any] = field(default_factory=dict[str, Any])

    def payload(self) -> dict[str, Any]:
        failed = {"expected": self.expected, "actual": self.actual} if self.result == "Failed" else {}
        return {"result": self.result, **self.extra, **failed}


def effect_id(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()[:16]


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    try:
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    except ValueError as error:
        raise MedbotError(f"{path} has a line that is not JSON") from error


def append_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    if not rows or not readonly.allow("append", str(path)):
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as out:
        out.write("".join(json.dumps(row) + "\n" for row in rows))


def applied_ids(trace: Path) -> frozenset[str]:
    return frozenset(str(row["id"]) for row in read_jsonl(trace) if row.get("result") == "Applied")


def emit(payload: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload) + "\n")
