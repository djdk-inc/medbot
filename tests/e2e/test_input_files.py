import json
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import cast

import pytest

from tests.support.documents import text_pdf
from tests.support.medhome import TODAY, build_home, last_json, medbot, ok

SECOND_EOB = [
    "Explanation of Benefits",
    "Provider: Bright Smile Dental",
    "Date of service: 2026-10-20",
    "Patient responsibility: $95.00",
]

RX_STATUS = {"prescriptions": [{"rx": "RX1", "drug": "Amoxicillin", "status": "ready", "date": "2026-12-01"}]}
SLOTS = {"slots": [{"provider": "Bright Smile Dental", "service": "cleaning", "start": "2026-12-20T09:00", "end": ""}]}

INPUTS = (
    "profile.toml",
    "charges/card.csv",
    "mail/messages.jsonl",
    "mail/attachments/a0/eob.pdf",
    "ledger.jsonl",
    "approvals/*.json",
    "outbox/*/claim.json",
    "outbox/*/*.txt",
    "rx/status.json",
    "slots.json",
    "secrets/gmail_token",
    "runs/*/report.json",
    "reports/latest.md",
)


def empty(data: bytes) -> bytes:
    return b""


def not_utf8(data: bytes) -> bytes:
    middle = data.find(b"\n", len(data) // 2)
    cut = middle + 1 if middle >= 0 else len(data) // 2
    return data[:cut] + b"CAF\xe9 \x80\xff" + data[cut:]


def truncated(data: bytes) -> bytes:
    return data[: max(1, len(data) // 2 - 3)]


def wrong_shape(data: bytes) -> bytes:
    return b'[1, "two", null]\n{"event": 3, "draft_id": [], "charge_ids": 7}\n'


CORRUPTIONS: dict[str, Callable[[bytes], bytes]] = {
    "empty": empty,
    "wrong-shape": wrong_shape,
    "not-utf8": not_utf8,
    "truncated": truncated,
}


def pending_ids(home: Path) -> list[str]:
    items = cast(list[dict[str, object]], last_json(home, "pending", "--json")["pending"])
    return [str(item["draft_id"]) for item in items]


@pytest.fixture(scope="module")
def settled_home(tmp_path_factory: pytest.TempPathFactory) -> Path:
    home = build_home(tmp_path_factory.mktemp("settled") / "home")
    ok(home, "run", "--today", TODAY)
    first = pending_ids(home)
    assert len(first) == 1
    ok(home, "approve", first[0])
    with (home / "charges" / "card.csv").open("a", encoding="utf-8") as handle:
        handle.write("2026-10-20,95.00,BRIGHT SMILE DENT,1111,t7\n")
    (home / "mail" / "attachments" / "a0").mkdir(parents=True)
    (home / "mail" / "attachments" / "a0" / "eob.pdf").write_bytes(text_pdf(SECOND_EOB))
    message = {
        "id": "m7",
        "date": "2026-10-28",
        "from": "eob@insurer.example.com",
        "subject": "Your Explanation of Benefits from Bright Smile Dental",
        "body": "Attached.\n",
        "attachments": ["attachments/a0/eob.pdf"],
    }
    with (home / "mail" / "messages.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(message) + "\n")
    (home / "rx").mkdir()
    (home / "rx" / "status.json").write_text(json.dumps(RX_STATUS), encoding="utf-8")
    (home / "slots.json").write_text(json.dumps(SLOTS), encoding="utf-8")
    (home / "secrets").mkdir()
    (home / "secrets" / "gmail_token").write_text("synthetic-token\n", encoding="utf-8")
    ok(home, "run", "--today", TODAY)
    assert len(pending_ids(home)) == 1
    assert list(home.glob("outbox/*/claim.json")) and list(home.glob("outbox/*/*.txt"))
    return home


def assert_clean(result: subprocess.CompletedProcess[str], command: str, where: str) -> None:
    assert "Traceback" not in result.stderr, where
    lines = [line for line in result.stderr.splitlines() if line.strip()]
    assert all(line.startswith("medbot: ") for line in lines), f"{where}: {result.stderr}"
    if result.returncode == 0 or lines:
        return
    assert command == "check", where
    assert json.loads(result.stdout.splitlines()[-1])["violations"], where


@pytest.mark.parametrize("corruption", sorted(CORRUPTIONS))
@pytest.mark.parametrize("pattern", INPUTS)
def test_fr1_fr7_every_data_home_input_broken_stops_with_a_medbot_error_and_never_a_traceback(
    settled_home: Path, tmp_path: Path, pattern: str, corruption: str
) -> None:
    home = tmp_path / "home"
    shutil.copytree(settled_home, home)
    targets = sorted(home.glob(pattern))
    assert targets, pattern
    for target in targets:
        target.write_bytes(CORRUPTIONS[corruption](target.read_bytes()))
    ledger_before = (home / "ledger.jsonl").read_bytes()
    results = {
        "run": medbot(home, "run", "--today", TODAY),
        "check": medbot(home, "check"),
        "metric": medbot(home, "metric", "--today", TODAY),
        "pending": medbot(home, "pending"),
    }
    for command, result in results.items():
        assert_clean(result, command, f"{command} with {pattern} {corruption}")
    if results["run"].returncode != 0:
        assert results["metric"].returncode != 0
        assert results["metric"].stdout == ""
    ledger_after = (home / "ledger.jsonl").read_bytes()
    assert ledger_after[: len(ledger_before)] == ledger_before
    if pattern == "ledger.jsonl" and corruption != "empty":
        for command in ("run", "check"):
            assert results[command].stderr.startswith("medbot: ledger.jsonl: line "), results[command].stderr
        assert ledger_after == ledger_before
