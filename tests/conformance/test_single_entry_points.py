import functools
import os
import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
SKIP = {".git", ".venv", "work", "dist", "release", "node_modules", "__pycache__"}
SUFFIXES = {".toml", ".py", ".json", ".yml", ".yaml"}


@functools.cache
def text_files() -> tuple[Path, ...]:
    found: list[Path] = []
    for folder, folders, files in os.walk(ROOT):
        folders[:] = [name for name in folders if name not in SKIP]
        found.extend(Path(folder) / name for name in files if name not in SKIP)
    return tuple(path for path in found if path.suffix in SUFFIXES and path.name != "uv.lock")


def defined_in(pattern: re.Pattern[str]) -> set[str]:
    return {str(path.relative_to(ROOT)) for path in text_files() if pattern.search(path.read_text(encoding="utf-8"))}


def test_the_version_lives_only_in_pyproject() -> None:
    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    assert defined_in(re.compile(rf"\bversion\b\W+{re.escape(str(version))}\b")) == {"pyproject.toml"}


def test_budget_numbers_live_only_in_budgets_toml() -> None:
    assert defined_in(re.compile(r"^full_seconds\s*=", flags=re.MULTILINE)) == {"budgets.toml"}


def test_the_directive_map_lives_only_in_enforcement_toml() -> None:
    assert defined_in(re.compile(r"^directives_through\s*=", flags=re.MULTILINE)) == {"enforcement.toml"}
