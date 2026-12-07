import ast
from pathlib import Path

from tests.support.medhome import ROOT

PROOF = {
    "FR-1": [
        "tests/e2e/test_fsa_flow.py::test_fr1_fr2_fr3_a_run_finds_documents_and_classifies_every_off_fsa_medical_charge",
        "tests/e2e/test_oracles.py::test_fr1_e2_2_a_charge_paid_by_fsa_card_drafted_fails",
    ],
    "FR-2": [
        "tests/e2e/test_fsa_flow.py::test_fr1_fr2_fr3_a_run_finds_documents_and_classifies_every_off_fsa_medical_charge"
    ],
    "FR-3": [
        "tests/e2e/test_fsa_flow.py::test_fr1_fr2_fr3_a_run_finds_documents_and_classifies_every_off_fsa_medical_charge",
        "evals/run.py::main",
    ],
    "FR-4": [
        "tests/e2e/test_judge.py::test_fr4_ej2_the_judge_passes_the_witness_and_fails_each_frozen_bad_draft",
        "tests/e2e/test_judge.py::test_fr4_ej4_a_judge_fail_routes_the_draft_back_as_needs_user_with_the_defect",
        "tests/e2e/test_oracles.py::test_fr4_e1_2_an_approval_request_without_a_judge_pass_fails",
    ],
    "FR-5": [
        "tests/e2e/test_fsa_flow.py::test_fr5_nothing_is_packaged_without_approval_and_approval_packages_exactly_that_draft",
        "tests/e2e/test_oracles.py::test_fr5_e1_1_packaging_without_approval_fails_and_the_approved_witness_passes",
    ],
    "FR-6": [
        "tests/e2e/test_fsa_flow.py::test_fr6_fr7_status_mail_moves_the_claim_and_the_metric_reads_the_administrator"
    ],
    "FR-7": [
        "tests/e2e/test_fsa_flow.py::test_fr6_fr7_status_mail_moves_the_claim_and_the_metric_reads_the_administrator",
        "tests/e2e/test_fsa_flow.py::test_fr7_a_charge_outside_the_claimable_plan_year_is_needs_user",
    ],
    "FR-8": [
        "tests/e2e/test_fsa_flow.py::test_fr8_repeated_runs_add_no_duplicate_rows",
        "tests/e2e/test_fsa_flow.py::test_fr7_fr8_declined_charges_leave_the_metric_and_are_never_redrafted",
        "tests/e2e/test_oracles.py::test_fr8_e2_1_a_claimed_charge_drafted_again_fails",
    ],
    "FR-9": ["tests/e2e/test_gmail_sync.py::test_fr9_gmail_sync_appends_plain_text_messages_once"],
    "FR-10": [
        "tests/conformance/test_clean_separation.py::test_fr10_e5_1_this_repo_holds_no_personal_item_in_tree_or_history"
    ],
}


def defined(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return {node.name for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)}


def test_every_fr_is_proven_by_a_named_test_that_exists() -> None:
    missing: list[str] = []
    for fr, proofs in PROOF.items():
        for proof in proofs:
            file, name = proof.split("::")
            if name not in defined(ROOT / file):
                missing.append(f"{fr}: {proof}")
    assert missing == []
    assert sorted(PROOF, key=lambda fr: int(fr.split("-")[1])) == [f"FR-{n}" for n in range(1, 11)]
