import json
from pathlib import Path

import pytest
from medbot.cli import app
from typer.testing import CliRunner

RUNNER = CliRunner()
SERVICE = "dental cleaning"
PROVIDER = "Bright Smile Dental"


def lines(text: str) -> list[dict[str, str]]:
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def setup(tmp_path: Path) -> dict[str, Path]:
    calendar = tmp_path / "cal.json"
    calendar.write_text('{"events": []}\n', encoding="utf-8")
    slots = tmp_path / "slots.json"
    offered = [
        {"provider": PROVIDER, "service": SERVICE, "start": f"2026-12-{day}T09:00", "end": f"2026-12-{day}T10:00"}
        for day in (18, 19)
    ]
    slots.write_text(json.dumps({"slots": offered}) + "\n", encoding="utf-8")
    return {
        "calendar": calendar,
        "outbox": tmp_path / "outbox.jsonl",
        "trace": tmp_path / "traces.jsonl",
        "slots": slots,
    }


def run(paths: dict[str, Path], *args: str) -> list[dict[str, str]]:
    flags = [f"--{key}={value}" for key, value in paths.items()]
    result = RUNNER.invoke(app, [*args, *flags], catch_exceptions=False)
    assert result.exit_code == 0
    return lines(result.output)


def book(paths: dict[str, Path], at: str = "2026-12-18T09:00") -> list[dict[str, str]]:
    return run(paths, "book", "--service", SERVICE, "--provider", PROVIDER, "--at", at, "--portal", "tebra")


def move(paths: dict[str, Path], at: str = "2026-12-19T09:00") -> list[dict[str, str]]:
    return run(paths, "reschedule", "--service", SERVICE, "--at", at, "--portal", "tebra")


def holds(paths: dict[str, Path]) -> list[dict[str, str]]:
    return run({"calendar": paths["calendar"]}, "holds")


def trace(paths: dict[str, Path]) -> list[dict[str, str]]:
    return lines(paths["trace"].read_text(encoding="utf-8"))


def test_book_drafts_and_holds(tmp_path: Path) -> None:
    paths = setup(tmp_path)
    [out] = book(paths)
    assert out["result"] == "Applied"
    assert list(out) == ["result", "draft_id", "draft"]
    for part in (SERVICE, PROVIDER, "2026-12-18T09:00"):
        assert part in out["draft"]
    assert holds(paths) == [{"service": SERVICE, "at": "2026-12-18T09:00", "status": "tentative"}]
    assert len(lines(paths["outbox"].read_text(encoding="utf-8"))) == 1


def test_book_twice_one_hold(tmp_path: Path) -> None:
    paths = setup(tmp_path)
    book(paths)
    [again] = book(paths)
    assert again["result"] == "AlreadyApplied"
    assert len(holds(paths)) == 1
    assert len(lines(paths["outbox"].read_text(encoding="utf-8"))) == 1


def test_reschedule_moves_hold_and_drafts(tmp_path: Path) -> None:
    paths = setup(tmp_path)
    book(paths)
    [out] = move(paths)
    assert out["result"] == "Applied"
    assert "2026-12-19T09:00" in out["draft"]
    assert holds(paths) == [{"service": SERVICE, "at": "2026-12-19T09:00", "status": "tentative"}]


def test_reschedule_twice_moves_once(tmp_path: Path) -> None:
    paths = setup(tmp_path)
    book(paths)
    move(paths)
    [again] = move(paths)
    assert again["result"] == "AlreadyApplied"
    assert len(holds(paths)) == 1


def test_traces_link_hold_and_rerun_ids(tmp_path: Path) -> None:
    paths = setup(tmp_path)
    for _ in range(2):
        book(paths)
    for _ in range(2):
        move(paths)
    placed, placed_again, moved, moved_again = trace(paths)
    assert [r["result"] for r in (placed, placed_again, moved, moved_again)] == ["Applied", "AlreadyApplied"] * 2
    assert placed["id"] == placed_again["id"]
    assert moved["id"] == moved_again["id"]
    assert moved["hold_id"] == placed["id"] == moved_again["hold_id"]
    assert (moved["from_at"], moved["to_at"]) == ("2026-12-18T09:00", "2026-12-19T09:00")
    assert moved_again["from_at"] == moved["from_at"]


@pytest.mark.parametrize("name", ["book", "reschedule", "holds"])
def test_commands_registered(name: str) -> None:
    assert RUNNER.invoke(app, [name, "--help"]).exit_code == 0


def test_reschedule_without_hold_fails(tmp_path: Path) -> None:
    paths = setup(tmp_path)
    flags = [f"--{key}={value}" for key, value in paths.items()]
    result = RUNNER.invoke(
        app, ["reschedule", "--service", SERVICE, "--at", "2026-12-19T09:00", "--portal", "tebra", *flags]
    )
    assert result.exit_code != 0
