import json
from pathlib import Path
from typing import cast

from tests.support.medhome import CONFIRMATION, PAID, TODAY, build_home, last_json, ledger, medbot, ok, write_messages


def events(home: Path, event: str) -> list[dict[str, object]]:
    return [row for row in ledger(home) if row["event"] == event]


def pending(home: Path) -> list[dict[str, object]]:
    return cast(list[dict[str, object]], last_json(home, "pending", "--json")["pending"])


def test_fr1_fr2_fr3_a_run_finds_documents_and_classifies_every_off_fsa_medical_charge(tmp_path: Path) -> None:
    home = build_home(tmp_path / "home")
    summary = last_json(home, "run", "--today", TODAY)
    states = {str(row["charge_id"]): str(row["event"]) for row in ledger(home) if row.get("charge_id")}
    by_txn = {str(row["source_txn_id"]): str(row["charge_id"]) for row in events(home, "candidate")}
    assert set(by_txn) == {"t1", "t3", "t4", "t6"}
    assert [row["source_txn_id"] for row in events(home, "excluded_fsa_card")] == ["t2"]
    assert "t5" not in by_txn
    assert states[by_txn["t4"]] == "ineligible"
    assert {str(row["charge_id"]) for row in events(home, "needs_user")} == {by_txn["t3"], by_txn["t6"]}
    reasons = {str(row["charge_id"]): str(row["reason"]) for row in events(home, "needs_user")}
    assert "amount" in reasons[by_txn["t3"]]
    assert "documentation" in reasons[by_txn["t6"]]
    drafts = pending(home)
    assert len(drafts) == 1
    assert drafts[0]["amount"] == 180.0
    assert drafts[0]["provider"] == "Bright Smile Dental"
    assert drafts[0]["date_of_service"] == "2026-09-02"
    assert summary["unclaimed_fsa_usd_gt30d"] == 240.0


def eob(message_id: str, provider: str, day: str, owed: str) -> dict[str, str]:
    body = f"Provider: {provider}\nDate of service: {day}\nPatient responsibility: ${owed}\n"
    return {
        "id": message_id,
        "date": day,
        "from": "eob@insurer.example.com",
        "subject": "Explanation of Benefits",
        "body": body,
    }


def test_fr1_fr3_lab_and_hearing_merchants_are_medical_and_refund_rows_are_never_charges(tmp_path: Path) -> None:
    home = build_home(tmp_path / "home")
    (home / "charges" / "more.csv").write_text(
        "date,amount,merchant,card_last4,txn_id\n"
        "2026-10-12,64.20,LABCORP 0123,1111,t7\n"
        "2026-10-14,38.75,QUEST DIAGNOSTICS INC,1111,t8\n"
        "2026-10-20,1450.00,SQ *MIRACLE-EAR 4410,1111,t9\n"
        "2026-09-15,-180.00,BRIGHT SMILE DENT,1111,t10\n"
        "2026-11-22,32.50,CVS PHARMACY 0042 REFUND,1111,t11\n"
        "2026-11-25,-64.20,LABCORP 0123,1111,t12\n"
        "2026-11-26,38.75,QUEST DIAGNOSTICS CREDIT,1111,t13\n",
        encoding="utf-8",
    )
    write_messages(
        home,
        [
            eob("m7", "LabCorp", "2026-10-12", "64.20"),
            eob("m8", "Quest Diagnostics", "2026-10-14", "38.75"),
            eob("m9", "Miracle-Ear", "2026-10-20", "1450.00"),
        ],
    )
    ok(home, "run", "--today", TODAY)
    by_txn = {str(row["source_txn_id"]): str(row["charge_id"]) for row in events(home, "candidate")}
    assert {"t7", "t8", "t9"} <= set(by_txn)
    assert not {"t10", "t11", "t12", "t13"} & set(by_txn)
    categories: dict[str, str] = {}
    for draft in pending(home):
        saved = json.loads((home / "approvals" / f"{draft['draft_id']}.json").read_text(encoding="utf-8"))
        for charge_id in saved["charge_ids"]:
            categories[charge_id] = saved["category"]
    assert categories[by_txn["t7"]] == "lab"
    assert categories[by_txn["t8"]] == "lab"
    assert categories[by_txn["t9"]] == "hearing"


def test_fr5_nothing_is_packaged_without_approval_and_approval_packages_exactly_that_draft(tmp_path: Path) -> None:
    home = build_home(tmp_path / "home")
    ok(home, "run", "--today", TODAY)
    ok(home, "run", "--today", TODAY)
    assert events(home, "packaged") == []
    assert not (home / "outbox").exists() or list((home / "outbox").iterdir()) == []
    draft_id = str(pending(home)[0]["draft_id"])
    ok(home, "approve", draft_id)
    ok(home, "run", "--today", TODAY)
    packaged = events(home, "packaged")
    assert [row["draft_id"] for row in packaged] == [draft_id]
    claim = json.loads((home / "outbox" / draft_id / "claim.json").read_text(encoding="utf-8"))
    assert claim["amount"] == 180.0
    assert claim["date_of_service"] == "2026-09-02"
    assert claim["provider"] == "Bright Smile Dental"
    assert claim["participant"] == "Alex Sample"
    assert len(claim["attachments"]) == 1
    assert (home / "outbox" / draft_id / claim["attachments"][0]).exists()
    assert pending(home) == []


def test_fr5_approving_an_unknown_or_changed_draft_is_refused(tmp_path: Path) -> None:
    home = build_home(tmp_path / "home")
    ok(home, "run", "--today", TODAY)
    refused = medbot(home, "approve", "D-000000000000")
    assert refused.returncode != 0
    assert "no approval request" in (refused.stderr + refused.stdout)
    assert events(home, "approved") == []


def test_fr6_fr7_status_mail_moves_the_claim_and_the_metric_reads_the_administrator(tmp_path: Path) -> None:
    home = build_home(tmp_path / "home")
    ok(home, "run", "--today", TODAY)
    draft_id = str(pending(home)[0]["draft_id"])
    ok(home, "approve", draft_id)
    packaged = last_json(home, "run", "--today", TODAY)
    assert packaged["unclaimed_fsa_usd_gt30d"] == 240.0
    write_messages(home, [CONFIRMATION])
    submitted = last_json(home, "run", "--today", "2026-12-08")
    assert [row["draft_id"] for row in events(home, "submitted")] == [draft_id]
    assert submitted["unclaimed_fsa_usd_gt30d"] == 60.0
    write_messages(home, [PAID])
    last_json(home, "run", "--today", "2026-12-12")
    paid = events(home, "paid")
    assert [row["draft_id"] for row in paid] == [draft_id]
    assert paid[0]["amount_cents"] == 18000
    report = (home / "reports" / "latest.md").read_text(encoding="utf-8")
    assert report.splitlines()[0].startswith("Unclaimed FSA $ (older than 30 days): $60.00")
    assert "ELM ST PRIMARY" in report


def test_fr7_fr8_declined_charges_leave_the_metric_and_are_never_redrafted(tmp_path: Path) -> None:
    home = build_home(tmp_path / "home")
    ok(home, "run", "--today", TODAY)
    by_txn = {str(row["source_txn_id"]): str(row["charge_id"]) for row in events(home, "candidate")}
    ok(home, "decline", by_txn["t3"])
    draft_id = str(pending(home)[0]["draft_id"])
    ok(home, "decline", draft_id)
    summary = last_json(home, "run", "--today", TODAY)
    assert summary["unclaimed_fsa_usd_gt30d"] == 0.0
    assert pending(home) == []
    drafted = [row for row in events(home, "drafted") if row["draft_id"] == draft_id]
    assert len(drafted) == 1


def test_fr8_repeated_runs_add_no_duplicate_rows(tmp_path: Path) -> None:
    home = build_home(tmp_path / "home")
    ok(home, "run", "--today", TODAY)
    first = len(ledger(home))
    ok(home, "run", "--today", TODAY)
    ok(home, "run", "--today", TODAY)
    assert len(ledger(home)) == first
    assert last_json(home, "check", "--json") == {"violations": []}


def test_fr7_a_charge_outside_the_claimable_plan_year_is_needs_user(tmp_path: Path) -> None:
    home = build_home(tmp_path / "home")
    late = "2027-04-15"
    ok(home, "run", "--today", late)
    reasons = {str(row["reason"]) for row in events(home, "needs_user")}
    assert any("plan year" in reason for reason in reasons)
    assert pending(home) == []


def test_fr1_a_missing_data_home_fails_loudly_with_its_name(tmp_path: Path) -> None:
    result = medbot(tmp_path / "absent", "run", "--today", TODAY)
    assert result.returncode != 0
    assert "absent" in result.stderr


def test_fr5_pending_prints_human_lines_then_one_json_line_and_json_flag_prints_only_json(tmp_path: Path) -> None:
    home = build_home(tmp_path / "home")
    ok(home, "run", "--today", TODAY)
    human = ok(home, "pending").strip().splitlines()
    assert len(human) == 2
    assert human[0].endswith("Bright Smile Dental 2026-09-02 $180.00")
    assert json.loads(human[1]) == {"pending": pending(home)}
    machine = ok(home, "pending", "--json").strip().splitlines()
    assert len(machine) == 1
