import sys
import tomllib
from pathlib import Path
from typing import Any, cast

ROOT = Path(__file__).resolve().parent.parent.parent


def load() -> dict[str, object]:
    return tomllib.loads((ROOT / "enforcement.toml").read_text(encoding="utf-8"))


def entries() -> dict[int, dict[str, Any]]:
    raw = cast(dict[str, dict[str, Any]], load()["directive"])
    return {int(key): value for key, value in raw.items()}


def test_every_directive_has_an_entry() -> None:
    through = load()["directives_through"]
    assert isinstance(through, int)
    missing = [number for number in range(1, through + 1) if number not in entries()]
    assert missing == [], f"directives with no enforcement entry: {missing}"


def test_every_mechanism_exists() -> None:
    dangling = [
        f"{number}: {path}"
        for number, entry in entries().items()
        for path in list(entry.get("enforced_by", []))
        if not (ROOT / str(path).split("::")[0]).exists()
    ]
    assert dangling == [], f"enforcement paths that do not exist: {dangling}"


def test_prose_only_directives_name_a_reason() -> None:
    unexplained = [
        n for n, entry in entries().items() if not entry.get("enforced_by") and not entry.get("prose_reason")
    ]
    assert unexplained == [], f"directives with neither a mechanism nor a prose reason: {unexplained}"


def test_coverage_is_reported() -> None:
    by_code = [n for n, entry in entries().items() if entry.get("enforced_by")]
    prose = [n for n, entry in entries().items() if not entry.get("enforced_by")]
    sys.stdout.write(f"enforced by code: {len(by_code)}/{len(entries())}; prose-only: {prose}\n")
    assert len(by_code) + len(prose) == len(entries())
