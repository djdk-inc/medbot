import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from medbot.home import ROOT, read_toml

SSN = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
CARD = re.compile(r"\b(?:\d[ -]?){12,18}\d\b")
GIT_INDEX = re.compile(r"^index [0-9a-f]+\.\.[0-9a-f]+( \d{6})?$")
EMAIL = re.compile(r"\b([A-Za-z0-9._%+-]+)@((?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,})\b")


@dataclass(frozen=True)
class Finding:
    kind: str
    where: str


def settings() -> dict[str, Any]:
    return read_toml(ROOT / "config" / "cleanse.toml")


def luhn(digits: str) -> bool:
    total = 0
    for index, char in enumerate(reversed(digits)):
        value = int(char) * (2 if index % 2 else 1)
        total += value - 9 if value > 9 else value
    return total % 10 == 0


def allowed_email(local: str, domain: str) -> bool:
    config = settings()
    domains = cast(list[str], config["allowed_email_domains"])
    locals_ = cast(list[str], config["allowed_email_locals"])
    patterns = cast(list[str], config.get("allowed_email_patterns", []))
    lowered = domain.lower()
    address = f"{local}@{domain}".lower()
    return (
        local.lower() in locals_
        or any(lowered == d or lowered.endswith("." + d) for d in domains)
        or any(re.fullmatch(pattern, address) for pattern in patterns)
    )


def scan_text(text: str, where: str, extra: list[str]) -> list[Finding]:
    found: list[Finding] = []
    if SSN.search(text):
        found.append(Finding("ssn", where))
    for match in CARD.finditer(text):
        digits = re.sub(r"\D", "", match.group(0))
        if 13 <= len(digits) <= 19 and luhn(digits):
            found.append(Finding("card", where))
            break
    if any(not allowed_email(m.group(1), m.group(2)) for m in EMAIL.finditer(text)):
        found.append(Finding("email", where))
    lowered = text.lower()
    if any(item.strip() and item.strip().lower() in lowered for item in extra):
        found.append(Finding("profile", where))
    return found


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True).stdout


def scan_repo(repo: Path, extra: list[str]) -> list[Finding]:
    canaries = set(cast(list[str], settings()["canary_files"]))
    found: list[Finding] = []
    for name in git(repo, "ls-files").splitlines():
        path = repo / name
        if name in canaries or not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        found += scan_text(text, f"tree:{name}", extra)
    excludes = [f":(exclude){name}" for name in sorted(canaries)]
    log = git(repo, "log", "--all", "-p", "--format=commit %H%n%an <%ae>%n%B", "--", ".", *excludes)
    for chunk in re.split(r"^(?=commit [0-9a-f]{40}$)", log, flags=re.MULTILINE):
        if chunk.strip():
            body = "\n".join(line for line in chunk.splitlines() if not GIT_INDEX.match(line))
            found += scan_text(body, f"history:{chunk.split()[1][:12]}", extra)
    return found
