import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

from tests.support.medhome import ROOT, TODAY, build_home


def snapshot(root: Path) -> dict[str, str]:
    return {
        str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def read_only(home: Path, cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "MEDBOT_HOME": str(home),
        "MEDBOT_READ_ONLY": "1",
        "PYTHONPATH": str(ROOT / "src" / "python"),
    }
    return subprocess.run(
        [sys.executable, "-m", "medbot", *args], capture_output=True, text=True, env=env, cwd=cwd, check=False
    )


def planned(done: subprocess.CompletedProcess[str]) -> list[str]:
    last = json.loads(done.stdout.strip().splitlines()[-1])
    assert last["read_only"] is True
    return [str(row["would"]) for row in last["planned"]]


def test_fr22_a_read_only_run_reads_everything_and_writes_nothing(tmp_path: Path) -> None:
    home = build_home(tmp_path / "home")
    before = snapshot(home)
    done = read_only(home, ROOT, "run", "--today", TODAY)
    assert done.returncode == 0, done.stderr
    assert snapshot(home) == before
    kinds = planned(done)
    assert "ledger_append" in kinds
    assert "approval_request" in kinds
    summary = json.loads(done.stdout.strip().splitlines()[-2])
    assert summary["unclaimed_fsa_usd_gt30d"] == 240.0


def test_fr22_read_only_booking_places_no_hold_and_queues_no_draft(tmp_path: Path) -> None:
    home = build_home(tmp_path / "home")
    calendar = tmp_path / "calendar.json"
    calendar.write_text(json.dumps({"events": []}) + "\n", encoding="utf-8")
    offered = {"provider": "Bright Smile Dental", "service": "dental cleaning", "start": "2026-12-18T09:00"}
    slots = tmp_path / "slots.json"
    slots.write_text(json.dumps({"slots": [{**offered, "end": "2026-12-18T10:00"}]}) + "\n", encoding="utf-8")
    before = snapshot(tmp_path)
    done = read_only(
        home,
        tmp_path,
        "book",
        "--service",
        "dental cleaning",
        "--provider",
        "Bright Smile Dental",
        "--at",
        "2026-12-18T09:00",
        "--portal",
        "tebra",
        "--outbox",
        str(tmp_path / "outbox.jsonl"),
        "--trace",
        str(tmp_path / "traces.jsonl"),
        "--calendar",
        str(calendar),
        "--slots",
        str(slots),
    )
    assert done.returncode == 0, done.stderr
    assert snapshot(tmp_path) == before
    assert {"calendar_write", "append"} <= set(planned(done))


def test_fr22_read_only_init_refuses(tmp_path: Path) -> None:
    done = read_only(tmp_path / "new-home", ROOT, "init")
    assert done.returncode == 1
    assert "read-only: init would create" in done.stderr
    assert not (tmp_path / "new-home").exists()
