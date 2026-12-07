import json
import os
import subprocess
import sys
from pathlib import Path
from typing import cast

from tests.support.medhome import ROOT, TODAY, build_home, ledger, ok, write_messages

JUDGE = ROOT / "tests" / "fixtures" / "judge"


def judge(name: str) -> tuple[int, dict[str, object]]:
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src" / "python")}
    result = subprocess.run(
        [sys.executable, "-m", "medbot.judge"],
        input=(JUDGE / f"{name}.json").read_text(encoding="utf-8"),
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    return result.returncode, json.loads(result.stdout.strip().splitlines()[-1])


def failed_oracles(verdict: dict[str, object]) -> list[str]:
    defects = cast(list[dict[str, object]], verdict["defects"])
    return [str(defect["oracle"]) for defect in defects]


def test_fr4_ej2_the_judge_passes_the_witness_and_fails_each_frozen_bad_draft() -> None:
    code, verdict = judge("witness")
    assert (code, verdict["verdict"], verdict["defects"]) == (0, "PASS", [])
    expected = {
        "bad_amount": "E3.1",
        "bad_category": "E4.1",
        "bad_document_says_cosmetic": "E4.1",
        "bad_attachment": "EJ.D",
    }
    for name, oracle in expected.items():
        code, verdict = judge(name)
        assert verdict["verdict"] == "FAIL", name
        assert oracle in failed_oracles(verdict), name


def test_fr4_ej4_a_fail_names_the_oracle_with_expected_and_actual() -> None:
    _, verdict = judge("bad_amount")
    defects = cast(list[dict[str, object]], verdict["defects"])
    defect = next(d for d in defects if d["oracle"] == "E3.1")
    assert defect["expected"] == "180.00"
    assert defect["actual"] == "170.00"


def test_fr4_ej1_the_judge_refuses_input_carrying_producer_reasoning() -> None:
    code, verdict = judge("bad_sees_reasoning")
    assert code == 2
    assert verdict["verdict"] == "REFUSED"
    assert "reasoning" in str(verdict["error"])


def test_fr4_ej1_ej3_the_pipeline_judges_blind_in_a_separate_process(tmp_path: Path) -> None:
    home = build_home(tmp_path / "home")
    ok(home, "run", "--today", TODAY)
    records = list((home / "runs").glob("*/judge/*.json"))
    assert len(records) == 1
    record = json.loads(records[0].read_text(encoding="utf-8"))
    assert sorted(record["input"]) == ["documents", "draft", "oracles"]
    assert record["judge_pid"] != record["producer_pid"]
    assert record["output"]["verdict"] == "PASS"


def test_fr4_ej4_a_judge_fail_routes_the_draft_back_as_needs_user_with_the_defect(tmp_path: Path) -> None:
    home = build_home(tmp_path / "home")
    with (home / "charges" / "card.csv").open("a", encoding="utf-8") as handle:
        handle.write("2026-10-20,95.00,BRIGHT SMILE DENT,1111,t7\n")
    receipt = {
        "id": "m9",
        "date": "2026-10-20",
        "from": "billing@brightsmile.example.com",
        "subject": "Your receipt from Bright Smile Dental",
        "body": "Provider: Bright Smile Dental\nService: teeth whitening\nDate of service: 2026-10-20\n"
        "Amount paid: $95.00\n",
    }
    write_messages(home, [receipt])
    ok(home, "run", "--today", TODAY)
    rows = ledger(home)
    fails = [row for row in rows if row["event"] == "judge_fail"]
    assert len(fails) == 1
    assert "E4.1" in json.dumps(fails[0]["defects"])
    failed_hash = fails[0]["draft_hash"]
    assert not [r for r in rows if r["event"] == "approval_requested" and r["draft_hash"] == failed_hash]
    needs = [r for r in rows if r["event"] == "needs_user" and "E4.1" in str(r["reason"])]
    assert len(needs) == 1
