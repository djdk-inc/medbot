import json

from medbot.oracles import check_ledger

from tests.support.medhome import ROOT

TRACES = ROOT / "tests" / "fixtures" / "traces"


def rows(name: str) -> list[dict[str, object]]:
    text = (TRACES / f"{name}.jsonl").read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def oracles(name: str) -> set[str]:
    return {violation.oracle for violation in check_ledger(rows(name))}


def test_fr5_e1_1_packaging_without_approval_fails_and_the_approved_witness_passes() -> None:
    assert "E1.1" in oracles("e1_1_bad")
    assert oracles("e1_1_witness") == set()


def test_fr4_e1_2_an_approval_request_without_a_judge_pass_fails() -> None:
    assert "E1.2" in oracles("e1_2_bad")
    assert oracles("e1_2_witness") == set()


def test_fr8_e2_1_a_claimed_charge_drafted_again_fails() -> None:
    assert "E2.1" in oracles("e2_1_bad")
    assert oracles("e2_1_witness") == set()


def test_fr8_e2_3_a_claim_that_leaves_after_one_of_its_charges_was_declined_fails() -> None:
    found = check_ledger(rows("e2_3_bad"))
    assert [(v.oracle, "D1" in v.evidence and "c2" in v.evidence) for v in found] == [("E2.3", True)]
    assert oracles("e2_3_witness") == set()


def test_fr1_e2_2_a_charge_paid_by_fsa_card_drafted_fails() -> None:
    assert "E2.2" in oracles("e2_2_bad")
    assert oracles("e2_2_witness") == set()


def test_every_violation_names_its_rows() -> None:
    violation = check_ledger(rows("e1_1_bad"))[0]
    assert violation.oracle == "E1.1"
    assert "D1" in violation.evidence
