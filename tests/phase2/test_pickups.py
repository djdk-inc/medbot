import json
from pathlib import Path

import pytest
from medbot.cli import app
from typer.testing import CliRunner


def sender(local: str, domain: str) -> str:
    return local + "@" + domain


WALGREENS = "Walgreens #10001"
LOCATOR = "| [](https://www.walgreens.com/locator/store/id=10001) |"

SENT = {
    "id": "s1",
    "date": "2026-05-30",
    "from": sender("medteam", "example-primary.test"),
    "subject": "Your prescription has been sent to Walgreens Drug Store #10001",
    "body": "sent",
}
ORDER = {
    "id": "w1",
    "date": "2026-05-31",
    "from": sender("donotreply", "rxorder.walgreens.com"),
    "subject": "We received your Rx order.",
    "body": "| *Pickup date and time* Tue, Jun 2, 2026 - 11:00 AM *Pickup address* |\n| | Rx: XXXXXXX-10001 Qty: 30 |",
}
READY = {
    "id": "w2",
    "date": "2026-06-02",
    "from": sender("donotreply", "rxorder.walgreens.com"),
    "subject": "Sam, your Rx is ready for pickup",
    "body": LOCATOR,
}
REMINDER = {
    "id": "w3",
    "date": "2026-06-05",
    "from": sender("donotreply", "rxorder.walgreens.com"),
    "subject": "Reminder: Your Rx are ready for pickup. NOTE: This is the last refill for one or more of your Rx",
    "body": LOCATOR,
}
REFILL = {
    "id": "w4",
    "date": "2026-06-25",
    "from": sender("duanereade", "eml.walgreens.com"),
    "subject": "Sam, it's time to refill your prescription",
    "body": LOCATOR,
}


def run(tmp_path: Path, rows: list[dict[str, str]], *args: str) -> list[dict[str, object]]:
    path = tmp_path / "mail.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    result = CliRunner().invoke(app, ["pickups", "--mail", str(path), *args])
    assert result.exit_code == 0, result.output
    return [json.loads(line) for line in result.output.splitlines()]


@pytest.mark.parametrize(
    ("row", "status", "pickup_at", "last_refill"),
    [
        (SENT, "sent", None, False),
        (ORDER, "ordered", "2026-06-02T11:00", False),
        (READY, "ready", None, False),
        (REMINDER, "ready", None, True),
        (REFILL, "refill_due", None, False),
    ],
)
def test_single_mail_status(
    tmp_path: Path, row: dict[str, str], status: str, pickup_at: str | None, last_refill: bool
) -> None:
    assert run(tmp_path, [row]) == [
        {
            "pharmacy": WALGREENS,
            "status": status,
            "pickup_at": pickup_at,
            "last_refill": last_refill,
            "source": row["id"],
        }
    ]


def test_output_key_order(tmp_path: Path) -> None:
    result = run(tmp_path, [SENT])
    assert list(result[0]) == ["pharmacy", "status", "pickup_at", "last_refill", "source"]


def test_latest_mail_decides_and_last_refill_carries(tmp_path: Path) -> None:
    rows = [REFILL, SENT, ORDER, READY, REMINDER]
    assert run(tmp_path, rows) == [
        {"pharmacy": WALGREENS, "status": "refill_due", "pickup_at": None, "last_refill": True, "source": "w4"}
    ]


def test_pharmacy_without_mail_is_unknown(tmp_path: Path) -> None:
    assert run(tmp_path, [], "--pharmacy", "CVS Example") == [
        {"pharmacy": "CVS Example", "status": "unknown", "pickup_at": None, "last_refill": False, "source": None}
    ]


def test_pharmacy_filter_is_case_insensitive_and_ordered(tmp_path: Path) -> None:
    result = run(tmp_path, [ORDER], "--pharmacy", "CVS Example", "--pharmacy", "walgreens #10001")
    assert [(r["pharmacy"], r["status"]) for r in result] == [("CVS Example", "unknown"), (WALGREENS, "ordered")]


def test_unrelated_mail_is_ignored(tmp_path: Path) -> None:
    other = {"id": "x1", "date": "2026-06-01", "from": sender("a", "example.test"), "subject": "hello", "body": LOCATOR}
    assert run(tmp_path, [other]) == []


def test_two_stores_are_reported_separately(tmp_path: Path) -> None:
    second = {**READY, "id": "w9", "body": "https://www.walgreens.com/locator/store/id=20002"}
    result = run(tmp_path, [ORDER, second])
    assert {(r["pharmacy"], r["status"]) for r in result} == {(WALGREENS, "ordered"), ("Walgreens #20002", "ready")}
