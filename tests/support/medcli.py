import json
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class Ran:
    code: int
    rows: list[dict[str, Any]]
    lines: list[str]
    stderr: str


def medbot(*args: str | Path, cwd: Path | None = None) -> Ran:
    done = subprocess.run(
        [sys.executable, "-m", "medbot", *(str(arg) for arg in args)],
        capture_output=True,
        text=True,
        check=False,
        cwd=cwd,
    )
    rows = [json.loads(line) for line in done.stdout.splitlines() if line.strip().startswith("{")]
    lines = [line for line in done.stdout.splitlines() if line.strip()]
    return Ran(done.returncode, rows, lines, done.stderr)


def write_json(path: Path, data: object) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data) + "\n", encoding="utf-8")
    return path


def write_jsonl(path: Path, rows: list[dict[str, Any]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return path


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def event(event_id: str, summary: str, start: str, end: str, status: str = "confirmed") -> dict[str, Any]:
    return {
        "id": event_id,
        "summary": summary,
        "start": {"dateTime": start},
        "end": {"dateTime": end},
        "status": status,
    }


def empty_sheet(path: Path) -> Path:
    tabs: dict[str, list[list[str]]] = {"vaccines": [], "prescriptions": [], "dental records": [], "physicals": []}
    return write_json(path, {"tabs": tabs})


def sheet_tabs(path: Path) -> dict[str, list[list[str]]]:
    return json.loads(path.read_text(encoding="utf-8"))["tabs"]


def snapshot(*paths: Path) -> dict[str, bytes | None]:
    return {str(path): path.read_bytes() if path.exists() else None for path in paths}
