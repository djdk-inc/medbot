import json
from datetime import date, timedelta
from pathlib import Path

import pytest
from medbot.cli import app
from medbot.home import MedbotError
from typer.testing import CliRunner

RUNNER = CliRunner()
LAST_FILL = date(2026, 11, 1)
SUPPLY = 30
DUE = LAST_FILL + timedelta(days=SUPPLY)
RX = "RX-2001"
REFILL = {
    "rx": RX,
    "drug": "Examplol 10 mg",
    "prescriber": "Example Primary Care",
    "portal": "tebra",
    "pharmacy": "Walgreens #10001",
    "last_fill": LAST_FILL.isoformat(),
    "days_supply": SUPPLY,
}


class Loop:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.refills = root / "refills.jsonl"
        self.status = root / "rx.json"
        self.outbox = root / "outbox.jsonl"
        self.trace = root / "traces.jsonl"
        self.ledger = root / "ledger.jsonl"
        self.portal = root / "portal.json"
        self.refills.write_text(json.dumps(REFILL) + "\n", encoding="utf-8")
        self.portal.write_text(json.dumps({"portal": "tebra", "inbox": [], "sent": []}), encoding="utf-8")
        self.read_as([])

    def read_as(self, prescriptions: list[dict[str, str]]) -> None:
        data = {"pharmacy": "Walgreens #10001", "prescriptions": prescriptions}
        self.status.write_text(json.dumps(data), encoding="utf-8")

    def pharmacy_shows(self, state: str, day: date) -> None:
        self.read_as([{"rx": RX, "drug": "Examplol 10 mg", "status": state, "date": day.isoformat()}])

    def run(self, today: date) -> list[dict[str, object]]:
        args = ["rx", "refill", "--today", today.isoformat(), "--refills", str(self.refills)]
        args += ["--rx", str(self.status), "--outbox", str(self.outbox), "--trace", str(self.trace)]
        args += ["--ledger", str(self.ledger)]
        result = RUNNER.invoke(app, args)
        assert result.exit_code == 0, result.output
        return [json.loads(line) for line in result.stdout.splitlines()]

    def step(self, today: date) -> object:
        return next(row["step"] for row in self.run(today) if row.get("rx") == RX and "step" in row)

    def drafts(self) -> list[dict[str, object]]:
        if not self.outbox.exists():
            return []
        return [json.loads(line) for line in self.outbox.read_text(encoding="utf-8").splitlines() if line.strip()]

    def approve(self, draft_id: str) -> None:
        args = ["portal", "approve", draft_id, "--outbox", str(self.outbox), "--recorded", str(self.portal)]
        result = RUNNER.invoke(app, [*args, "--trace", str(self.trace)])
        assert result.exit_code == 0, result.output

    def sent(self) -> list[dict[str, object]]:
        return json.loads(self.portal.read_text(encoding="utf-8"))["sent"]

    def closed(self) -> list[dict[str, object]]:
        if not self.ledger.exists():
            return []
        rows = [json.loads(line) for line in self.ledger.read_text(encoding="utf-8").splitlines() if line.strip()]
        return [row for row in rows if row.get("event") == "refill_closed"]

    def state(self) -> tuple[object, ...]:
        trace = json.loads("[" + ",".join(self.trace.read_text(encoding="utf-8").splitlines()) + "]")
        applied = sorted(str(row["id"]) for row in trace if row.get("result") == "Applied")
        return (self.drafts(), len(self.closed()), applied, self.sent())


@pytest.fixture
def loop(tmp_path: Path) -> Loop:
    return Loop(tmp_path)


@pytest.mark.parametrize("late", [0, 1, 6])
def test_fr33_a_due_refill_drafts_one_portal_message_to_the_prescriber(loop: Loop, late: int) -> None:
    loop.run(DUE + timedelta(days=late))
    drafts = loop.drafts()
    assert [(d["portal"], d["provider"], d["kind"]) for d in drafts] == [("tebra", "Example Primary Care", "refill")]


@pytest.mark.parametrize("early", [1, 10])
def test_fr33_a_refill_not_yet_due_drafts_nothing(loop: Loop, early: int) -> None:
    loop.run(DUE - timedelta(days=early))
    assert loop.drafts() == []


def test_fr33_the_draft_waits_for_approval(loop: Loop) -> None:
    loop.run(DUE)
    loop.run(DUE + timedelta(days=1))
    assert loop.sent() == []


def test_fr33_approve_sends_the_draft_once(loop: Loop) -> None:
    loop.run(DUE)
    draft_id = str(loop.drafts()[0]["id"])
    loop.approve(draft_id)
    loop.approve(draft_id)
    assert [row["id"] for row in loop.sent()] == [draft_id]


def test_fr33_one_draft_per_refill_cycle(loop: Loop) -> None:
    for late in (0, 1, 7, 20):
        loop.run(DUE + timedelta(days=late))
    assert len(loop.drafts()) == 1


@pytest.mark.parametrize(
    ("state", "step"),
    [("sent", "at_pharmacy"), ("in_progress", "at_pharmacy"), ("ready", "ready"), ("picked_up", "closed")],
)
def test_fr33_the_loop_advances_on_read_status(loop: Loop, state: str, step: str) -> None:
    loop.run(DUE)
    loop.pharmacy_shows(state, DUE + timedelta(days=1))
    assert loop.step(DUE + timedelta(days=2)) == step


@pytest.mark.parametrize("state", ["sent", "ready", "picked_up"])
def test_fr33_a_status_from_before_the_cycle_does_not_advance_it(loop: Loop, state: str) -> None:
    loop.run(DUE)
    loop.pharmacy_shows(state, LAST_FILL)
    assert loop.step(DUE + timedelta(days=1)) == "drafted"
    assert loop.closed() == []


def test_fr33_a_ready_refill_left_too_long_is_nudged(loop: Loop) -> None:
    loop.run(DUE)
    loop.pharmacy_shows("ready", DUE + timedelta(days=1))
    rows = loop.run(DUE + timedelta(days=5))
    assert [row["rx"] for row in rows if row.get("nudge") == "pickup"] == [RX]


def test_fr33_picked_up_closes_the_loop_with_one_ledger_row(loop: Loop) -> None:
    loop.run(DUE)
    loop.pharmacy_shows("picked_up", DUE + timedelta(days=2))
    loop.run(DUE + timedelta(days=3))
    loop.run(DUE + timedelta(days=4))
    assert [row["rx"] for row in loop.closed()] == [RX]


def test_fr33_the_next_cycle_drafts_again_after_pickup(loop: Loop) -> None:
    picked = DUE + timedelta(days=2)
    loop.run(DUE)
    loop.pharmacy_shows("picked_up", picked)
    loop.run(picked)
    loop.run(picked + timedelta(days=SUPPLY - 1))
    assert len(loop.drafts()) == 1
    loop.run(picked + timedelta(days=SUPPLY))
    assert len(loop.drafts()) == 2


@pytest.mark.parametrize("state", [None, "sent", "ready", "picked_up"])
def test_fr33_a_rerun_adds_nothing(loop: Loop, state: str | None) -> None:
    loop.run(DUE)
    if state is not None:
        loop.pharmacy_shows(state, DUE + timedelta(days=1))
    later = DUE + timedelta(days=5)
    loop.run(later)
    before = loop.state()
    loop.run(later)
    assert loop.state() == before


@pytest.mark.parametrize("state", ["sent", "in_progress", "ready", "picked_up"])
def test_fr33_a_rerun_adds_nothing_when_the_status_moved_before_the_first_run(loop: Loop, state: str) -> None:
    loop.pharmacy_shows(state, DUE + timedelta(days=1))
    later = DUE + timedelta(days=5)
    loop.run(later)
    before = loop.state()
    loop.run(later)
    assert loop.state() == before


@pytest.mark.parametrize("copies", [2, 3])
def test_fr33_repeated_refill_rows_run_one_loop(loop: Loop, copies: int) -> None:
    loop.refills.write_text((json.dumps(REFILL) + "\n") * copies, encoding="utf-8")
    loop.run(DUE)
    loop.pharmacy_shows("ready", DUE + timedelta(days=1))
    rows = loop.run(DUE + timedelta(days=6))
    assert len([row for row in rows if row.get("nudge") == "pickup"]) == 1
    assert len([row for row in rows if row.get("rx") == RX and "step" in row]) == 1


def test_fr33_the_nudge_dates_from_the_first_ready_read(loop: Loop) -> None:
    loop.run(DUE)
    first, second = DUE + timedelta(days=1), DUE + timedelta(days=2)
    loop.read_as([{"rx": RX, "drug": "d", "status": "ready", "date": day.isoformat()} for day in (first, second)])
    rows = loop.run(DUE + timedelta(days=8))
    assert [row["ready_since"] for row in rows if row.get("nudge") == "pickup"] == [first.isoformat()]


@pytest.mark.parametrize(
    "change",
    [
        {"days_supply": -5},
        {"days_supply": 0},
        {"days_supply": "thirty"},
        {"last_fill": "11/01/2026"},
        {"rx": None},
    ],
)
def test_fr33_a_malformed_refill_row_stops_and_writes_nothing(loop: Loop, change: dict[str, object]) -> None:
    row = {key: value for key, value in {**REFILL, **change}.items() if value is not None}
    loop.refills.write_text(json.dumps(row) + "\n", encoding="utf-8")
    args = ["rx", "refill", "--today", DUE.isoformat(), "--refills", str(loop.refills), "--rx", str(loop.status)]
    args += ["--outbox", str(loop.outbox), "--trace", str(loop.trace), "--ledger", str(loop.ledger)]
    result = RUNNER.invoke(app, args)
    assert isinstance(result.exception, MedbotError)
    assert not loop.outbox.exists() and not loop.trace.exists()


def test_fr33_a_garbage_refills_line_stops(loop: Loop) -> None:
    loop.refills.write_text("{not json\n", encoding="utf-8")
    args = ["rx", "refill", "--today", DUE.isoformat(), "--refills", str(loop.refills), "--rx", str(loop.status)]
    args += ["--outbox", str(loop.outbox), "--trace", str(loop.trace), "--ledger", str(loop.ledger)]
    assert isinstance(RUNNER.invoke(app, args).exception, MedbotError)


def test_fr33_a_status_history_closes_every_cycle_it_covers(loop: Loop) -> None:
    first = DUE + timedelta(days=3)
    second = first + timedelta(days=SUPPLY + 2)
    shows = [("sent", DUE), ("picked_up", first), ("picked_up", second), ("ready", second + timedelta(days=SUPPLY))]
    loop.read_as([{"rx": RX, "drug": "d", "status": state, "date": day.isoformat()} for state, day in shows])
    loop.run(second + timedelta(days=SUPPLY + 1))
    assert [row["picked_up"] for row in loop.closed()] == [first.isoformat(), second.isoformat()]
    assert len(loop.drafts()) == 3


@pytest.mark.parametrize("broken", ["trace", "outbox"])
def test_fr33_a_corrupt_trace_or_outbox_stops(loop: Loop, broken: str) -> None:
    (loop.trace if broken == "trace" else loop.outbox).write_text("{not json\n", encoding="utf-8")
    args = ["rx", "refill", "--today", DUE.isoformat(), "--refills", str(loop.refills), "--rx", str(loop.status)]
    args += ["--outbox", str(loop.outbox), "--trace", str(loop.trace), "--ledger", str(loop.ledger)]
    assert isinstance(RUNNER.invoke(app, args).exception, MedbotError)


def test_fr33_read_only_plans_each_cycle_once(loop: Loop, monkeypatch: pytest.MonkeyPatch) -> None:
    first = DUE + timedelta(days=1)
    second = first + timedelta(days=SUPPLY + 1)
    shows = [("picked_up", first), ("picked_up", second)]
    loop.read_as([{"rx": RX, "drug": "d", "status": state, "date": day.isoformat()} for state, day in shows])
    monkeypatch.setenv("MEDBOT_READ_ONLY", "1")
    rows = loop.run(second + timedelta(days=1))
    closed = [row["cycle"] for row in rows if row.get("step") == "closed"]
    assert closed == [DUE.isoformat(), (first + timedelta(days=SUPPLY)).isoformat()]
