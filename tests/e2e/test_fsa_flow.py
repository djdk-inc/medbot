import json
import random
from pathlib import Path
from typing import cast

import pytest

from tests.support.documents import text_pdf
from tests.support.medhome import (
    CONFIRMATION,
    MESSAGES,
    PAID,
    TODAY,
    build_home,
    last_json,
    ledger,
    medbot,
    ok,
    write_messages,
)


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


def test_fr5_approving_a_draft_edited_after_judging_is_refused_with_the_section_5_message(tmp_path: Path) -> None:
    home = build_home(tmp_path / "home")
    ok(home, "run", "--today", TODAY)
    draft_id = str(pending(home)[0]["draft_id"])
    path = home / "approvals" / f"{draft_id}.json"
    draft = json.loads(path.read_text(encoding="utf-8"))
    draft["amount_cents"] += 100
    path.write_text(json.dumps(draft), encoding="utf-8")
    refused = medbot(home, "approve", draft_id)
    assert refused.returncode != 0
    assert refused.stderr == f"medbot: no approval request open for {draft_id}\n"
    assert events(home, "approved") == []


def rewrite_mail(home: Path, messages: list[dict[str, str]]) -> None:
    (home / "mail" / "messages.jsonl").unlink()
    write_messages(home, messages)


def revised(messages: list[dict[str, str]], message_id: str) -> list[dict[str, str]]:
    return [
        {**m, "body": m["body"].replace("Patient responsibility", "Patient responsibility (revised)")}
        if m["id"] == message_id
        else m
        for m in messages
    ]


def test_fr5_approving_a_draft_whose_source_mail_changed_after_judging_is_refused(tmp_path: Path) -> None:
    home = build_home(tmp_path / "home")
    ok(home, "run", "--today", TODAY)
    draft_id = str(pending(home)[0]["draft_id"])
    rewrite_mail(home, revised(MESSAGES, "m1"))
    refused = medbot(home, "approve", draft_id)
    assert refused.returncode != 0
    assert refused.stderr == f"medbot: no approval request open for {draft_id}\n"
    assert events(home, "approved") == []


@pytest.mark.parametrize("change", ["edited", "deleted"])
def test_fr5_an_approved_draft_whose_source_mail_changed_is_needs_user_and_runs_go_on(
    tmp_path: Path, change: str
) -> None:
    home = build_home(tmp_path / "home")
    with (home / "charges" / "card.csv").open("a", encoding="utf-8") as handle:
        handle.write("2026-11-02,90.00,BRIGHT SMILE DENT,1111,t7\n")
    second = eob("m6", "Bright Smile Dental", "2026-11-02", "90.00")
    write_messages(home, [second])
    ok(home, "run", "--today", TODAY)
    by_amount = {float(cast(float, item["amount"])): str(item["draft_id"]) for item in pending(home)}
    for draft_id in by_amount.values():
        ok(home, "approve", draft_id)
    kept = [m for m in MESSAGES if m["id"] != "m1"] if change == "deleted" else revised(MESSAGES, "m1")
    rewrite_mail(home, [*kept, second])
    first = medbot(home, "run", "--today", TODAY)
    assert first.returncode == 0, first.stderr
    assert [row["draft_id"] for row in events(home, "packaged")] == [by_amount[90.0]]
    report = (home / "reports" / "latest.md").read_text(encoding="utf-8")
    assert f"- needs you: 2026-09-02 BRIGHT SMILE DENT $180.00: the EOB or receipt behind {by_amount[180.0]}" in report
    assert not (home / "outbox" / by_amount[180.0]).exists()
    again = medbot(home, "run", "--today", TODAY)
    assert again.returncode == 0, again.stderr
    assert "Traceback" not in first.stderr + again.stderr
    assert [row["draft_id"] for row in events(home, "packaged")] == [by_amount[90.0]]


def edit_amount(home: Path, draft_id: str) -> str:
    path = home / "approvals" / f"{draft_id}.json"
    judged = path.read_text(encoding="utf-8")
    draft = json.loads(judged)
    draft["amount_cents"] += 100
    path.write_text(json.dumps(draft), encoding="utf-8")
    return judged


def test_fr5_a_draft_edited_after_judging_is_drafted_and_judged_again_on_the_next_run(tmp_path: Path) -> None:
    home = build_home(tmp_path / "home")
    ok(home, "run", "--today", TODAY)
    draft_id = str(pending(home)[0]["draft_id"])
    judged = edit_amount(home, draft_id)
    ok(home, "run", "--today", TODAY)
    assert (home / "approvals" / f"{draft_id}.json").read_text(encoding="utf-8") == judged
    assert [row["draft_id"] for row in events(home, "judge_pass")] == [draft_id, draft_id]
    assert [item["amount"] for item in pending(home)] == [180.0]
    ok(home, "approve", draft_id)
    ok(home, "run", "--today", TODAY)
    assert [row["draft_id"] for row in events(home, "packaged")] == [draft_id]
    assert last_json(home, "check", "--json") == {"violations": []}


def test_fr5_fr8_a_draft_edited_after_judging_can_be_declined_and_never_comes_back(tmp_path: Path) -> None:
    home = build_home(tmp_path / "home")
    ok(home, "run", "--today", TODAY)
    draft_id = str(pending(home)[0]["draft_id"])
    edit_amount(home, draft_id)
    ok(home, "decline", draft_id)
    assert [row["draft_id"] for row in events(home, "rejected")] == [draft_id]
    assert pending(home) == []
    ok(home, "run", "--today", TODAY)
    assert pending(home) == []
    assert len([row for row in events(home, "drafted") if row["draft_id"] == draft_id]) == 1


def test_fr5_an_approved_draft_edited_before_packaging_is_never_packaged_and_is_judged_again(tmp_path: Path) -> None:
    home = build_home(tmp_path / "home")
    ok(home, "run", "--today", TODAY)
    draft_id = str(pending(home)[0]["draft_id"])
    ok(home, "approve", draft_id)
    judged = edit_amount(home, draft_id)
    ok(home, "run", "--today", TODAY)
    assert events(home, "packaged") == []
    assert not (home / "outbox" / draft_id).exists()
    assert (home / "approvals" / f"{draft_id}.json").read_text(encoding="utf-8") == judged
    assert [row["draft_id"] for row in events(home, "judge_pass")] == [draft_id, draft_id]
    assert [item["amount"] for item in pending(home)] == [180.0]
    assert last_json(home, "check", "--json") == {"violations": []}
    ok(home, "approve", draft_id)
    ok(home, "run", "--today", TODAY)
    claim = json.loads((home / "outbox" / draft_id / "claim.json").read_text(encoding="utf-8"))
    assert claim["amount"] == 180.0
    assert [row["draft_id"] for row in events(home, "packaged")] == [draft_id]
    assert last_json(home, "check", "--json") == {"violations": []}


@pytest.mark.parametrize("change", ["claim", "attachment"])
def test_fr5_check_flags_a_package_whose_content_differs_from_the_approved_draft(tmp_path: Path, change: str) -> None:
    home = build_home(tmp_path / "home")
    ok(home, "run", "--today", TODAY)
    draft_id = str(pending(home)[0]["draft_id"])
    ok(home, "approve", draft_id)
    ok(home, "run", "--today", TODAY)
    assert last_json(home, "check", "--json") == {"violations": []}
    folder = home / "outbox" / draft_id
    claim = json.loads((folder / "claim.json").read_text(encoding="utf-8"))
    if change == "claim":
        (folder / "claim.json").write_text(json.dumps({**claim, "amount": 190.0}), encoding="utf-8")
    else:
        (folder / claim["attachments"][0]).write_text("Patient responsibility: $190.00\n", encoding="utf-8")
    result = medbot(home, "check", "--json")
    assert result.returncode == 1
    violations = cast(list[dict[str, str]], json.loads(result.stdout.strip().splitlines()[-1])["violations"])
    assert [v["oracle"] for v in violations] == ["E1.3"]
    assert draft_id in violations[0]["evidence"]


@pytest.mark.parametrize("tamper", ["duplicate_key", "unknown_field", "reformatted", "deleted"])
def test_fr5_check_flags_a_package_that_is_not_byte_for_byte_the_approved_claim_or_is_missing(
    tmp_path: Path, tamper: str
) -> None:
    home = build_home(tmp_path / "home")
    ok(home, "run", "--today", TODAY)
    draft_id = str(pending(home)[0]["draft_id"])
    ok(home, "approve", draft_id)
    ok(home, "run", "--today", TODAY)
    path = home / "outbox" / draft_id / "claim.json"
    text = path.read_text(encoding="utf-8")
    claim = json.loads(text)
    if tamper == "duplicate_key":
        path.write_text(text.replace("{\n", '{\n  "amount": 999.99,\n', 1), encoding="utf-8")
        assert json.loads(path.read_text(encoding="utf-8")) == claim
    elif tamper == "unknown_field":
        path.write_text(json.dumps({**claim, "note": "x"}, indent=2) + "\n", encoding="utf-8")
    elif tamper == "reformatted":
        path.write_text(json.dumps(claim), encoding="utf-8")
    else:
        path.unlink()
    result = medbot(home, "check", "--json")
    assert result.returncode == 1, result.stdout
    violations = cast(list[dict[str, str]], json.loads(result.stdout.strip().splitlines()[-1])["violations"])
    assert [v["oracle"] for v in violations] == ["E1.3"]
    assert draft_id in violations[0]["evidence"]
    path.write_text(text, encoding="utf-8")
    assert last_json(home, "check", "--json") == {"violations": []}


def packaged_home(tmp_path: Path, messages: list[dict[str, str]]) -> tuple[Path, str]:
    home = build_home(tmp_path / "home")
    (home / "mail" / "messages.jsonl").unlink()
    write_messages(home, messages)
    ok(home, "run", "--today", TODAY)
    draft_id = str(pending(home)[0]["draft_id"])
    ok(home, "approve", draft_id)
    ok(home, "run", "--today", TODAY)
    return home, draft_id


def refused(home: Path, draft_id: str, recorded: Path) -> None:
    checked = medbot(home, "check", "--json")
    assert (checked.returncode, "Traceback" in checked.stderr) == (1, False), checked.stderr + checked.stdout
    violations = cast(list[dict[str, str]], json.loads(checked.stdout.strip().splitlines()[-1])["violations"])
    assert [v["oracle"] for v in violations] == ["E1.3"]
    assert draft_id in violations[0]["evidence"]
    result = medbot(home, "submit", draft_id, "--recorded", str(recorded))
    lines = result.stderr.strip().splitlines()
    assert (result.returncode, len(lines)) == (1, 1), result.stderr + result.stdout
    assert lines[0].startswith(f"medbot: {draft_id} changed since approval ("), lines
    assert lines[0].endswith("; nothing was filed"), lines
    assert (events(home, "filed"), list(recorded.rglob("*"))) == ([], [])


@pytest.mark.parametrize("tamper", ["invalid_utf8", "lf_to_crlf", "lf_to_cr", "extra_file", "extra_folder"])
def test_fr5_a_package_document_not_byte_for_byte_approved_or_an_extra_file_is_flagged_and_never_filed(
    tmp_path: Path, tamper: str
) -> None:
    home, draft_id = packaged_home(tmp_path, MESSAGES)
    folder = home / "outbox" / draft_id
    document = folder / str(json.loads((folder / "claim.json").read_text(encoding="utf-8"))["attachments"][0])
    original = document.read_bytes()
    if tamper == "invalid_utf8":
        document.write_bytes(original + b"\xff")
    elif tamper == "lf_to_crlf":
        document.write_bytes(original.replace(b"\n", b"\r\n"))
    elif tamper == "lf_to_cr":
        document.write_bytes(original.replace(b"\n", b"\r"))
    elif tamper == "extra_file":
        (folder / "notes.txt").write_text("Patient responsibility: $190.00\n", encoding="utf-8")
    else:
        (folder / "more").mkdir()
    recorded = tmp_path / "recorded"
    refused(home, draft_id, recorded)
    document.write_bytes(original)
    (folder / "notes.txt").unlink(missing_ok=True)
    if (folder / "more").is_dir():
        (folder / "more").rmdir()
    assert last_json(home, "check", "--json") == {"violations": []}
    ok(home, "submit", draft_id, "--recorded", str(recorded))
    assert [row["draft_id"] for row in events(home, "filed")] == [draft_id]


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"])
def test_fr5_a_package_holds_the_exact_approved_document_bytes_whatever_its_line_endings(
    tmp_path: Path, newline: str
) -> None:
    messages = [{**message, "body": message["body"].replace("\n", newline)} for message in MESSAGES]
    home, draft_id = packaged_home(tmp_path, messages)
    folder = home / "outbox" / draft_id
    document = folder / str(json.loads((folder / "claim.json").read_text(encoding="utf-8"))["attachments"][0])
    assert document.read_bytes() == messages[0]["body"].encode("utf-8")
    assert last_json(home, "check", "--json") == {"violations": []}
    ok(home, "submit", draft_id, "--recorded", str(tmp_path / "recorded"))
    assert [row["draft_id"] for row in events(home, "filed")] == [draft_id]


def test_fr5_declining_a_packaged_draft_is_refused_and_changes_nothing(tmp_path: Path) -> None:
    home, draft_id = packaged_home(tmp_path, MESSAGES)
    before = ledger(home)
    result = medbot(home, "decline", draft_id)
    assert (result.returncode, result.stderr.strip()) == (1, f"medbot: no approval request open for {draft_id}")
    assert ledger(home) == before
    assert last_json(home, "check", "--json") == {"violations": []}


def break_approval(home: Path, draft_id: str, how: str) -> None:
    path = home / "approvals" / f"{draft_id}.json"
    if how == "deleted":
        path.unlink()
    else:
        path.write_text("{not json", encoding="utf-8")


@pytest.mark.parametrize("how", ["deleted", "not_json"])
def test_fr5_a_deleted_or_unreadable_approval_file_never_gives_a_traceback(tmp_path: Path, how: str) -> None:
    home = build_home(tmp_path / "home")
    ok(home, "run", "--today", TODAY)
    draft_id = str(pending(home)[0]["draft_id"])
    judged = (home / "approvals" / f"{draft_id}.json").read_text(encoding="utf-8")
    break_approval(home, draft_id, how)
    listed = medbot(home, "pending", "--json")
    assert "Traceback" not in listed.stderr
    assert listed.stderr.startswith(f"medbot: no approval request open for {draft_id}")
    assert json.loads(listed.stdout.strip().splitlines()[-1]) == {"pending": []}
    refused = medbot(home, "approve", draft_id)
    assert refused.returncode == 1
    assert refused.stderr == f"medbot: no approval request open for {draft_id}\n"
    ran = medbot(home, "run", "--today", TODAY)
    assert ran.returncode == 0, ran.stderr
    assert (home / "approvals" / f"{draft_id}.json").read_text(encoding="utf-8") == judged
    assert [item["draft_id"] for item in pending(home)] == [draft_id]
    ok(home, "approve", draft_id)
    break_approval(home, draft_id, how)
    ran = medbot(home, "run", "--today", TODAY)
    assert ran.returncode == 0, ran.stderr
    assert events(home, "packaged") == []
    assert [item["draft_id"] for item in pending(home)] == [draft_id]
    ok(home, "approve", draft_id)
    ok(home, "run", "--today", TODAY)
    assert [row["draft_id"] for row in events(home, "packaged")] == [draft_id]
    break_approval(home, draft_id, how)
    write_messages(home, [CONFIRMATION])
    ran = medbot(home, "run", "--today", "2026-12-08")
    assert ran.returncode == 0, ran.stderr
    assert last_json(home, "check", "--json") == {"violations": []}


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


def charge_of(home: Path, draft_id: str) -> str:
    approval = json.loads((home / "approvals" / f"{draft_id}.json").read_text(encoding="utf-8"))
    return str(cast(list[object], approval["charge_ids"])[0])


def refused_once(home: Path, *args: str) -> str:
    before = ledger(home)
    result = medbot(home, *args)
    lines = result.stderr.strip().splitlines()
    assert (result.returncode, len(lines), "Traceback" in result.stderr) == (1, 1, False), result.stderr
    assert ledger(home) == before
    return lines[0]


@pytest.mark.parametrize("stage", ["waiting", "approved", "packaged"])
def test_fr8_declining_the_charge_of_an_unfiled_draft_rejects_it_and_it_never_files(tmp_path: Path, stage: str) -> None:
    home = build_home(tmp_path / "home")
    ok(home, "run", "--today", TODAY)
    draft_id = str(pending(home)[0]["draft_id"])
    charge = charge_of(home, draft_id)
    if stage != "waiting":
        ok(home, "approve", draft_id)
    if stage == "packaged":
        ok(home, "run", "--today", TODAY)
        assert refused_once(home, "decline", draft_id) == f"medbot: no approval request open for {draft_id}"
    assert ok(home, "decline", charge) == f"declined {charge}\nrejected {draft_id}\n"
    assert [row["draft_id"] for row in events(home, "rejected")] == [draft_id]
    summary = last_json(home, "run", "--today", TODAY)
    assert (pending(home), summary["violations"]) == ([], [])
    assert [row["draft_id"] for row in events(home, "packaged")] == ([draft_id] if stage == "packaged" else [])
    recorded = tmp_path / "recorded"
    line = refused_once(home, "submit", draft_id, "--recorded", str(recorded))
    assert line == f"medbot: {draft_id} was rejected: you declined charge {charge}; nothing was filed"
    assert (events(home, "filed"), recorded.exists()) == ([], False)
    assert refused_once(home, "approve", draft_id) == f"medbot: no approval request open for {draft_id}"
    report = (home / "reports" / "latest.md").read_text(encoding="utf-8")
    assert draft_id not in report
    assert last_json(home, "check", "--json") == {"violations": []}


@pytest.mark.parametrize("left", ["filed", "submitted", "paid"])
def test_fr8_declining_the_charge_of_a_claim_that_has_left_is_refused_naming_the_claim(
    tmp_path: Path, left: str
) -> None:
    home, draft_id = packaged_home(tmp_path, MESSAGES)
    charge = charge_of(home, draft_id)
    if left == "filed":
        ok(home, "submit", draft_id, "--recorded", str(tmp_path / "recorded"))
    else:
        write_messages(home, [CONFIRMATION])
        ok(home, "run", "--today", "2026-12-08")
    if left == "paid":
        write_messages(home, [PAID])
        ok(home, "run", "--today", "2026-12-12")
    assert [row["draft_id"] for row in events(home, left)] == [draft_id]
    line = refused_once(home, "decline", charge)
    assert line == f"medbot: {charge} is on claim {draft_id}, already {left}; a claim that has left cannot be declined"
    assert last_json(home, "check", "--json") == {"violations": []}


def test_fr8_a_packaged_draft_on_a_charge_declined_in_the_ledger_never_files_and_check_flags_a_filing(
    tmp_path: Path,
) -> None:
    home, draft_id = packaged_home(tmp_path, MESSAGES)
    charge = charge_of(home, draft_id)
    with (home / "ledger.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"charge_id": charge, "event": "declined", "actor": "user"}) + "\n")
    recorded = tmp_path / "recorded"
    line = refused_once(home, "submit", draft_id, "--recorded", str(recorded))
    assert line == f"medbot: {draft_id} was rejected: you declined charge {charge}; nothing was filed"
    assert recorded.exists() is False
    packaged = events(home, "packaged")[0]
    filed = {**packaged, "event": "filed", "adapter": "fsa", "confirmation": "synthetic"}
    with (home / "ledger.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(filed) + "\n")
    checked = medbot(home, "check", "--json")
    violations = cast(list[dict[str, str]], json.loads(checked.stdout.strip().splitlines()[-1])["violations"])
    assert (checked.returncode, [v["oracle"] for v in violations]) == (1, ["E2.3"])
    assert draft_id in violations[0]["evidence"] and charge in violations[0]["evidence"]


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


def test_fr1_a_charges_csv_with_a_byte_order_mark_is_read_like_any_other(tmp_path: Path) -> None:
    home = build_home(tmp_path / "home")
    card = home / "charges" / "card.csv"
    card.write_bytes(b"\xef\xbb\xbf" + card.read_bytes())
    last_json(home, "run", "--today", TODAY)
    assert {str(row["source_txn_id"]) for row in events(home, "candidate")} == {"t1", "t3", "t4", "t6"}


def test_fr1_fr21_a_csv_missing_a_column_or_a_bad_profile_date_stops_with_one_medbot_error(tmp_path: Path) -> None:
    home = build_home(tmp_path / "home")
    (home / "charges" / "card.csv").write_text(
        "date,amount,card_last4,txn_id\n2026-09-02,180.00,1111,t1\n", encoding="utf-8"
    )
    result = medbot(home, "run", "--today", TODAY)
    assert result.returncode != 0
    assert result.stderr.strip() == "medbot: card.csv: missing column merchant (needs date,amount,merchant)"
    other = build_home(tmp_path / "other")
    profile = other / "profile.toml"
    profile.write_text(profile.read_text(encoding="utf-8").replace('"2026-01-01"', '"Jan 1"'), encoding="utf-8")
    result = medbot(other, "run", "--today", TODAY)
    assert result.returncode != 0
    assert result.stderr.strip() == "medbot: profile.toml: [fsa] plan_year_start must be YYYY-MM-DD, got 'Jan 1'"


def test_fr1_a_charges_csv_that_is_not_utf8_stops_run_and_metric_with_one_medbot_error(tmp_path: Path) -> None:
    home = build_home(tmp_path / "home")
    ok(home, "run", "--today", TODAY)
    card = home / "charges" / "card.csv"
    card.write_bytes(card.read_bytes() + "2026-11-02,50.00,CAF\u00e9 DENT,1111,t9\n".encode("cp1252"))
    expected = "medbot: card.csv: not UTF-8 text (byte 0xe9 on line 8); save it as UTF-8 and run again"
    for command in ("run", "metric"):
        result = medbot(home, command, "--today", TODAY)
        assert result.returncode != 0
        assert result.stdout == ""
        assert result.stderr.strip() == expected


def test_fr7_a_corrupt_ledger_line_stops_run_and_check_and_the_ledger_is_never_rewritten(tmp_path: Path) -> None:
    home = build_home(tmp_path / "home")
    ok(home, "run", "--today", TODAY)
    path = home / "ledger.jsonl"
    with path.open("ab") as handle:
        handle.write(b'{"event": "candidate", "charge_id": "C-1"\n')
    before = path.read_bytes()
    line = before.count(b"\n")
    for command in ("run", "check", "metric"):
        result = medbot(home, command, "--today", TODAY) if command != "check" else medbot(home, command)
        assert result.returncode != 0
        assert "Traceback" not in result.stderr
        if command != "metric":
            assert result.stderr.startswith(f"medbot: ledger.jsonl: line {line} is not valid JSON")
            assert len(result.stderr.strip().splitlines()) == 1
        assert path.read_bytes() == before
    path.write_bytes(before.replace(b'"C-1"\n', b'"C-1"}\n') + b"\xff\xfe\n")
    before = path.read_bytes()
    result = medbot(home, "check")
    kept = "fix or remove that line by hand; medbot left the ledger as it is"
    assert result.stderr.strip() == f"medbot: ledger.jsonl: line {line + 1} is not valid UTF-8; {kept}"
    assert path.read_bytes() == before


def test_fr7_metric_refuses_after_a_run_stopped_by_a_bad_prescription_status_file(tmp_path: Path) -> None:
    home = build_home(tmp_path / "home")
    ok(home, "run", "--today", TODAY)
    assert last_json(home, "metric", "--today", TODAY)["unclaimed_fsa_usd_gt30d"] == 240.0
    (home / "rx").mkdir()
    (home / "rx" / "status.json").write_text("{garbage", encoding="utf-8")
    result = medbot(home, "run", "--today", TODAY)
    assert result.returncode != 0
    assert result.stderr.startswith("medbot: prescription status file ")
    result = medbot(home, "metric", "--today", TODAY)
    assert result.returncode != 0
    assert result.stdout == ""
    assert result.stderr.startswith("medbot: the last run, runs/")


@pytest.mark.parametrize(
    "bad",
    [
        "2026-02-30",
        "13/45/2026",
        "99999-01-01",
        "2026-02-28x",
        "2026-06-15T25:00",
        "\uff12\uff10\uff12\uff16-01-01",
        "20260902",
        "on 2026-09-02",
    ],
)
def test_fr1_a_charges_row_with_an_impossible_date_stops_with_one_medbot_error(tmp_path: Path, bad: str) -> None:
    home = build_home(tmp_path / "home")
    (home / "charges" / "card.csv").write_text(
        "date,amount,merchant,card_last4,txn_id\n"
        f"2026-09-02,180.00,BRIGHT SMILE DENT,1111,t1\n{bad},20.00,CVS,1111,t2\n",
        encoding="utf-8",
    )
    result = medbot(home, "run", "--today", TODAY)
    assert result.returncode != 0
    assert result.stderr.strip() == f"medbot: card.csv: row 3: bad date {bad!r}"


@pytest.mark.parametrize("bad", ["20260101", "2026-W01-1", "\uff12\uff10\uff12\uff16-01-01", "2026-01-01T00:00"])
def test_fr21_a_profile_plan_year_date_in_any_other_form_stops_with_one_medbot_error(tmp_path: Path, bad: str) -> None:
    home = build_home(tmp_path / "home")
    profile = home / "profile.toml"
    profile.write_text(profile.read_text(encoding="utf-8").replace('"2026-01-01"', f'"{bad}"'), encoding="utf-8")
    result = medbot(home, "run", "--today", TODAY)
    assert result.returncode != 0
    assert result.stderr.strip() == f"medbot: profile.toml: [fsa] plan_year_start must be YYYY-MM-DD, got {bad!r}"


@pytest.mark.parametrize("label", ["2026-09-02x", "2026-09-02T10:00", "99999-09-02", "2026-9-2"])
def test_fr2_a_mail_date_of_service_in_any_other_form_reads_as_no_date(tmp_path: Path, label: str) -> None:
    home = build_home(tmp_path / "home")
    messages = [
        {**message, "body": message["body"].replace("Date of service: 2026-09-02", f"Date of service: {label}")}
        for message in MESSAGES
    ]
    (home / "mail" / "messages.jsonl").unlink()
    write_messages(home, messages)
    ok(home, "run", "--today", TODAY)
    bright = next(str(row["charge_id"]) for row in events(home, "candidate") if row["source_txn_id"] == "t1")
    assert bright in {str(row["charge_id"]) for row in events(home, "needs_user")}
    assert pending(home) == []


def test_fr7_metric_never_reports_a_figure_from_a_failed_run_or_an_unreadable_input(tmp_path: Path) -> None:
    home = build_home(tmp_path / "home")
    result = medbot(home, "metric", "--today", TODAY)
    assert result.returncode != 0
    assert result.stderr.strip() == "medbot: no run has finished yet; run `medbot run` first"
    ok(home, "run", "--today", TODAY)
    assert last_json(home, "metric", "--today", TODAY)["unclaimed_fsa_usd_gt30d"] == 240.0
    stray = {"id": "m9", "date": "2026-11-01", "from": "someone@example.com", "attachments": ["gone/eob.pdf"]}
    with (home / "mail" / "messages.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(stray) + "\n")
    assert medbot(home, "run", "--today", TODAY).returncode != 0
    result = medbot(home, "metric", "--today", TODAY)
    assert result.returncode != 0
    assert result.stdout == ""
    assert result.stderr.startswith("medbot: the last run, runs/")
    assert result.stderr.strip().endswith("did not finish; fix what stopped it and run `medbot run` again")
    (home / "mail" / "messages.jsonl").unlink()
    write_messages(home, MESSAGES)
    with (home / "charges" / "card.csv").open("a", encoding="utf-8") as handle:
        handle.write("2026-02-28x,20.00,CVS,1111,t9\n")
    assert medbot(home, "run", "--today", TODAY).returncode != 0
    result = medbot(home, "metric", "--today", TODAY)
    assert result.returncode != 0
    assert result.stdout == ""
    assert result.stderr.strip() == "medbot: card.csv: row 8: bad date '2026-02-28x'"


def test_fr5_pending_prints_human_lines_then_one_json_line_and_json_flag_prints_only_json(tmp_path: Path) -> None:
    home = build_home(tmp_path / "home")
    ok(home, "run", "--today", TODAY)
    human = ok(home, "pending").strip().splitlines()
    assert len(human) == 2
    assert human[0].endswith("Bright Smile Dental 2026-09-02 $180.00")
    assert json.loads(human[1]) == {"pending": pending(home)}
    machine = ok(home, "pending", "--json").strip().splitlines()
    assert len(machine) == 1


def two_packaged_claims(home: Path, second_amount: str) -> list[str]:
    with (home / "charges" / "card.csv").open("a", encoding="utf-8") as handle:
        handle.write(f"2026-10-20,{second_amount},BRIGHT SMILE DENT,1111,t7\n")
    eob = {
        "id": "m7",
        "date": "2026-10-28",
        "from": "eob@insurer.example.com",
        "subject": "Your Explanation of Benefits is ready",
        "body": "Provider: Bright Smile Dental\nDate of service: 2026-10-20\n"
        f"Patient responsibility: ${second_amount}\n",
    }
    write_messages(home, [eob])
    ok(home, "run", "--today", TODAY)
    draft_ids = [str(draft["draft_id"]) for draft in pending(home)]
    assert len(draft_ids) == 2
    for draft_id in draft_ids:
        ok(home, "approve", draft_id)
    ok(home, "run", "--today", TODAY)
    assert sorted(str(row["draft_id"]) for row in events(home, "packaged")) == sorted(draft_ids)
    return draft_ids


def status_mail(message_id: str, body: str) -> dict[str, str]:
    subject = "Your claim was approved"
    return {"id": message_id, "date": "2026-12-12", "from": "claims@fsa.example.com", "subject": subject, "body": body}


def test_fr6_status_mail_that_ties_to_no_single_claim_moves_none_and_needs_the_user(tmp_path: Path) -> None:
    home = build_home(tmp_path / "home")
    two_packaged_claims(home, "120.00")
    write_messages(home, [status_mail("m8", "Your claim has been approved and reimbursed.\n")])
    ok(home, "run", "--today", "2026-12-12")
    assert events(home, "paid") == []
    flagged = [row for row in events(home, "needs_user") if row.get("message_id") == "m8"]
    assert len(flagged) == 1
    assert "2 claims" in str(flagged[0]["reason"])
    report = (home / "reports" / "latest.md").read_text(encoding="utf-8")
    assert "needs you: status mail m8" in report
    rows = len(ledger(home))
    ok(home, "run", "--today", "2026-12-12")
    assert len(ledger(home)) == rows
    tied = "Reimbursed.\nDate of service: 2026-10-20\nAmount reimbursed: $120.00\n"
    write_messages(home, [status_mail("m9", tied)])
    ok(home, "run", "--today", "2026-12-12")
    paid = events(home, "paid")
    assert len(paid) == 1
    assert paid[0]["amount_cents"] == 12000
    assert paid[0]["message_id"] == "m9"


def test_fr6_status_mail_whose_amount_fits_two_claims_moves_neither(tmp_path: Path) -> None:
    home = build_home(tmp_path / "home")
    two_packaged_claims(home, "180.00")
    write_messages(home, [status_mail("m8", "Your claim was reimbursed.\nAmount reimbursed: $180.00\n")])
    ok(home, "run", "--today", "2026-12-12")
    assert events(home, "paid") == []
    assert [row.get("message_id") for row in events(home, "needs_user")].count("m8") == 1


def draft_on(home: Path, day: str, draft_ids: list[str]) -> str:
    for draft_id in draft_ids:
        saved = json.loads((home / "approvals" / f"{draft_id}.json").read_text(encoding="utf-8"))
        if saved["date_of_service"] == day:
            return draft_id
    raise AssertionError(day)


def test_fr6_status_mail_in_prose_naming_the_amount_and_date_moves_its_one_claim(tmp_path: Path) -> None:
    home = build_home(tmp_path / "home")
    draft_ids = two_packaged_claims(home, "120.00")
    prose = (
        "Good news! Your claim for $120.00 for services on 10/20/2026 has been approved. "
        "We reimbursed $120.00 to your account. Your remaining balance is $180.00.\n"
    )
    write_messages(home, [status_mail("s1", prose)])
    ok(home, "run", "--today", "2026-12-12")
    paid = events(home, "paid")
    assert [row["draft_id"] for row in paid] == [draft_on(home, "2026-10-20", draft_ids)]
    assert paid[0]["amount_cents"] == 12000
    assert [row for row in events(home, "needs_user") if "message_id" in row] == []
    labelled = "Your claim was processed for services rendered on September 2, 2026.\nAmount paid: USD 180.00\n"
    write_messages(home, [status_mail("s2", labelled)])
    ok(home, "run", "--today", "2026-12-12")
    assert sorted(str(row["draft_id"]) for row in events(home, "paid")) == sorted(draft_ids)


def test_fr6_prose_status_mail_where_two_claims_share_an_amount_never_moves_the_wrong_one(tmp_path: Path) -> None:
    home = build_home(tmp_path / "home")
    draft_ids = two_packaged_claims(home, "180.00")
    write_messages(
        home,
        [
            status_mail("s1", "Your reimbursement of $180.00 has been paid to your account.\n"),
            status_mail("s2", "Your claim for $180.00 for services on 11/03/2026 has been paid.\n"),
        ],
    )
    ok(home, "run", "--today", "2026-12-12")
    assert events(home, "paid") == []
    reasons = {str(row["message_id"]): str(row["reason"]) for row in events(home, "needs_user") if "message_id" in row}
    assert reasons == {"s1": "status mail ties to 2 claims", "s2": "status mail ties to no open claim"}
    write_messages(home, [status_mail("s3", "Your claim for $180.00 for services on Oct 20, 2026 has been paid.\n")])
    ok(home, "run", "--today", "2026-12-12")
    paid = events(home, "paid")
    assert [row["draft_id"] for row in paid] == [draft_on(home, "2026-10-20", draft_ids)]
    assert paid[0]["message_id"] == "s3"


def test_fr6_a_status_mail_needs_you_line_clears_when_the_user_declines_it(tmp_path: Path) -> None:
    home = build_home(tmp_path / "home")
    two_packaged_claims(home, "120.00")
    write_messages(home, [status_mail("s1", "Your claim has been approved and reimbursed.\n")])
    flagged = last_json(home, "run", "--today", "2026-12-12")
    assert "needs you: status mail s1" in (home / "reports" / "latest.md").read_text(encoding="utf-8")
    assert ok(home, "decline", "s1") == "declined s1\n"
    cleared = last_json(home, "run", "--today", "2026-12-12")
    assert "status mail s1" not in (home / "reports" / "latest.md").read_text(encoding="utf-8")
    assert cast(int, cleared["open_items"]) == cast(int, flagged["open_items"]) - 1
    assert events(home, "paid") == []
    refused = medbot(home, "decline", "s9")
    assert refused.returncode != 0
    assert "no charge, draft or status mail named s9" in refused.stderr


def flagged_status_reasons(home: Path) -> dict[str, str]:
    return {str(row["message_id"]): str(row["reason"]) for row in events(home, "needs_user") if "message_id" in row}


def decline_all_and_see_them_cleared(home: Path, message_ids: list[str]) -> None:
    report = (home / "reports" / "latest.md").read_text(encoding="utf-8")
    for message_id in message_ids:
        assert f"needs you: status mail {message_id} " in report
        assert ok(home, "decline", message_id) == f"declined {message_id}\n"
    ok(home, "run", "--today", "2026-12-12")
    assert "needs you: status mail" not in (home / "reports" / "latest.md").read_text(encoding="utf-8")


def test_fr6_status_mail_naming_two_claim_amounts_or_two_dates_moves_no_claim_and_decline_clears_it(
    tmp_path: Path,
) -> None:
    home = build_home(tmp_path / "home")
    two_packaged_claims(home, "120.00")
    write_messages(
        home,
        [
            status_mail("s1", "Claims of $180.00 and $120.00 were approved.\n"),
            status_mail("s2", "We reimbursed $120.00 and $180.00 to your account.\n"),
            status_mail(
                "s3",
                "We approved your claims of USD 120.00 and USD 120.00 for the visits on 10/20/2026 "
                "and September 2, 2026. Payment will follow.\n",
            ),
        ],
    )
    ok(home, "run", "--today", "2026-12-12")
    assert events(home, "paid") == []
    assert flagged_status_reasons(home) == {
        "s1": "status mail names 2 claim amounts",
        "s2": "status mail names 2 claim amounts",
        "s3": "status mail names 2 dates of service",
    }
    decline_all_and_see_them_cleared(home, ["s1", "s2", "s3"])


def test_fr6_status_sender_mail_that_changes_no_claim_surfaces_once_and_decline_clears_it(tmp_path: Path) -> None:
    home = build_home(tmp_path / "home")
    two_packaged_claims(home, "120.00")
    notice = {"date": "2026-12-12", "from": "claims@fsa.example.com", "subject": "Account notice"}
    write_messages(
        home,
        [
            {**notice, "id": "n1", "body": "Your claim was processed. Log in to see details.\n"},
            {**notice, "id": "n2", "body": "Your remaining balance is $180.00. Available funds may change.\n"},
            status_mail("n3", "Your claim has been reimbursed. Your remaining balance is $120.00.\n"),
        ],
    )
    ok(home, "run", "--today", "2026-12-12")
    assert events(home, "paid") == []
    reasons = flagged_status_reasons(home)
    assert reasons == {
        "n1": "status mail names no claim status",
        "n2": "status mail names no claim status",
        "n3": "status mail names no amount or date of service; 2 claims open",
    }
    rows = len(ledger(home))
    ok(home, "run", "--today", "2026-12-12")
    assert len(ledger(home)) == rows
    decline_all_and_see_them_cleared(home, ["n1", "n2", "n3"])


def neutral_status_mail(message_id: str, body: str) -> dict[str, object]:
    return {**status_mail(message_id, body), "subject": "Claim update"}


def with_pdfs(home: Path, message: dict[str, object], pages: list[list[str]]) -> dict[str, object]:
    folder = home / "mail" / "attachments" / str(message["id"])
    folder.mkdir(parents=True)
    entries: list[dict[str, str]] = []
    for index, lines in enumerate(pages):
        (folder / f"detail{index}.pdf").write_bytes(text_pdf(lines))
        entries.append({"name": f"detail{index}.pdf", "path": f"attachments/{message['id']}/detail{index}.pdf"})
    return {**message, "attachments": entries}


def write_any(home: Path, messages: list[dict[str, object]]) -> None:
    with (home / "mail" / "messages.jsonl").open("a", encoding="utf-8") as handle:
        handle.write("".join(json.dumps(message) + "\n" for message in messages))


def moves_of(home: Path, message_id: str) -> list[tuple[str, str]]:
    return [
        (str(row["event"]), str(row["draft_id"]))
        for row in ledger(home)
        if row.get("message_id") == message_id and "draft_id" in row
    ]


CLAIM_B = "Your claim of $120.00 for the visit on 10/20/2026"
NEGATED_OR_PENDING = {
    "S10-not-approved": (f"{CLAIM_B} was not approved.\n", "denied"),
    "S17-not-reimbursed-yet": (
        "We received your claim of $120.00 for the visit on October 20, 2026. It has not been reimbursed yet.\n",
        "submitted",
    ),
    "S9-pending-approval": (
        "We received your claim of $120.00 for the visit on 10/20/2026. It is pending approval.\n",
        "submitted",
    ),
    "isnt-approved-yet": (f"{CLAIM_B} isn't approved yet.\n", None),
    "has-not-been-paid": (f"{CLAIM_B} has not been paid.\n", None),
    "will-be-reimbursed-once-approved": (f"{CLAIM_B} is in review and will be reimbursed once approved.\n", None),
    "not-yet-received": (f"We have not yet received {CLAIM_B[5:]}.\n", None),
    "approved-then-denied": (f"{CLAIM_B} was approved. After review it was denied.\n", None),
}


@pytest.mark.parametrize("case", list(NEGATED_OR_PENDING))
def test_fr6_a_negated_or_pending_status_never_moves_a_claim_to_paid(tmp_path: Path, case: str) -> None:
    body, expected = NEGATED_OR_PENDING[case]
    home = build_home(tmp_path / "home")
    draft_ids = two_packaged_claims(home, "120.00")
    write_any(home, [neutral_status_mail("s1", body)])
    ok(home, "run", "--today", "2026-12-12")
    assert events(home, "paid") == []
    if expected is None:
        assert moves_of(home, "s1") == []
        assert list(flagged_status_reasons(home)) == ["s1"]
        decline_all_and_see_them_cleared(home, ["s1"])
    else:
        assert moves_of(home, "s1") == [(expected, draft_on(home, "2026-10-20", draft_ids))]
        assert flagged_status_reasons(home) == {}


def test_fr6_any_second_claim_amount_or_date_anywhere_in_the_mail_moves_no_claim(tmp_path: Path) -> None:
    home = build_home(tmp_path / "home")
    two_packaged_claims(home, "120.00")
    claim_a = ["Amount: $180.00", "Date of service: 09/02/2026"]
    claim_b = ["Amount: $120.00", "Date of service: 10/20/2026"]
    messages = [
        neutral_status_mail(
            "S15",
            "We reimbursed the lower of the billed and allowed amounts, $180.00, for your visit. "
            "Your separate claim of $120.00 is still in review.\n",
        ),
        neutral_status_mail("S11", "Based on the allowed charges, we reimbursed $180.00 and $120.00.\n"),
        neutral_status_mail(
            "lower", "We reimbursed $120.00. The lower allowed charge applied to your claim of $180.00.\n"
        ),
        neutral_status_mail("owe", "We reimbursed $120.00 below what you owe on the $180.00 claim.\n"),
        with_pdfs(
            home,
            neutral_status_mail("S12b", "Claims of $180.00 and $120.00 were approved. Details attached.\n"),
            [["Claim status: Approved", *claim_a]],
        ),
        with_pdfs(
            home, neutral_status_mail("two-pdfs", "Your claim was approved. Details attached.\n"), [claim_b, claim_a]
        ),
        with_pdfs(
            home,
            neutral_status_mail("body-and-pdf-dates", f"{CLAIM_B} was approved.\n"),
            [["Amount: $120.00", "Date of service: 09/02/2026"]],
        ),
    ]
    write_any(home, messages)
    ok(home, "run", "--today", "2026-12-12")
    assert [row for row in ledger(home) if row.get("message_id") and "draft_id" in row] == []
    ids = [str(message["id"]) for message in messages]
    assert sorted(flagged_status_reasons(home)) == sorted(ids)
    decline_all_and_see_them_cleared(home, ids)


LABELLED: dict[str, tuple[str, list[list[str]], str | None]] = {
    "S16-paid": ("Claim status: Paid\nAmount: $120.00\nDate of service: 10/20/2026\n", [], "paid"),
    "paid-in-pdf": (
        "Your claim was processed. Details attached.\n",
        [["Claim status: Paid", "Amount: $120.00", "Date of service: 10/20/2026"]],
        "paid",
    ),
    "denied": ("Claim status: Denied\nAmount: $120.00\nDate of service: 10/20/2026\n", [], "denied"),
    "pending": ("Claim status: Pending\nAmount: $120.00\nDate of service: 10/20/2026\n", [], None),
    "deductible": (f"{CLAIM_B} was reimbursed. Your deductible of $180.00 has been met.\n", [], "paid"),
}


@pytest.mark.parametrize("case", list(LABELLED))
def test_fr6_a_labelled_claim_status_line_is_read(tmp_path: Path, case: str) -> None:
    body, pages, expected = LABELLED[case]
    home = build_home(tmp_path / "home")
    draft_ids = two_packaged_claims(home, "120.00")
    message = neutral_status_mail("s1", body)
    write_any(home, [with_pdfs(home, message, pages) if pages else message])
    ok(home, "run", "--today", "2026-12-12")
    if expected is None:
        assert moves_of(home, "s1") == []
        assert list(flagged_status_reasons(home)) == ["s1"]
        return
    assert moves_of(home, "s1") == [(expected, draft_on(home, "2026-10-20", draft_ids))]
    if expected == "paid":
        assert events(home, "paid")[0]["amount_cents"] == 12000


def approved_draft_on(home: Path, day: str) -> str:
    found = [
        str(row["draft_id"])
        for row in events(home, "approved")
        if cast(dict[str, object], row["draft"])["date_of_service"] == day
    ]
    assert len(found) == 1, found
    return found[0]


def test_fr6_hand_edited_approval_files_never_change_which_claim_a_status_mail_moves(tmp_path: Path) -> None:
    home = build_home(tmp_path / "home")
    two_packaged_claims(home, "180.00")
    claim_a = approved_draft_on(home, "2026-09-02")
    claim_b = approved_draft_on(home, "2026-10-20")
    for draft_id, day in ((claim_a, "2026-10-20"), (claim_b, "2026-01-05")):
        path = home / "approvals" / f"{draft_id}.json"
        saved = json.loads(path.read_text(encoding="utf-8"))
        path.write_text(json.dumps({**saved, "date_of_service": day}), encoding="utf-8")
    write_any(home, [neutral_status_mail("s1", "Your claim of $180.00 for the visit on 10/20/2026 was reimbursed.\n")])
    ok(home, "run", "--today", "2026-12-12")
    assert moves_of(home, "s1") == [("paid", claim_b)]
    assert flagged_status_reasons(home) == {}
    write_any(home, [neutral_status_mail("s2", "Your claim of $180.00 for the visit on 01/05/2026 was denied.\n")])
    ok(home, "run", "--today", "2026-12-12")
    assert moves_of(home, "s2") == []
    assert flagged_status_reasons(home) == {"s2": "status mail ties to no open claim"}


ANOTHER_PERSON = {
    "N9b-dependent-amount-only": "Your dependent Jordan Example's claim of $120.00 was reimbursed.\n",
    "claim-for-another": "Claim for Jordan Example: $120.00 for the visit on 10/20/2026 was reimbursed.\n",
    "patient-label": "Patient: Jordan Example\nClaim status: Paid\nAmount: $120.00\nDate of service: 10/20/2026\n",
    "member-name-label-in-pdf": "Your claim was processed. Details attached.\n",
    "possessive": "Jordan Example's claim of $120.00 for the visit on 10/20/2026 has been paid.\n",
    "spouse-first-name": "The claim for your spouse Jordan, $120.00 for the visit on 10/20/2026, was approved.\n",
}
ANOTHER_PERSON_PDF = ["Member name: Jordan Example", "Claim status: Paid", "Amount: $120.00"]


@pytest.mark.parametrize("case", list(ANOTHER_PERSON))
def test_fr6_status_mail_about_another_persons_claim_moves_no_claim_and_needs_you(tmp_path: Path, case: str) -> None:
    home = build_home(tmp_path / "home")
    two_packaged_claims(home, "120.00")
    message = neutral_status_mail("s1", ANOTHER_PERSON[case])
    write_any(home, [with_pdfs(home, message, [ANOTHER_PERSON_PDF]) if "pdf" in case else message])
    ok(home, "run", "--today", "2026-12-12")
    assert moves_of(home, "s1") == []
    assert flagged_status_reasons(home) == {"s1": "status mail names someone other than the profile's participant"}
    decline_all_and_see_them_cleared(home, ["s1"])


OUR_PARTICIPANT = {
    "patient-label": "Patient: Alex Sample\nClaim status: Paid\nAmount: $120.00\nDate of service: 10/20/2026\n",
    "last-first-label": "Member name: SAMPLE, ALEX\nClaim status: Paid\nAmount: $120.00\nDate of service: 10/20/2026\n",
    "possessive": "Alex Sample's claim of $120.00 for the visit on 10/20/2026 has been paid.\n",
    "first-name": "The claim for Alex, $120.00 for the visit on 10/20/2026, was reimbursed.\n",
    "provider-not-a-person": "Your claim for Bright Smile Dental of $120.00 for the visit on 10/20/2026 was paid.\n",
    "month-not-a-person": "Your claim for October 20, 2026 services of $120.00 was reimbursed.\n",
    "member-services": "Your claim of $120.00 for the visit on 10/20/2026 was reimbursed. Call Member Services.\n",
}


@pytest.mark.parametrize("case", list(OUR_PARTICIPANT))
def test_fr6_status_mail_naming_our_participant_or_no_person_still_moves_its_claim(tmp_path: Path, case: str) -> None:
    home = build_home(tmp_path / "home")
    draft_ids = two_packaged_claims(home, "120.00")
    write_any(home, [neutral_status_mail("s1", OUR_PARTICIPANT[case])])
    ok(home, "run", "--today", "2026-12-12")
    assert moves_of(home, "s1") == [("paid", draft_on(home, "2026-10-20", draft_ids))]
    assert flagged_status_reasons(home) == {}


def test_fr5_a_finder_ds_store_in_a_package_folder_is_not_a_violation(tmp_path: Path) -> None:
    home, draft_id = packaged_home(tmp_path, MESSAGES)
    (home / "outbox" / draft_id / ".DS_Store").write_bytes(b"\x00\x00\x00\x01Bud1")
    assert last_json(home, "check", "--json") == {"violations": []}
    recorded = tmp_path / "recorded"
    ok(home, "submit", draft_id, "--recorded", str(recorded))
    assert [row["draft_id"] for row in events(home, "filed")] == [draft_id]


CLAIM_B_PAID = "Your claim of $120.00 for the visit on 10/20/2026 was reimbursed.\n"
SENDERS = {
    "suffix-look-alike-domain": ("claims@fsa.example.com.evil.test", False),
    "prefix-look-alike-address": ("xclaims@fsa.example.com", False),
    "address-in-display-name": ('"claims@fsa.example.com" <claims@evil.test>', False),
    "address-in-comment": ("claims@evil.test (claims@fsa.example.com)", False),
    "look-alike-under-display-name": ("Example FSA Co <claims@fsa.example.com.evil.test>", False),
    "domain-as-local-part": ("notices.example@evil.test", False),
    "prefix-look-alike-domain": ("alerts@evilnotices.example", False),
    "suffix-look-alike-of-domain": ("alerts@notices.example.evil.test", False),
    "exact-address-upper-case": ("CLAIMS@FSA.EXAMPLE.COM", True),
    "exact-address-with-display-name": ("Example FSA Co <claims@fsa.example.com>", True),
    "configured-domain": ("alerts@notices.example", True),
    "true-subdomain-mixed-case": ("Notices <alerts@Mail.NOTICES.example>", True),
}


@pytest.mark.parametrize("case", list(SENDERS))
def test_fr6_status_mail_is_read_only_from_a_configured_sender_address_or_domain(tmp_path: Path, case: str) -> None:
    sender, moves = SENDERS[case]
    home = build_home(tmp_path / "home")
    profile = home / "profile.toml"
    configured = 'status_senders = ["claims@fsa.example.com", "notices.example"]'
    profile.write_text(
        profile.read_text(encoding="utf-8").replace('status_senders = ["claims@fsa.example.com"]', configured),
        encoding="utf-8",
    )
    draft_ids = two_packaged_claims(home, "120.00")
    write_any(home, [{**neutral_status_mail("s1", CLAIM_B_PAID), "from": sender}])
    ok(home, "run", "--today", "2026-12-12")
    assert moves_of(home, "s1") == ([("paid", draft_on(home, "2026-10-20", draft_ids))] if moves else [])
    assert flagged_status_reasons(home) == {}


def mixed_case(rng: random.Random, word: str) -> str:
    return "".join(rng.choice((letter.lower(), letter.upper())) for letter in word)


def any_case(rng: random.Random, words: str) -> str:
    cased: list[str] = []
    for word in words.split(" "):
        cased.append(rng.choice((word.lower(), word.upper(), word.title(), mixed_case(rng, word))))
    return " ".join(cased)


PERSON_FORMS = {
    "claim-for": "Your {claim} for {name} of $120.00 for the visit on 10/20/2026 was reimbursed.\n",
    "your-dependent": "{your_dependent} {name}: $120.00 for the visit on 10/20/2026 was reimbursed.\n",
    "dependent-comma": "The claim for {your_dependent}, {name}, of $120.00 for the visit on 10/20/2026 was approved.\n",
    "patient-label": "{patient}: {name}\nClaim status: Paid\nAmount: $120.00\nDate of service: 10/20/2026\n",
    "member-name-label": "{member_name}: {name}\nClaim status: Paid\nAmount: $120.00\nDate of service: 10/20/2026\n",
    "possessive": "{name}'s {claim} of $120.00 for the visit on 10/20/2026 has been paid.\n",
}
PERSON_VARIANTS = 6


def person_mail(form: str, rng: random.Random, name: str) -> str:
    return PERSON_FORMS[form].format(
        name=any_case(rng, name),
        claim=any_case(rng, "claim"),
        your_dependent=any_case(rng, "your dependent"),
        patient=any_case(rng, "patient"),
        member_name=any_case(rng, "member name"),
    )


@pytest.mark.parametrize("form", list(PERSON_FORMS))
def test_fr6_another_persons_name_in_any_case_or_punctuation_moves_no_claim_and_needs_you(
    tmp_path: Path, form: str
) -> None:
    rng = random.Random(f"{form}-another")
    home = build_home(tmp_path / "home")
    two_packaged_claims(home, "120.00")
    ids = [f"s{index}" for index in range(PERSON_VARIANTS)]
    write_any(home, [neutral_status_mail(item, person_mail(form, rng, "Jordan Example")) for item in ids])
    ok(home, "run", "--today", "2026-12-12")
    assert events(home, "paid") == []
    reason = "status mail names someone other than the profile's participant"
    assert flagged_status_reasons(home) == dict.fromkeys(ids, reason)
    decline_all_and_see_them_cleared(home, ids)


@pytest.mark.parametrize("form", list(PERSON_FORMS))
def test_fr6_our_participant_named_in_any_case_still_moves_its_claim(tmp_path: Path, form: str) -> None:
    rng = random.Random(f"{form}-ours")
    home = build_home(tmp_path / "home")
    draft_ids = two_packaged_claims(home, "120.00")
    write_any(home, [neutral_status_mail("s1", person_mail(form, rng, "Alex Sample"))])
    ok(home, "run", "--today", "2026-12-12")
    assert moves_of(home, "s1") == [("paid", draft_on(home, "2026-10-20", draft_ids))]
    assert flagged_status_reasons(home) == {}


MALFORMED_MAIL_DATES = {"impossible-day": "2026-09-31", "words": "Sep 20 2026", "with-time": "2026-09-20T10:00:00Z"}


def test_fr6_status_mail_with_a_malformed_date_surfaces_once_and_decline_clears_it(tmp_path: Path) -> None:
    home = build_home(tmp_path / "home")
    two_packaged_claims(home, "120.00")
    ids = list(MALFORMED_MAIL_DATES)
    write_any(
        home,
        [
            *({**neutral_status_mail(item, CLAIM_B_PAID), "date": day} for item, day in MALFORMED_MAIL_DATES.items()),
            {**neutral_status_mail("other", CLAIM_B_PAID), "date": "2026-09-31", "from": "news@elsewhere.example"},
        ],
    )
    ok(home, "run", "--today", "2026-12-12")
    assert events(home, "paid") == []
    assert flagged_status_reasons(home) == {
        item: f"status mail has no readable date ({day})" for item, day in MALFORMED_MAIL_DATES.items()
    }
    rows = len(ledger(home))
    ok(home, "run", "--today", "2026-12-12")
    assert len(ledger(home)) == rows
    decline_all_and_see_them_cleared(home, ids)


def packaged_claims(home: Path, count: int) -> list[tuple[str, str, str]]:
    days = [f"2026-{month:02d}-{day:02d}" for month in range(1, 9) for day in (4, 11, 18, 25)][:count]
    amounts = [f"{101 + index * 7}.{(index * 37 + 11) % 100:02d}" for index in range(count)]
    with (home / "charges" / "card.csv").open("a", encoding="utf-8") as handle:
        handle.writelines(
            f"{day},{amount},BRIGHT SMILE DENT,1111,r{index}\n"
            for index, (day, amount) in enumerate(zip(days, amounts, strict=True))
        )
    write_messages(
        home,
        [
            {
                "id": f"e{index}",
                "date": "2026-11-02",
                "from": "eob@insurer.example.com",
                "subject": "Your Explanation of Benefits is ready",
                "body": f"Provider: Bright Smile Dental\nDate of service: {day}\nPatient responsibility: ${amount}\n",
            }
            for index, (day, amount) in enumerate(zip(days, amounts, strict=True))
        ],
    )
    ok(home, "run", "--today", TODAY)
    drafts = {
        (f"{float(str(draft['amount'])):.2f}", str(draft["date_of_service"])): str(draft["draft_id"])
        for draft in pending(home)
    }
    for draft_id in drafts.values():
        ok(home, "approve", draft_id)
    ok(home, "run", "--today", TODAY)
    claims = [(drafts[(amount, day)], amount, day) for day, amount in zip(days, amounts, strict=True)]
    assert {str(row["draft_id"]) for row in events(home, "packaged")} >= {draft_id for draft_id, _, _ in claims}
    return claims


WORD_LIKE_NAMES = ("May", "Will", "April", "June", "Mark", "Grace", "Rose", "Art", "Bill", "Faith", "Hope", "Dawn")
PROVIDER_FRAGMENT_NAMES = ("Mary", "Al", "Tal", "Ima", "Den")
SURNAMES = ("Chen", "Example", "Park", "Okafor", "Lindqvist")
ROLE_GAPS = (", ", "; ", " - ", " (", " \u2013 ", " \u2014 ", ": ", " ", "\t")
LABELS = ("Patient", "Patient Name", "Member name", "Dependent", "Claimant")
LABEL_SEPARATORS = (": ", " - ", " \u2013 ")
CLAIM_FOR = ("claim for", "claim for:", "claim filed for", "reimbursement for", "claim submitted for", "expense for")
NO_PERSON_SERVICES = (
    "orthodontia",
    "acupuncture",
    "urgent care",
    "physical therapy",
    "prescription glasses",
    "copays",
    "reimbursement",
    "processing",
    "eye exam",
    "the visit",
)
NO_PERSON_TAILS = (
    "\nQuestions? Contact Member Relations.",
    "\nQuestions? Call Patient Financial Services.",
    "\nThank you, Patient Advocate team",
    "\nPatient Pay: see your portal",
    "\nMember Owes: see your portal",
    "\nMember Services is open weekdays.",
    "\nYour Dependent Care FSA is not affected.",
)
OUR_NAMES = ("Alex Sample", "alex sample", "ALEX SAMPLE", "Alex", "A. Sample", "aLeX sAmPlE")
STATUS_PHRASES = (("was reimbursed", "paid"), ("was approved", "paid"), ("has been paid", "paid"))


def word_like_person(rng: random.Random) -> str:
    first = rng.choice((*WORD_LIKE_NAMES, *WORD_LIKE_NAMES, *PROVIDER_FRAGMENT_NAMES))
    return any_case(rng, rng.choice((first, f"{first} {rng.choice(SURNAMES)}")))


def named_mail(rng: random.Random, name: str, claim: tuple[str, str, str], phrase: str, ours: bool) -> str:
    _, amount, day = claim
    form = rng.choice(("claim-for", "role", "label", "possessive"))
    if form == "claim-for":
        return f"Your {any_case(rng, rng.choice(CLAIM_FOR))} {name} of ${amount} for the visit on {day} {phrase}.\n"
    if form == "role":
        gap = rng.choice(ROLE_GAPS)
        close = ")" if "(" in gap else "," if gap == ", " else ""
        role = any_case(rng, rng.choice(("your dependent", "your spouse", "your child", "patient", "member")))
        return f"The claim of ${amount} for {role}{gap}{name}{close} for the visit on {day} {phrase}.\n"
    if form == "label" or ours:
        label = any_case(rng, rng.choice(LABELS))
        return (
            f"{label}{rng.choice(LABEL_SEPARATORS)}{name}\nYour claim of ${amount} for the visit on {day} {phrase}.\n"
        )
    possessive = rng.choice(("'s", "\u2019s", "'S"))
    return f"{name}{possessive} {any_case(rng, 'claim')} of ${amount} for the visit on {day} {phrase}.\n"


def no_person_mail(rng: random.Random, claim: tuple[str, str, str], phrase: str) -> str:
    _, amount, day = claim
    if rng.choice((True, False)):
        service = any_case(rng, rng.choice(NO_PERSON_SERVICES))
        return f"Your claim for {service} of ${amount} for the visit on {day} {phrase}.\n"
    return f"Your claim of ${amount} for the visit on {day} {phrase}.{rng.choice(NO_PERSON_TAILS)}\n"


def judge_repros(claims: list[tuple[str, str, str]]) -> list[tuple[str, str | None]]:
    a = [f"${amount}" for _, amount, _ in claims]
    d = [day for _, _, day in claims]
    return [
        (f"Your claim for May Chen of {a[0]} for the visit on {d[0]} was reimbursed.", None),
        (f"The claim of {a[0]} for your dependent Will Example (visit on {d[0]}) was approved.", None),
        (f"Your claim for June Park of {a[0]} for the visit on {d[0]} was reimbursed.", None),
        (f"The claim of {a[0]} for your dependent Grace Example for the visit on {d[0]} was reimbursed.", None),
        (f"The claim of {a[0]} for your child, May, for the visit on {d[0]} was reimbursed.", None),
        (f"Your claim for Mary of {a[0]} for the visit on {d[0]} was reimbursed.", None),
        (f"Dependent: Al\nYour claim of {a[0]} for the visit on {d[0]} was reimbursed.", None),
        (f"Your claim for Mary Elm of {a[0]} for the visit on {d[0]} was reimbursed.", None),
        (f"The claim of {a[0]} for your dependent; Jordan Example for the visit on {d[0]} was reimbursed.", None),
        (f"The claim of {a[0]} for your dependent - Jordan Example for the visit on {d[0]} was reimbursed.", None),
        (f"The claim of {a[0]} for your dependent (Jordan Example) for the visit on {d[0]} was reimbursed.", None),
        (f"Patient Name \u2013 Jordan Example\nYour claim of {a[0]} for the visit on {d[0]} was reimbursed.", None),
        (f"Your claim for: Jordan Example of {a[0]} for the visit on {d[0]} was reimbursed.", None),
        (f"Member Name - al\nYour claim of {a[0]} for the visit on {d[0]} was reimbursed.", None),
        (f"Your claim for acupuncture of {a[1]} for the visit on {d[1]} was reimbursed.", "paid"),
        (f"Your claim for orthodontia of {a[2]} for the visit on {d[2]} was reimbursed.", "paid"),
        (f"Your claim of {a[3]} for the visit on {d[3]} was reimbursed.\nQuestions? Contact Member Relations.", "paid"),
        (f"Your claim of {a[4]} for the visit on {d[4]} was reimbursed.\n{NO_PERSON_TAILS[1].strip()}", "paid"),
        (f"Your claim submitted for processing of {a[5]} for the visit on {d[5]} was received.", "submitted"),
        (f"Your claim for urgent care of {a[6]} for the visit on {d[6]} was reimbursed.", "paid"),
        (f"Your claim of {a[7]} for the visit on {d[7]} was reimbursed. Patient Advocate team", "paid"),
        (f"Your claim for Alex Sample of {a[8]} for the visit on {d[8]} was reimbursed.", "paid"),
        (f"Patient Name - SAMPLE, ALEX\nYour claim of {a[9]} for the visit on {d[9]} was reimbursed.", "paid"),
        (f"alex sample's claim of {a[10]} for the visit on {d[10]} was reimbursed.", "paid"),
    ]


RANDOMIZED_CASES = 48
REPRO_CLAIMS = 11


def test_fr6_status_mail_moves_a_claim_only_when_every_person_it_names_is_our_participant(tmp_path: Path) -> None:
    rng = random.Random(6061)
    kinds = [rng.choice(("other", "other", "none", "ours")) for _ in range(RANDOMIZED_CASES)]
    home = build_home(tmp_path / "home")
    claims = packaged_claims(home, REPRO_CLAIMS + sum(kind != "other" for kind in kinds))
    cases = judge_repros(claims)
    spare = iter(claims[REPRO_CLAIMS:])
    for kind in kinds:
        phrase, status = rng.choice(STATUS_PHRASES)
        if kind == "other":
            cases.append((named_mail(rng, word_like_person(rng), rng.choice(claims), phrase, False), None))
        elif kind == "none":
            cases.append((no_person_mail(rng, next(spare), phrase), status))
        else:
            cases.append((named_mail(rng, rng.choice(OUR_NAMES), next(spare), phrase, True), status))
    ids = [f"r{index}" for index in range(len(cases))]
    write_any(home, [neutral_status_mail(item, body) for item, (body, _) in zip(ids, cases, strict=True)])
    ok(home, "run", "--today", "2026-12-12")
    by_amount = {f"${amount}": draft_id for draft_id, amount, _ in claims}
    reason = "status mail names someone other than the profile's participant"
    seen: dict[str, tuple[list[tuple[str, str]], str | None]] = {}
    wanted: dict[str, tuple[list[tuple[str, str]], str | None]] = {}
    flagged = flagged_status_reasons(home)
    for item, (body, status) in zip(ids, cases, strict=True):
        seen[item] = (moves_of(home, item), flagged.get(item))
        if status is None:
            wanted[item] = ([], reason)
        else:
            amount = next(token for token in by_amount if token in body)
            wanted[item] = ([(status, by_amount[amount])], None)
    wrong = {item: (cases[ids.index(item)][0], seen[item], wanted[item]) for item in ids if seen[item] != wanted[item]}
    assert wrong == {}
    decline_all_and_see_them_cleared(
        home, [item for item, (_, status) in zip(ids, cases, strict=True) if status is None]
    )
