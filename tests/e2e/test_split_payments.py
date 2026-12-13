import json
import os
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any, cast

from medbot.cli import app
from typer.testing import CliRunner

from tests.support.medhome import ROOT, ledger, write_messages

RUNNER = CliRunner()


def ok(home: Path, *args: str) -> str:
    result = RUNNER.invoke(app, list(args), env={"MEDBOT_HOME": str(home)}, catch_exceptions=False)
    assert result.exit_code == 0, result.output
    return result.stdout


def last_json(home: Path, *args: str) -> dict[str, object]:
    return json.loads(ok(home, *args).strip().splitlines()[-1])


TODAY = "2026-12-07"
HEADER = "date,amount,merchant,card_last4,txn_id\n"
PROFILE = """
[person]
name = "Alex Sample"

[fsa]
administrator = "Example FSA Co"
plan_year_start = "2026-01-01"
plan_year_end = "2026-12-31"
runout_days = 90
card_last4 = ["4242"]
status_senders = ["claims@fsa.example.com"]
{insurance}
[[provider]]
name = "Elm Street Primary Care"
category = "medical"
aliases = ["ELM ST PRIMARY"]

[[provider]]
name = "Bright Smile Dental"
category = "dental"
aliases = ["BRIGHT SMILE DENT"]
"""
INSURANCE = '\n[insurance]\npayer = "Example Health Plan"\nmember_id = "SYN-0000"\n'
COPAY = "2026-09-08,40.00,SQ *ELM ST PRIMARY,1111,t1\n"
BALANCE = "2026-10-02,140.00,ELM ST PRIMARY,1111,t2\n"


def eob(message_id: str, provider: str, responsibility: str, extra: str = "") -> dict[str, str]:
    return {
        "id": message_id,
        "date": "2026-09-25",
        "from": "eob@plan.example.com",
        "subject": "Your Explanation of Benefits",
        "body": f"Explanation of Benefits\nProvider: {provider}\nDate of service: 2026-09-08\n"
        f"Patient responsibility: ${responsibility}\n{extra}",
    }


def receipt(message_id: str, day: str, amount: str) -> dict[str, str]:
    return {
        "id": message_id,
        "date": day,
        "from": "billing@elm.example.com",
        "subject": "Your receipt from Elm Street Primary Care",
        "body": f"Provider: Elm Street Primary Care\nDate of service: 2026-09-08\nDate paid: {day}\n"
        f"Amount paid: ${amount}\n",
    }


ELM_EOB = eob("e1", "Elm Street Primary Care", "180.00")


def home_with(
    tmp_path: Path, rows: list[str], mails: list[dict[str, str]], insurance: str = "", name: str = "home"
) -> Path:
    home = tmp_path / name
    (home / "charges").mkdir(parents=True)
    (home / "mail").mkdir()
    (home / "profile.toml").write_text(PROFILE.format(insurance=insurance), encoding="utf-8")
    (home / "charges" / "card.csv").write_text(HEADER + "".join(rows), encoding="utf-8")
    write_messages(home, mails)
    return home


def charge_ids(home: Path) -> dict[int, str]:
    return {int(str(row["amount_cents"])): str(row["charge_id"]) for row in ledger(home) if row["event"] == "candidate"}


def pending(home: Path) -> list[dict[str, Any]]:
    listed = cast(list[dict[str, Any]], last_json(home, "pending", "--json")["pending"])
    return [json.loads((home / "approvals" / f"{item['draft_id']}.json").read_text()) for item in listed]


def ids_of(row: dict[str, object]) -> list[str]:
    if "charge_ids" in row:
        return [str(item) for item in cast(list[object], row["charge_ids"])]
    return [str(row["charge_id"])] if "charge_id" in row else []


def claims(home: Path) -> list[tuple[str, int, list[int]]]:
    by_id = {charge: amount for amount, charge in charge_ids(home).items()}
    return sorted(
        (str(draft["claim_kind"]), int(draft["amount_cents"]), sorted(by_id[c] for c in draft["charge_ids"]))
        for draft in pending(home)
    )


def needs_user(home: Path) -> dict[str, str]:
    found: dict[str, str] = {}
    for row in ledger(home):
        for charge in ids_of(row):
            found.pop(charge, None)
            if row["event"] == "needs_user":
                found[charge] = str(row["reason"])
    return found


def split_home(tmp_path: Path, name: str = "home") -> Path:
    home = home_with(tmp_path, [COPAY, BALANCE], [ELM_EOB], name=name)
    ok(home, "run", "--today", TODAY)
    return home


def test_fr35_a_copay_and_a_balance_for_one_visit_become_one_claim_for_the_eob_amount(tmp_path: Path) -> None:
    home = split_home(tmp_path)
    passed = {str(row["draft_hash"]) for row in ledger(home) if row["event"] == "judge_pass"}
    assert claims(home) == [("fsa", 18_000, [4_000, 14_000])]
    assert {str(draft["draft_hash"]) for draft in pending(home)} <= passed
    assert needs_user(home) == {}


def test_fr35_a_read_only_run_plans_the_one_claim_and_writes_nothing(tmp_path: Path) -> None:
    home = home_with(tmp_path, [COPAY, BALANCE], [ELM_EOB])
    before = sorted(str(path.relative_to(home)) for path in home.rglob("*"))
    env = {**os.environ, "MEDBOT_HOME": str(home), "MEDBOT_READ_ONLY": "1", "PYTHONPATH": str(ROOT / "src" / "python")}
    done = subprocess.run(
        [sys.executable, "-m", "medbot", "run", "--today", TODAY], capture_output=True, text=True, env=env, cwd=ROOT
    )
    assert done.returncode == 0, done.stderr
    planned = json.loads(done.stdout.strip().splitlines()[-1])["planned"]
    assert [row["would"] for row in planned].count("approval_request") == 1
    assert sorted(str(path.relative_to(home)) for path in home.rglob("*")) == before


def test_fr35_the_split_claim_files_once_and_both_charges_leave_the_metric(tmp_path: Path) -> None:
    home = split_home(tmp_path)
    (draft,) = pending(home)
    ok(home, "approve", str(draft["draft_id"]))
    ok(home, "run", "--today", TODAY)
    recorded = tmp_path / "recorded"
    ok(home, "submit", str(draft["draft_id"]), "--recorded", str(recorded))
    (filed,) = [json.loads(path.read_text()) for path in recorded.rglob("*.json")]
    assert filed["amount"] == 180.0
    assert last_json(home, "metric", "--today", TODAY)["charges"] == []


def test_fr35_a_status_mail_for_the_visit_marks_the_split_claim_paid(tmp_path: Path) -> None:
    home = split_home(tmp_path)
    (draft,) = pending(home)
    ok(home, "approve", str(draft["draft_id"]))
    ok(home, "run", "--today", TODAY)
    paid = {
        "id": "s1",
        "date": "2026-12-06",
        "from": "claims@fsa.example.com",
        "subject": "Your claim was approved",
        "body": "Your claim has been approved and reimbursed.\nDate of service: 2026-09-08\n"
        "Amount reimbursed: $180.00\n",
    }
    write_messages(home, [paid])
    ok(home, "run", "--today", TODAY)
    events = [row for row in ledger(home) if row["event"] == "paid"]
    assert [sorted(ids_of(row)) for row in events] == [sorted(charge_ids(home).values())]
    assert last_json(home, "metric", "--today", TODAY)["charges"] == []


def test_fr35_a_receipt_for_the_visit_total_is_never_one_more_charge(tmp_path: Path) -> None:
    home = home_with(tmp_path, [COPAY, BALANCE], [ELM_EOB, receipt("r1", "2026-10-02", "180.00")])
    ok(home, "run", "--today", TODAY)
    assert sorted(charge_ids(home)) == [4_000, 14_000]
    assert claims(home) == [("fsa", 18_000, [4_000, 14_000])]


def test_fr35_a_total_receipt_alone_documents_the_split_charges(tmp_path: Path) -> None:
    home = home_with(tmp_path, [COPAY, BALANCE], [receipt("r1", "2026-10-02", "180.00")])
    ok(home, "run", "--today", TODAY)
    assert claims(home) == [("fsa", 18_000, [4_000, 14_000])]


def test_fr35_a_payment_with_its_own_receipt_stays_its_own_claim(tmp_path: Path) -> None:
    mails = [ELM_EOB, receipt("r1", "2026-09-08", "40.00"), receipt("r2", "2026-10-02", "140.00")]
    home = home_with(tmp_path, [COPAY, BALANCE], mails)
    ok(home, "run", "--today", TODAY)
    assert claims(home) == [("fsa", 4_000, [4_000]), ("fsa", 14_000, [14_000])]


def test_fr35_charges_that_add_up_more_than_one_way_draft_nothing_and_say_why(tmp_path: Path) -> None:
    extra = ["2026-09-20,100.00,ELM ST PRIMARY,1111,t3\n", "2026-09-28,80.00,ELM ST PRIMARY,1111,t4\n"]
    home = home_with(tmp_path, [COPAY, BALANCE, *extra], [ELM_EOB])
    ok(home, "run", "--today", TODAY)
    assert pending(home) == []
    reasons = needs_user(home)
    assert sorted(reasons) == sorted(charge_ids(home).values())
    assert all("more than one way" in reason for reason in reasons.values()), reasons


def test_fr35_a_charge_at_another_provider_is_never_part_of_the_visit(tmp_path: Path) -> None:
    other = "2026-09-08,40.00,BRIGHT SMILE DENT,1111,t1\n"
    home = home_with(tmp_path, [other, BALANCE], [ELM_EOB])
    ok(home, "run", "--today", TODAY)
    ids = charge_ids(home)
    assert pending(home) == []
    assert needs_user(home)[ids[14_000]].startswith("amount differs")
    assert needs_user(home)[ids[4_000]].startswith("no documentation")


def test_fr35_an_unbilled_visit_paid_in_two_charges_yields_one_insurance_and_one_fsa_claim(tmp_path: Path) -> None:
    unbilled = eob("e1", "Elm Street Primary Care", "120.00", "Amount billed: $180.00\nProvider billed insurance: no\n")
    home = home_with(tmp_path, [COPAY, BALANCE], [unbilled], insurance=INSURANCE)
    ok(home, "run", "--today", TODAY)
    assert claims(home) == [("fsa", 12_000, [4_000, 14_000]), ("insurance", 18_000, [4_000, 14_000])]


def test_fr35_a_balance_paid_in_a_later_run_joins_the_copay_in_one_claim(tmp_path: Path) -> None:
    home = home_with(tmp_path, [COPAY], [ELM_EOB])
    ok(home, "run", "--today", "2026-10-01")
    assert pending(home) == []
    (home / "charges" / "card.csv").write_text(HEADER + COPAY + BALANCE, encoding="utf-8")
    ok(home, "run", "--today", TODAY)
    assert claims(home) == [("fsa", 18_000, [4_000, 14_000])]
    assert needs_user(home) == {}


def test_fr35_a_rerun_adds_nothing(tmp_path: Path) -> None:
    home = split_home(tmp_path)
    before = len(ledger(home))
    ok(home, "run", "--today", TODAY)
    assert len(ledger(home)) == before


def test_fr35_declining_the_split_claim_declines_every_charge_on_it(tmp_path: Path) -> None:
    home = split_home(tmp_path)
    (draft,) = pending(home)
    ok(home, "decline", str(draft["draft_id"]))
    ok(home, "run", "--today", TODAY)
    declined = {str(row["charge_id"]) for row in ledger(home) if row["event"] == "declined"}
    assert declined == set(charge_ids(home).values())
    assert pending(home) == []


def test_fr35_three_charges_for_one_visit_become_one_claim(tmp_path: Path) -> None:
    rows = [
        "2026-09-08,40.00,SQ *ELM ST PRIMARY,1111,t1\n",
        "2026-09-30,60.00,ELM ST PRIMARY,1111,t2\n",
        "2026-10-20,80.00,ELM ST PRIMARY,1111,t3\n",
    ]
    home = home_with(tmp_path, rows, [ELM_EOB])
    ok(home, "run", "--today", TODAY)
    assert claims(home) == [("fsa", 18_000, [4_000, 6_000, 8_000])]
    assert needs_user(home) == {}


def test_fr35_four_charges_for_one_visit_become_one_claim(tmp_path: Path) -> None:
    rows = [
        "2026-09-08,30.00,SQ *ELM ST PRIMARY,1111,t1\n",
        "2026-09-20,40.00,ELM ST PRIMARY,1111,t2\n",
        "2026-10-02,50.00,ELM ST PRIMARY,1111,t3\n",
        "2026-10-20,60.00,ELM ST PRIMARY,1111,t4\n",
    ]
    home = home_with(tmp_path, rows, [ELM_EOB])
    ok(home, "run", "--today", TODAY)
    assert claims(home) == [("fsa", 18_000, [3_000, 4_000, 5_000, 6_000])]
    assert needs_user(home) == {}


def test_fr35_five_charges_are_never_one_visit(tmp_path: Path) -> None:
    rows = [
        "2026-09-08,20.00,SQ *ELM ST PRIMARY,1111,t1\n",
        "2026-09-15,30.00,ELM ST PRIMARY,1111,t2\n",
        "2026-09-22,35.00,ELM ST PRIMARY,1111,t3\n",
        "2026-10-02,45.00,ELM ST PRIMARY,1111,t4\n",
        "2026-10-20,50.00,ELM ST PRIMARY,1111,t5\n",
    ]
    home = home_with(tmp_path, rows, [ELM_EOB])
    ok(home, "run", "--today", TODAY)
    assert pending(home) == []
    reasons = needs_user(home)
    assert sorted(reasons) == sorted(charge_ids(home).values())
    assert all(reason.startswith("amount differs") for reason in reasons.values()), reasons


def test_fr35_a_charge_seven_days_before_the_visit_joins_it_and_eight_days_does_not(tmp_path: Path) -> None:
    inside = home_with(tmp_path, ["2026-09-01,40.00,SQ *ELM ST PRIMARY,1111,t1\n", BALANCE], [ELM_EOB], name="inside")
    ok(inside, "run", "--today", TODAY)
    assert claims(inside) == [("fsa", 18_000, [4_000, 14_000])]
    outside = home_with(tmp_path, ["2026-08-31,40.00,SQ *ELM ST PRIMARY,1111,t1\n", BALANCE], [ELM_EOB], name="outside")
    ok(outside, "run", "--today", TODAY)
    assert pending(outside) == []
    assert set(needs_user(outside)) == set(charge_ids(outside).values())


def test_fr35_a_charge_120_days_after_the_visit_joins_it_and_121_days_does_not(tmp_path: Path) -> None:
    later = "2027-01-10"
    inside = home_with(tmp_path, [COPAY, "2027-01-06,140.00,ELM ST PRIMARY,1111,t2\n"], [ELM_EOB], name="inside")
    ok(inside, "run", "--today", later)
    assert claims(inside) == [("fsa", 18_000, [4_000, 14_000])]
    outside = home_with(tmp_path, [COPAY, "2027-01-07,140.00,ELM ST PRIMARY,1111,t2\n"], [ELM_EOB], name="outside")
    ok(outside, "run", "--today", later)
    assert pending(outside) == []
    assert set(needs_user(outside)) == set(charge_ids(outside).values())


def test_fr35_the_ambiguous_reason_names_the_provider_and_the_documented_amount(tmp_path: Path) -> None:
    extra = ["2026-09-20,100.00,ELM ST PRIMARY,1111,t3\n", "2026-09-28,80.00,ELM ST PRIMARY,1111,t4\n"]
    home = home_with(tmp_path, [COPAY, BALANCE, *extra], [ELM_EOB])
    ok(home, "run", "--today", TODAY)
    expected = "split payments: charges at Elm Street Primary Care add up to the documented $180.00 more than one way"
    assert set(needs_user(home).values()) == {expected}


def test_fr35_a_copay_alone_is_needs_user_amount_differs(tmp_path: Path) -> None:
    home = home_with(tmp_path, [COPAY], [ELM_EOB])
    ok(home, "run", "--today", TODAY)
    assert pending(home) == []
    (reason,) = needs_user(home).values()
    assert reason == "amount differs: charge $40.00, documented $180.00"


def test_fr35_a_total_receipt_mailed_after_the_claim_is_never_one_more_charge_or_claim(tmp_path: Path) -> None:
    home = split_home(tmp_path)
    (draft,) = pending(home)
    ok(home, "approve", str(draft["draft_id"]))
    ok(home, "run", "--today", TODAY)
    write_messages(home, [receipt("r1", "2026-11-20", "180.00")])
    ok(home, "run", "--today", TODAY)
    assert sorted(charge_ids(home)) == [4_000, 14_000]
    assert pending(home) == []
    assert needs_user(home) == {}
    assert [row["event"] for row in ledger(home)].count("drafted") == 1


def test_fr35_a_receipt_that_is_no_sum_of_payments_stays_its_own_charge(tmp_path: Path) -> None:
    home = home_with(tmp_path, [COPAY, BALANCE], [ELM_EOB, receipt("r1", "2026-10-10", "55.00")])
    ok(home, "run", "--today", TODAY)
    assert sorted(charge_ids(home)) == [4_000, 5_500, 14_000]
    assert claims(home) == [("fsa", 5_500, [5_500]), ("fsa", 18_000, [4_000, 14_000])]


def test_fr35_a_document_backing_a_whole_payment_never_also_backs_a_split(tmp_path: Path) -> None:
    rows = ["2026-09-08,180.00,ELM ST PRIMARY,1111,t0\n", "2026-09-10,40.00,SQ *ELM ST PRIMARY,1111,t1\n", BALANCE]
    home = home_with(tmp_path, rows, [ELM_EOB])
    ok(home, "run", "--today", TODAY)
    assert claims(home) == [("fsa", 18_000, [18_000])]
    ids = charge_ids(home)
    assert set(needs_user(home)) == {ids[4_000], ids[14_000]}


def test_fr35_a_payment_on_the_fsa_card_is_never_part_of_the_visit(tmp_path: Path) -> None:
    fsa_copay = "2026-09-08,40.00,SQ *ELM ST PRIMARY,4242,t1\n"
    home = home_with(tmp_path, [fsa_copay, BALANCE], [ELM_EOB])
    ok(home, "run", "--today", TODAY)
    assert pending(home) == []
    fsa = [row for row in ledger(home) if row["event"] == "excluded_fsa_card"]
    assert len(fsa) == 1


def test_fr35_charges_at_a_merchant_outside_the_profile_are_never_one_visit(tmp_path: Path) -> None:
    rows = ["2026-11-01,10.00,CVS PHARMACY 0042,1111,t1\n", "2026-11-03,22.50,CVS PHARMACY 0042,1111,t2\n"]
    rx = {
        "id": "r1",
        "date": "2026-11-05",
        "from": "receipts@cvs.example.com",
        "subject": "Your CVS Pharmacy receipt",
        "body": "Provider: CVS Pharmacy\nDate of service: 2026-11-01\nAmount paid: $32.50\n",
    }
    home = home_with(tmp_path, rows, [rx])
    ok(home, "run", "--today", TODAY)
    assert all(len(cast(list[object], draft["charge_ids"])) == 1 for draft in pending(home))


def test_fr35_metric_counts_the_split_charges_until_the_claim_is_filed(tmp_path: Path) -> None:
    home = split_home(tmp_path)
    assert sorted(cast(list[str], last_json(home, "metric", "--today", TODAY)["charges"])) == sorted(
        charge_ids(home).values()
    )
    (draft,) = pending(home)
    ok(home, "approve", str(draft["draft_id"]))
    ok(home, "run", "--today", TODAY)
    ok(home, "submit", str(draft["draft_id"]), "--recorded", str(tmp_path / "recorded"))
    assert last_json(home, "metric", "--today", TODAY)["charges"] == []


def test_fr35_two_split_visits_at_one_provider_are_two_claims(tmp_path: Path) -> None:
    rows = [COPAY, BALANCE, "2026-09-20,25.00,ELM ST PRIMARY,1111,t3\n", "2026-10-10,70.00,ELM ST PRIMARY,1111,t4\n"]
    second = {
        **ELM_EOB,
        "id": "e2",
        "body": "Explanation of Benefits\nProvider: Elm Street Primary Care\nDate of service: 2026-09-20\n"
        "Patient responsibility: $95.00\n",
    }
    home = home_with(tmp_path, rows, [ELM_EOB, second])
    ok(home, "run", "--today", TODAY)
    assert claims(home) == [("fsa", 9_500, [2_500, 7_000]), ("fsa", 18_000, [4_000, 14_000])]
    assert needs_user(home) == {}


def test_fr35_a_charge_with_its_own_receipt_keeps_the_rest_out_of_a_split(tmp_path: Path) -> None:
    home = home_with(tmp_path, [COPAY, BALANCE], [ELM_EOB, receipt("r1", "2026-09-08", "40.00")])
    ok(home, "run", "--today", TODAY)
    assert claims(home) == [("fsa", 4_000, [4_000])]
    assert needs_user(home)[charge_ids(home)[14_000]].startswith("amount differs")


def test_fr35_a_total_receipt_is_never_one_more_charge_when_the_payments_add_up_more_than_one_way(
    tmp_path: Path,
) -> None:
    extra = ["2026-09-20,100.00,ELM ST PRIMARY,1111,t3\n", "2026-09-28,80.00,ELM ST PRIMARY,1111,t4\n"]
    home = home_with(tmp_path, [COPAY, BALANCE, *extra], [ELM_EOB, receipt("r1", "2026-10-20", "180.00")])
    ok(home, "run", "--today", TODAY)
    assert sorted(charge_ids(home)) == [4_000, 8_000, 10_000, 14_000]
    assert pending(home) == []
    assert all("more than one way" in reason for reason in needs_user(home).values())


def test_fr35_a_read_only_run_leaves_every_file_byte_identical(tmp_path: Path) -> None:
    home = home_with(tmp_path, [COPAY, BALANCE], [ELM_EOB])
    before = {str(path.relative_to(home)): path.read_bytes() for path in home.rglob("*") if path.is_file()}
    env = {**os.environ, "MEDBOT_HOME": str(home), "MEDBOT_READ_ONLY": "1", "PYTHONPATH": str(ROOT / "src" / "python")}
    done = subprocess.run(
        [sys.executable, "-m", "medbot", "run", "--today", TODAY], capture_output=True, text=True, env=env, cwd=ROOT
    )
    assert done.returncode == 0, done.stderr
    after = {str(path.relative_to(home)): path.read_bytes() for path in home.rglob("*") if path.is_file()}
    assert after == before


def dateless_receipt(message_id: str, day: str, amount: str) -> dict[str, str]:
    return {
        "id": message_id,
        "date": day,
        "from": "billing@elm.example.com",
        "subject": "Your receipt from Elm Street Primary Care",
        "body": f"Provider: Elm Street Primary Care\nDate paid: {day}\nAmount paid: ${amount}\n",
    }


def test_fr35_an_ambiguous_visit_never_blocks_another_visit_whose_charges_add_up_one_way(tmp_path: Path) -> None:
    rows = [
        "2026-03-08,203.00,ELM ST PRIMARY,1111,a1\n",
        "2026-06-08,208.00,ELM ST PRIMARY,1111,a2\n",
        "2026-06-03,300.00,ELM ST PRIMARY,1111,b1\n",
        "2026-06-16,92.00,ELM ST PRIMARY,1111,b2\n",
        "2026-06-30,77.00,ELM ST PRIMARY,1111,b3\n",
        "2026-08-03,333.25,ELM ST PRIMARY,1111,b4\n",
    ]
    first = {
        **ELM_EOB,
        "id": "e1",
        "body": "Explanation of Benefits\nProvider: Elm Street Primary Care\nDate of service: 2026-03-08\n"
        "Patient responsibility: $411.00\n",
    }
    second = {
        **ELM_EOB,
        "id": "e2",
        "body": "Explanation of Benefits\nProvider: Elm Street Primary Care\nDate of service: 2026-06-03\n"
        "Patient responsibility: $710.25\n",
    }
    home = home_with(tmp_path, rows, [first, second])
    ok(home, "run", "--today", TODAY)
    ids = charge_ids(home)
    assert ("fsa", 41_100, [20_300, 20_800]) in claims(home)
    assert ids[20_300] not in needs_user(home)
    assert all("$411.00 more than one way" not in reason for reason in needs_user(home).values())
    drafted = [charge for draft in pending(home) for charge in draft["charge_ids"]]
    assert len(drafted) == len(set(drafted))


def test_fr35_a_total_receipt_with_no_date_of_service_is_never_one_more_charge(tmp_path: Path) -> None:
    home = home_with(tmp_path, [COPAY, BALANCE], [ELM_EOB, dateless_receipt("r1", "2026-10-20", "180.00")])
    ok(home, "run", "--today", TODAY)
    assert sorted(charge_ids(home)) == [4_000, 14_000]
    assert claims(home) == [("fsa", 18_000, [4_000, 14_000])]


def test_fr35_a_dateless_total_receipt_is_never_one_more_charge_when_the_payments_add_up_more_than_one_way(
    tmp_path: Path,
) -> None:
    extra = ["2026-09-20,100.00,ELM ST PRIMARY,1111,t3\n", "2026-09-28,80.00,ELM ST PRIMARY,1111,t4\n"]
    home = home_with(tmp_path, [COPAY, BALANCE, *extra], [ELM_EOB, dateless_receipt("r1", "2026-10-20", "180.00")])
    ok(home, "run", "--today", TODAY)
    assert sorted(charge_ids(home)) == [4_000, 8_000, 10_000, 14_000]
    assert pending(home) == []


def test_fr35_a_visit_with_a_whole_payment_and_a_total_receipt_is_claimed_once(tmp_path: Path) -> None:
    rows = ["2026-09-08,180.00,ELM ST PRIMARY,1111,t0\n", "2026-09-10,40.00,SQ *ELM ST PRIMARY,1111,t1\n", BALANCE]
    home = home_with(tmp_path, rows, [ELM_EOB, receipt("r1", "2026-10-02", "180.00")])
    ok(home, "run", "--today", TODAY)
    assert sorted(charge_ids(home)) == [4_000, 14_000, 18_000]
    assert sum(amount for kind, amount, _ in claims(home) if kind == "fsa") == 18_000
    drafted = [charge for draft in pending(home) for charge in draft["charge_ids"]]
    assert len(drafted) == len(set(drafted))


def elm_eob(message_id: str, service: str, responsibility: str) -> dict[str, str]:
    return {
        **ELM_EOB,
        "id": message_id,
        "body": f"Explanation of Benefits\nProvider: Elm Street Primary Care\nDate of service: {service}\n"
        f"Patient responsibility: ${responsibility}\n",
    }


def drafted_charges(home: Path) -> list[str]:
    return [
        charge
        for draft in pending(home)
        for charge in cast(list[str], draft["charge_ids"])
        if draft["claim_kind"] == "fsa"
    ]


def test_fr35_competing_visits_with_one_best_pairing_are_both_drafted(tmp_path: Path) -> None:
    rows = [
        "2026-03-01,30.00,ELM ST PRIMARY,1111,a1\n",
        "2026-03-02,40.00,ELM ST PRIMARY,1111,a2\n",
        "2026-03-20,60.00,ELM ST PRIMARY,1111,a3\n",
        "2026-04-02,70.00,ELM ST PRIMARY,1111,a4\n",
        "2026-04-10,50.00,ELM ST PRIMARY,1111,a5\n",
    ]
    home = home_with(tmp_path, rows, [elm_eob("e1", "2026-03-01", "100.00"), elm_eob("e2", "2026-03-05", "120.00")])
    ok(home, "run", "--today", TODAY)
    assert claims(home) == [("fsa", 10_000, [4_000, 6_000]), ("fsa", 12_000, [5_000, 7_000])]


def test_fr35_fifteen_split_visits_in_one_run_are_fifteen_claims(tmp_path: Path) -> None:
    rows: list[str] = []
    mails: list[dict[str, str]] = []
    for visit in range(15):
        service = date(2026, 1, 5) + timedelta(days=21 * visit)
        copay = 1_000 + visit
        balance = 10_000 + 37 * visit
        rows.append(f"{service},{copay / 100:.2f},ELM ST PRIMARY,1111,c{visit}\n")
        rows.append(f"{service + timedelta(days=30)},{balance / 100:.2f},ELM ST PRIMARY,1111,b{visit}\n")
        mails.append(elm_eob(f"e{visit}", str(service), f"{(copay + balance) / 100:.2f}"))
    home = home_with(tmp_path, rows, mails)
    ok(home, "run", "--today", TODAY)
    assert len(claims(home)) == 15
    assert not any("more than one way" in reason for reason in needs_user(home).values())


def test_fr35_a_split_visit_is_found_among_seventeen_undocumented_copays(tmp_path: Path) -> None:
    rows = [f"2026-09-{day:02d},{day + 0.01:.2f},ELM ST PRIMARY,1111,s{day}\n" for day in range(9, 26)]
    home = home_with(tmp_path, [COPAY, BALANCE, *rows], [ELM_EOB])
    ok(home, "run", "--today", TODAY)
    assert ("fsa", 18_000, [4_000, 14_000]) in claims(home)


def test_fr35_a_whole_payment_claimed_in_an_earlier_run_keeps_its_visit_from_a_second_claim(tmp_path: Path) -> None:
    whole = "2026-09-08,180.00,ELM ST PRIMARY,1111,t0\n"
    home = home_with(tmp_path, [whole], [ELM_EOB])
    ok(home, "run", "--today", "2026-09-30")
    assert claims(home) == [("fsa", 18_000, [18_000])]
    (home / "charges" / "card.csv").write_text(
        HEADER + whole + "2026-09-10,40.00,SQ *ELM ST PRIMARY,1111,t1\n" + BALANCE, encoding="utf-8"
    )
    write_messages(home, [receipt("r1", "2026-10-02", "180.00")])
    ok(home, "run", "--today", TODAY)
    assert sum(amount for kind, amount, _ in claims(home) if kind == "fsa") == 18_000


def test_fr35_a_dateless_total_receipt_mailed_after_the_claim_is_never_one_more_charge_or_claim(tmp_path: Path) -> None:
    home = home_with(tmp_path, [COPAY, BALANCE], [ELM_EOB])
    ok(home, "run", "--today", TODAY)
    (draft,) = pending(home)
    ok(home, "approve", str(draft["draft_id"]))
    ok(home, "run", "--today", TODAY)
    write_messages(home, [dateless_receipt("r1", "2026-10-03", "180.00")])
    ok(home, "run", "--today", TODAY)
    assert sorted(charge_ids(home)) == [4_000, 14_000]
    assert pending(home) == []


def test_fr35_a_total_receipt_seen_before_the_balance_card_row_never_claims_the_visit_twice(tmp_path: Path) -> None:
    home = home_with(tmp_path, [COPAY], [ELM_EOB, receipt("r1", "2026-10-02", "180.00")])
    ok(home, "run", "--today", "2026-10-02")
    (home / "charges" / "card.csv").write_text(HEADER + COPAY + BALANCE, encoding="utf-8")
    ok(home, "run", "--today", TODAY)
    assert sum(amount for kind, amount, _ in claims(home) if kind == "fsa") == 18_000
    drafted = drafted_charges(home)
    assert len(drafted) == len(set(drafted))


def test_fr35_a_dateless_receipt_window_is_120_days_before_to_3_days_after_its_payment_day(tmp_path: Path) -> None:
    inside = ["2026-06-04,40.00,ELM ST PRIMARY,1111,t1\n", "2026-10-05,140.00,ELM ST PRIMARY,1111,t2\n"]
    home = home_with(tmp_path, inside, [dateless_receipt("r1", "2026-10-02", "180.00")], name="inside")
    ok(home, "run", "--today", TODAY)
    assert claims(home) == [("fsa", 18_000, [4_000, 14_000])]
    late = ["2026-06-04,40.00,ELM ST PRIMARY,1111,t1\n", "2026-10-06,140.00,ELM ST PRIMARY,1111,t2\n"]
    home = home_with(tmp_path, late, [dateless_receipt("r1", "2026-10-02", "180.00")], name="late")
    ok(home, "run", "--today", TODAY)
    assert all(len(cast(list[str], draft["charge_ids"])) == 1 for draft in pending(home))


def test_fr35_a_split_at_a_merchant_outside_the_profile_with_an_eob_is_never_one_claim(tmp_path: Path) -> None:
    rows = ["2026-11-01,10.00,LABCORP OF AMERICA,1111,t1\n", "2026-11-03,22.50,LABCORP,1111,t2\n"]
    eob = {
        **ELM_EOB,
        "body": "Explanation of Benefits\nProvider: LabCorp\nDate of service: 2026-11-01\n"
        "Patient responsibility: $32.50\n",
    }
    home = home_with(tmp_path, rows, [eob])
    ok(home, "run", "--today", TODAY)
    assert all(len(cast(list[str], draft["charge_ids"])) == 1 for draft in pending(home))
    assert set(needs_user(home)) == set(charge_ids(home).values())


def test_fr35_four_charges_with_mixed_card_prefixes_and_a_fifth_outside_the_window(tmp_path: Path) -> None:
    rows = [
        "2026-09-01,10.00,TST* ELM ST PRIMARY,1111,t1\n",
        "2026-09-08,20.00,SQ *ELM ST PRIMARY,1111,t2\n",
        "2026-10-01,50.00,ELM ST PRIMARY,1111,t3\n",
        "2027-01-06,100.00,ELM ST PRIMARY,1111,t4\n",
        "2027-01-07,5.00,ELM ST PRIMARY,1111,t5\n",
    ]
    home = home_with(tmp_path, rows, [ELM_EOB])
    ok(home, "run", "--today", "2027-01-10")
    assert ("fsa", 18_000, [1_000, 2_000, 5_000, 10_000]) in claims(home)
    assert charge_ids(home)[500] in needs_user(home)


def test_fr35_visits_that_each_add_up_one_way_but_share_a_charge_say_more_than_one_way(tmp_path: Path) -> None:
    rows = [
        "2026-09-08,60.00,ELM ST PRIMARY,1111,t1\n",
        "2026-09-10,70.00,ELM ST PRIMARY,1111,t2\n",
        "2026-09-12,50.00,ELM ST PRIMARY,1111,t3\n",
    ]
    home = home_with(tmp_path, rows, [elm_eob("e1", "2026-09-08", "130.00"), elm_eob("e2", "2026-09-10", "120.00")])
    ok(home, "run", "--today", TODAY)
    assert pending(home) == []
    reasons = needs_user(home)
    assert sorted(reasons) == sorted(charge_ids(home).values())
    assert all("more than one way" in reason for reason in reasons.values()), reasons
