import functools
import json
import shutil
import tempfile
from pathlib import Path
from typing import Any, cast

from tests.support.documents import text_pdf
from tests.support.gmailfake import Attachment, Mail, Recorded, serve
from tests.support.medhome import ROOT, last_json, ledger, medbot, ok

TODAY = "2026-12-07"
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

[insurance]
payer = "Example Health Plan"
member_id = "SYN-0000"

[[provider]]
name = "Oak Family Therapy"
category = "mental_health"
aliases = ["OAK FAMILY THER"]
"""


def eob_lines(billed_line: str | None) -> list[str]:
    lines = [
        "Explanation of Benefits",
        "Provider: Oak Family Therapy",
        "Date of service: 2026-09-08",
        "Amount billed: $300.00",
        "Patient responsibility: $120.00",
    ]
    return [*lines, billed_line] if billed_line is not None else lines


def home_for(tmp_path: Path, name: str, charge_amount: str, billed_line: str | None) -> Path:
    home = tmp_path / name
    shutil.copytree(built_home(charge_amount, billed_line), home)
    return home


@functools.cache
def built_home(charge_amount: str, billed_line: str | None) -> Path:
    home = Path(tempfile.mkdtemp()) / "home"
    (home / "charges").mkdir(parents=True)
    (home / "mail").mkdir()
    (home / "secrets").mkdir()
    (home / "profile.toml").write_text(PROFILE, encoding="utf-8")
    (home / "secrets" / "gmail_token").write_text("synthetic-token\n", encoding="utf-8")
    csv = f"date,amount,merchant,card_last4,txn_id\n2026-09-08,{charge_amount},SQ *OAK FAMILY THER,1111,t1\n"
    (home / "charges" / "card.csv").write_text(csv, encoding="utf-8")
    eob = Attachment("eob.pdf", "application/pdf", text_pdf(eob_lines(billed_line)))
    mail = Mail(
        "e1", "2026-09-25", "Plan <eob@plan.example.com>", "Your Explanation of Benefits", "Attached.\n", (eob,)
    )
    with serve(Recorded({"e1": mail})) as base_url:
        ok(home, "gmail-sync", "--base-url", base_url)
    ok(home, "run", "--today", TODAY)
    return home


def unbilled_home(tmp_path: Path) -> Path:
    return home_for(tmp_path, "unbilled", "300.00", "Provider billed insurance: no")


def drafts(home: Path) -> dict[str, dict[str, Any]]:
    by_id = {path.stem: json.loads(path.read_text()) for path in (home / "approvals").glob("*.json")}
    pending = cast(list[dict[str, Any]], last_json(home, "pending", "--json")["pending"])
    return {str(item["draft_id"]): by_id[str(item["draft_id"])] for item in pending}


def kinds_and_amounts(home: Path) -> list[tuple[str, int]]:
    return sorted((str(draft["claim_kind"]), int(draft["amount_cents"])) for draft in drafts(home).values())


def test_fr25_an_unbilled_eob_ends_with_a_judged_insurance_claim_and_a_judged_fsa_claim(tmp_path: Path) -> None:
    home = unbilled_home(tmp_path)
    passed = {str(row["draft_hash"]) for row in ledger(home) if row["event"] == "judge_pass"}
    assert kinds_and_amounts(home) == [("fsa", 12_000), ("insurance", 30_000)]
    assert {str(draft["draft_hash"]) for draft in drafts(home).values()} <= passed


def test_fr25_each_claim_waits_for_its_own_approval(tmp_path: Path) -> None:
    home = unbilled_home(tmp_path)
    by_kind = {str(draft["claim_kind"]): draft_id for draft_id, draft in drafts(home).items()}
    ok(home, "approve", by_kind["insurance"])
    ok(home, "run", "--today", TODAY)
    packaged = [str(row["draft_id"]) for row in ledger(home) if row["event"] == "packaged"]
    assert packaged == [by_kind["insurance"]]
    assert list(drafts(home)) == [by_kind["fsa"]]


def test_fr25_an_eob_showing_the_provider_billed_insurance_yields_only_the_fsa_claim(tmp_path: Path) -> None:
    lines = {"billed": "Provider billed insurance: yes", "silent": None}
    found = {name: kinds_and_amounts(home_for(tmp_path, name, "120.00", line)) for name, line in lines.items()}
    assert found == {name: [("fsa", 12_000)] for name in lines}


def submitted_home(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    home = unbilled_home(tmp_path)
    by_kind = {str(draft["claim_kind"]): draft_id for draft_id, draft in drafts(home).items()}
    for draft_id in by_kind.values():
        ok(home, "approve", draft_id)
    ok(home, "run", "--today", TODAY)
    return home, by_kind


def test_fr25_each_claim_goes_through_its_own_payers_adapter_on_the_recorded_backend(tmp_path: Path) -> None:
    home, by_kind = submitted_home(tmp_path)
    recorded = tmp_path / "recorded"
    for draft_id in by_kind.values():
        ok(home, "submit", draft_id, "--recorded", str(recorded))
    files = {path.parent.name: json.loads(path.read_text()) for path in recorded.rglob("*.json")}
    by_draft = {str(claim["draft_id"]): (adapter, claim["amount"]) for adapter, claim in files.items()}
    assert len(files) == 2
    assert by_draft == {
        by_kind["insurance"]: (by_draft[by_kind["insurance"]][0], 300.0),
        by_kind["fsa"]: (by_draft[by_kind["fsa"]][0], 120.0),
    }


def test_fr25_submitting_a_claim_twice_files_it_once(tmp_path: Path) -> None:
    home, by_kind = submitted_home(tmp_path)
    recorded = tmp_path / "recorded"
    for _ in range(2):
        ok(home, "submit", by_kind["fsa"], "--recorded", str(recorded))
    filed = [str(row["draft_id"]) for row in ledger(home) if row["event"] == "filed"]
    assert (filed, len(list(recorded.rglob("*.json")))) == ([by_kind["fsa"]], 1)


def test_fr25_a_live_submit_is_the_users_step_and_files_nothing(tmp_path: Path) -> None:
    home, by_kind = submitted_home(tmp_path)
    codes = [medbot(home, "submit", draft_id).returncode for draft_id in by_kind.values()]
    assert (codes, [row for row in ledger(home) if row["event"] == "filed"]) == ([1, 1], [])


def test_fr25_a_claim_not_yet_approved_is_never_submitted(tmp_path: Path) -> None:
    home = unbilled_home(tmp_path)
    recorded = tmp_path / "recorded"
    codes = [medbot(home, "submit", draft_id, "--recorded", str(recorded)).returncode for draft_id in drafts(home)]
    assert (codes, list(recorded.rglob("*.json"))) == ([1, 1], [])


def test_fr25_a_package_changed_since_approval_is_never_filed_until_restored(tmp_path: Path) -> None:
    home, by_kind = submitted_home(tmp_path)
    recorded = tmp_path / "recorded"
    changes = {"fsa": {"amount": 130.0}, "insurance": {"provider": "Other Clinic"}}
    originals: dict[str, str] = {}
    for kind, change in changes.items():
        path = home / "outbox" / by_kind[kind] / "claim.json"
        originals[kind] = path.read_text(encoding="utf-8")
        path.write_text(json.dumps({**json.loads(originals[kind]), **change}), encoding="utf-8")
    for kind in changes:
        result = medbot(home, "submit", by_kind[kind], "--recorded", str(recorded))
        lines = result.stderr.strip().splitlines()
        assert (result.returncode, len(lines)) == (1, 1), result.stderr + result.stdout
        assert lines[0].startswith(f"medbot: {by_kind[kind]} changed since approval"), lines
    assert ([row for row in ledger(home) if row["event"] == "filed"], list(recorded.rglob("*.json"))) == ([], [])
    for kind, text in originals.items():
        (home / "outbox" / by_kind[kind] / "claim.json").write_text(text, encoding="utf-8")
        ok(home, "submit", by_kind[kind], "--recorded", str(recorded))
    filed = sorted(str(row["draft_id"]) for row in ledger(home) if row["event"] == "filed")
    assert (filed, len(list(recorded.rglob("*.json")))) == (sorted(by_kind.values()), 2)


def test_fr25_a_package_with_a_duplicate_key_or_a_deleted_claim_is_refused_and_a_filed_one_may_leave(
    tmp_path: Path,
) -> None:
    home, by_kind = submitted_home(tmp_path)
    recorded = tmp_path / "recorded"
    paths = {kind: home / "outbox" / draft_id / "claim.json" for kind, draft_id in by_kind.items()}
    originals = {kind: path.read_text(encoding="utf-8") for kind, path in paths.items()}
    paths["fsa"].write_text(originals["fsa"].replace("{\n", '{\n  "amount": 999.99,\n', 1), encoding="utf-8")
    paths["insurance"].unlink()
    for kind in by_kind:
        result = medbot(home, "submit", by_kind[kind], "--recorded", str(recorded))
        lines = result.stderr.strip().splitlines()
        assert (result.returncode, len(lines)) == (1, 1), result.stderr + result.stdout
        assert lines[0].startswith(f"medbot: {by_kind[kind]} changed since approval"), lines
        assert lines[0].endswith("nothing was filed"), lines
    assert ([row for row in ledger(home) if row["event"] == "filed"], list(recorded.rglob("*.json"))) == ([], [])
    assert medbot(home, "check", "--json").returncode == 1
    for kind, text in originals.items():
        paths[kind].write_text(text, encoding="utf-8")
        ok(home, "submit", by_kind[kind], "--recorded", str(recorded))
    shutil.rmtree(paths["fsa"].parent)
    assert last_json(home, "check", "--json") == {"violations": []}


TRACES = ROOT / "tests" / "fixtures" / "traces"


def check(tmp_path: Path, trace: str) -> tuple[int, set[str]]:
    home = tmp_path / trace
    home.mkdir()
    (home / "profile.toml").write_text(PROFILE, encoding="utf-8")
    shutil.copyfile(TRACES / f"{trace}.jsonl", home / "ledger.jsonl")
    result = medbot(home, "check", "--json")
    payload = json.loads(result.stdout.strip().splitlines()[-1])
    return result.returncode, {str(v["oracle"]) for v in payload["violations"]}


def test_fr25_e2_1_a_charge_on_two_claims_of_the_same_kind_fails_the_check(tmp_path: Path) -> None:
    traces = ["e2_1_two_fsa_claims_bad", "e2_1_two_insurance_claims_bad", "e2_1_filed_then_submitted_fsa_bad"]
    found = {trace: check(tmp_path, trace) for trace in traces}
    assert found == {trace: (1, {"E2.1"}) for trace in traces}


def test_fr25_e2_1_a_charge_on_one_insurance_claim_and_one_fsa_claim_passes_the_check(tmp_path: Path) -> None:
    assert check(tmp_path, "e2_1_insurance_and_fsa_witness") == (0, set())


def test_fr25_an_approved_insurance_claim_is_reported_for_the_insurance_payer(tmp_path: Path) -> None:
    home = unbilled_home(tmp_path)
    by_kind = {str(draft["claim_kind"]): draft_id for draft_id, draft in drafts(home).items()}
    ok(home, "approve", by_kind["insurance"])
    ok(home, "run", "--today", TODAY)
    report = (home / "reports" / "latest.md").read_text(encoding="utf-8")
    line = next(line for line in report.splitlines() if by_kind["insurance"] in line)
    assert ("Example Health Plan" in line, "Example FSA Co" in line) == (True, False)


def test_fr25_declining_the_insurance_claim_leaves_the_fsa_claim_open(tmp_path: Path) -> None:
    home = unbilled_home(tmp_path)
    by_kind = {str(draft["claim_kind"]): draft_id for draft_id, draft in drafts(home).items()}
    ok(home, "decline", by_kind["insurance"])
    ok(home, "approve", by_kind["fsa"])
    ok(home, "run", "--today", TODAY)
    declined = [row for row in ledger(home) if row["event"] == "declined"]
    packaged = [str(row["draft_id"]) for row in ledger(home) if row["event"] == "packaged"]
    assert (declined, packaged) == ([], [by_kind["fsa"]])


def test_fr25_declining_the_fsa_claim_declines_the_charge(tmp_path: Path) -> None:
    home = unbilled_home(tmp_path)
    by_kind = {str(draft["claim_kind"]): draft_id for draft_id, draft in drafts(home).items()}
    ok(home, "decline", by_kind["fsa"])
    charge = str(drafts_charge(home))
    assert [str(row["charge_id"]) for row in ledger(home) if row["event"] == "declined"] == [charge]


def drafts_charge(home: Path) -> object:
    return next(row["charge_id"] for row in ledger(home) if row["event"] == "candidate")


def test_fr25_declining_the_fsa_claim_rejects_the_charges_other_drafts(tmp_path: Path) -> None:
    home = unbilled_home(tmp_path)
    by_kind = {str(draft["claim_kind"]): draft_id for draft_id, draft in drafts(home).items()}
    ok(home, "decline", by_kind["fsa"])
    refused = medbot(home, "approve", by_kind["insurance"]).returncode
    assert (list(drafts(home)), refused) == ([], 1)


def packaged_pair(tmp_path: Path) -> tuple[Path, dict[str, str], str]:
    home = unbilled_home(tmp_path)
    by_kind = {str(draft["claim_kind"]): draft_id for draft_id, draft in drafts(home).items()}
    for draft_id in by_kind.values():
        ok(home, "approve", draft_id)
    ok(home, "run", "--today", TODAY)
    return home, by_kind, str(drafts_charge(home))


def one_line(home: Path, *args: str) -> str:
    before = ledger(home)
    result = medbot(home, *args)
    lines = result.stderr.strip().splitlines()
    assert (result.returncode, len(lines), "Traceback" in result.stderr) == (1, 1, False), result.stderr
    assert ledger(home) == before
    return lines[0]


def clean_check(home: Path) -> None:
    assert last_json(home, "check", "--json") == {"violations": []}


def test_fr8_declining_a_charge_rejects_its_packaged_insurance_and_fsa_claims(tmp_path: Path) -> None:
    home, by_kind, charge = packaged_pair(tmp_path)
    lines = ok(home, "decline", charge).splitlines()
    assert (lines[0], sorted(lines[1:])) == (f"declined {charge}", sorted(f"rejected {d}" for d in by_kind.values()))
    for draft_id in by_kind.values():
        line = one_line(home, "submit", draft_id, "--recorded", str(tmp_path / "recorded"))
        assert line == f"medbot: {draft_id} was rejected: you declined charge {charge}; nothing was filed"
    ok(home, "run", "--today", TODAY)
    clean_check(home)


def test_fr8_rejecting_the_fsa_draft_rejects_the_charges_approved_insurance_claim(tmp_path: Path) -> None:
    home = unbilled_home(tmp_path)
    by_kind = {str(draft["claim_kind"]): draft_id for draft_id, draft in drafts(home).items()}
    ok(home, "approve", by_kind["insurance"])
    assert ok(home, "decline", by_kind["fsa"]) == f"declined {by_kind['fsa']}\nrejected {by_kind['insurance']}\n"
    ok(home, "run", "--today", TODAY)
    assert [row for row in ledger(home) if row["event"] == "packaged"] == []
    line = one_line(home, "submit", by_kind["insurance"], "--recorded", str(tmp_path / "recorded"))
    charge = str(drafts_charge(home))
    assert line == f"medbot: {by_kind['insurance']} was rejected: you declined charge {charge}; nothing was filed"
    clean_check(home)


def test_fr8_once_the_insurance_claim_has_left_the_charge_cannot_be_declined_and_the_fsa_claim_still_files(
    tmp_path: Path,
) -> None:
    home, by_kind, charge = packaged_pair(tmp_path)
    ok(home, "submit", by_kind["insurance"], "--recorded", str(tmp_path / "recorded"))
    line = one_line(home, "decline", charge)
    expected = (
        f"medbot: {charge} is on claim {by_kind['insurance']}, already filed; a claim that has left cannot be declined"
    )
    assert line == expected
    assert one_line(home, "decline", by_kind["fsa"]) == f"medbot: no approval request open for {by_kind['fsa']}"
    ok(home, "submit", by_kind["fsa"], "--recorded", str(tmp_path / "recorded"))
    clean_check(home)


def test_fr8_rejecting_the_fsa_draft_after_the_insurance_claim_filed_declines_the_charge_and_check_stays_clean(
    tmp_path: Path,
) -> None:
    home = unbilled_home(tmp_path)
    by_kind = {str(draft["claim_kind"]): draft_id for draft_id, draft in drafts(home).items()}
    ok(home, "approve", by_kind["insurance"])
    ok(home, "run", "--today", TODAY)
    ok(home, "submit", by_kind["insurance"], "--recorded", str(tmp_path / "recorded"))
    assert ok(home, "decline", by_kind["fsa"]) == f"declined {by_kind['fsa']}\n"
    ok(home, "run", "--today", TODAY)
    clean_check(home)
