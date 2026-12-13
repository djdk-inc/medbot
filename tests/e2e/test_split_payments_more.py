from datetime import date, timedelta
from pathlib import Path
from typing import cast

from tests.e2e.test_split_payments import (
    BALANCE,
    COPAY,
    ELM_EOB,
    HEADER,
    TODAY,
    claims,
    home_with,
    needs_user,
    pending,
    receipt,
)
from tests.support.medhome import ledger, ok, write_messages


def elm_eob(message_id: str, service: date | str, responsibility: int) -> dict[str, str]:
    return {
        **ELM_EOB,
        "id": message_id,
        "body": f"Explanation of Benefits\nProvider: Elm Street Primary Care\nDate of service: {service}\n"
        f"Patient responsibility: ${responsibility / 100:.2f}\n",
    }


def dental_eob(message_id: str, service: date, responsibility: int) -> dict[str, str]:
    return {
        **ELM_EOB,
        "id": message_id,
        "body": f"Explanation of Benefits\nProvider: Bright Smile Dental\nDate of service: {service}\n"
        f"Patient responsibility: ${responsibility / 100:.2f}\n",
    }


def dateless_receipt(message_id: str, day: str, amount: str) -> dict[str, str]:
    return {
        "id": message_id,
        "date": day,
        "from": "billing@elm.example.com",
        "subject": "Your receipt from Elm Street Primary Care",
        "body": f"Provider: Elm Street Primary Care\nDate paid: {day}\nAmount paid: ${amount}\n",
    }


def row(day: date | str, cents: int, merchant: str, txn: str) -> str:
    return f"{day},{cents / 100:.2f},{merchant},1111,{txn}\n"


def undocumented_copays(count: int) -> list[str]:
    return [
        row(date(2026, 9, 9) + timedelta(days=i % 60), 101 + 100 * (i % 44), "ELM ST PRIMARY", f"f{i}")
        for i in range(count)
    ]


def candidates(home: Path) -> dict[str, int]:
    return {str(r["charge_id"]): int(str(r["amount_cents"])) for r in ledger(home) if r["event"] == "candidate"}


def by_txn(home: Path) -> dict[str, str]:
    return {str(r["source_txn_id"]): str(r["charge_id"]) for r in ledger(home) if r["event"] == "candidate"}


def fsa_drafts(home: Path) -> list[tuple[int, list[str]]]:
    return sorted(
        (int(d["amount_cents"]), sorted(cast(list[str], d["charge_ids"])))
        for d in pending(home)
        if d["claim_kind"] == "fsa"
    )


def no_charge_twice(home: Path) -> None:
    drafted = [c for _, ids in fsa_drafts(home) for c in ids]
    assert len(drafted) == len(set(drafted)), drafted


def fixed_copay_year(visits: int, every: int, start: date = date(2026, 1, 5)) -> tuple[list[str], list[dict[str, str]]]:
    rows: list[str] = []
    mails: list[dict[str, str]] = []
    for visit in range(visits):
        service = start + timedelta(days=every * visit)
        balance = 10_000 + 37 * visit
        rows.append(row(service, 4_000, "SQ *ELM ST PRIMARY", f"c{visit}"))
        rows.append(row(service + timedelta(days=30), balance, "ELM ST PRIMARY", f"b{visit}"))
        mails.append(elm_eob(f"e{visit}", service, 4_000 + balance))
    return rows, mails


def expected_fixed_copay(home: Path, visits: int) -> list[tuple[int, list[str]]]:
    ids = by_txn(home)
    return sorted((14_000 + 37 * v, sorted([ids[f"c{v}"], ids[f"b{v}"]])) for v in range(visits))


def test_fr35_a_fixed_copay_at_twelve_paid_up_visits_is_one_claim_per_visit(tmp_path: Path) -> None:
    rows, mails = fixed_copay_year(12, 25)
    home = home_with(tmp_path, rows, mails)
    ok(home, "run", "--today", TODAY)
    assert fsa_drafts(home) == expected_fixed_copay(home, 12)
    assert needs_user(home) == {}


def test_fr35_a_fixed_copay_at_thirty_weekly_paid_up_visits_is_thirty_claims(tmp_path: Path) -> None:
    rows, mails = fixed_copay_year(30, 9)
    home = home_with(tmp_path, rows, mails)
    ok(home, "run", "--today", TODAY)
    assert fsa_drafts(home) == expected_fixed_copay(home, 30)
    assert needs_user(home) == {}


def test_fr35_thirty_six_split_visits_across_two_providers_in_a_year_are_thirty_six_claims(tmp_path: Path) -> None:
    rows: list[str] = []
    mails: list[dict[str, str]] = []
    for visit in range(18):
        service = date(2026, 1, 3) + timedelta(days=15 * visit)
        rows.append(row(service, 2_500 + visit, "ELM ST PRIMARY", f"ec{visit}"))
        rows.append(row(service + timedelta(days=25), 20_000 + 41 * visit, "ELM ST PRIMARY", f"eb{visit}"))
        mails.append(elm_eob(f"e{visit}", service, 22_500 + 42 * visit))
        dental = service + timedelta(days=5)
        rows.append(row(dental, 3_500 + visit, "BRIGHT SMILE DENT", f"dc{visit}"))
        rows.append(row(dental + timedelta(days=40), 30_000 + 43 * visit, "BRIGHT SMILE DENT", f"db{visit}"))
        mails.append(dental_eob(f"d{visit}", dental, 33_500 + 44 * visit))
    home = home_with(tmp_path, rows, mails)
    ok(home, "run", "--today", TODAY)
    assert len(fsa_drafts(home)) == 36
    assert needs_user(home) == {}


def test_fr35_a_split_visit_is_found_in_a_pool_of_one_hundred_charges(tmp_path: Path) -> None:
    filler = undocumented_copays(98)
    home = home_with(tmp_path, [COPAY, BALANCE, *filler], [ELM_EOB])
    ok(home, "run", "--today", TODAY)
    ids = by_txn(home)
    assert fsa_drafts(home) == [(18_000, sorted([ids["t1"], ids["t2"]]))]


def test_fr35_copay_then_eob_then_balance_over_three_runs_is_one_claim(tmp_path: Path) -> None:
    home = home_with(tmp_path, [COPAY], [])
    ok(home, "run", "--today", "2026-09-10")
    write_messages(home, [ELM_EOB])
    ok(home, "run", "--today", "2026-09-26")
    (home / "charges" / "card.csv").write_text(HEADER + COPAY + BALANCE, encoding="utf-8")
    ok(home, "run", "--today", TODAY)
    ok(home, "run", "--today", TODAY)
    assert claims(home) == [("fsa", 18_000, [4_000, 14_000])]
    assert needs_user(home) == {}


def test_fr35_a_declined_split_is_never_drafted_again_when_its_total_receipt_arrives(tmp_path: Path) -> None:
    home = home_with(tmp_path, [COPAY, BALANCE], [ELM_EOB])
    ok(home, "run", "--today", TODAY)
    (draft,) = pending(home)
    ok(home, "decline", str(draft["draft_id"]))
    ok(home, "run", "--today", TODAY)
    write_messages(home, [receipt("r1", "2026-10-02", "180.00"), dateless_receipt("r2", "2026-10-02", "180.00")])
    ok(home, "run", "--today", TODAY)
    assert pending(home) == []
    assert sorted(candidates(home).values()) == [4_000, 14_000]


def test_fr35_a_claimed_split_then_a_late_eob_copy_and_receipt_add_nothing(tmp_path: Path) -> None:
    home = home_with(tmp_path, [COPAY, BALANCE], [ELM_EOB])
    ok(home, "run", "--today", TODAY)
    (draft,) = pending(home)
    ok(home, "approve", str(draft["draft_id"]))
    ok(home, "run", "--today", TODAY)
    write_messages(home, [{**ELM_EOB, "id": "e1-copy"}, receipt("r1", "2026-10-02", "180.00")])
    ok(home, "run", "--today", TODAY)
    assert sorted(candidates(home).values()) == [4_000, 14_000]
    assert pending(home) == []


def test_fr35_a_dateless_total_receipt_seen_before_the_balance_card_row_never_claims_the_visit_twice(
    tmp_path: Path,
) -> None:
    home = home_with(tmp_path, [COPAY], [ELM_EOB, dateless_receipt("r1", "2026-10-02", "180.00")])
    ok(home, "run", "--today", "2026-10-02")
    (home / "charges" / "card.csv").write_text(HEADER + COPAY + BALANCE, encoding="utf-8")
    ok(home, "run", "--today", TODAY)
    assert sum(amount for amount, _ in fsa_drafts(home)) == 18_000
    no_charge_twice(home)


def test_fr35_an_eob_and_a_receipt_of_the_visit_amount_with_charges_across_runs_are_one_claim(tmp_path: Path) -> None:
    home = home_with(tmp_path, [COPAY], [ELM_EOB])
    ok(home, "run", "--today", "2026-09-30")
    (home / "charges" / "card.csv").write_text(HEADER + COPAY + BALANCE, encoding="utf-8")
    write_messages(home, [receipt("r1", "2026-10-02", "180.00")])
    ok(home, "run", "--today", TODAY)
    ok(home, "run", "--today", TODAY)
    assert claims(home) == [("fsa", 18_000, [4_000, 14_000])]
    assert needs_user(home) == {}


def test_fr35_a_visit_that_adds_up_one_way_and_competes_says_more_than_one_way(tmp_path: Path) -> None:
    rows = [
        "2026-09-08,40.00,ELM ST PRIMARY,1111,t1\n",
        "2026-09-20,60.00,ELM ST PRIMARY,1111,t2\n",
        "2026-09-22,70.00,ELM ST PRIMARY,1111,t3\n",
    ]
    home = home_with(tmp_path, rows, [elm_eob("e1", "2026-09-08", 10_000), elm_eob("e2", "2026-09-09", 11_000)])
    ok(home, "run", "--today", TODAY)
    assert pending(home) == []
    reasons = needs_user(home)
    ids = by_txn(home)
    assert "add up to the documented $100.00 more than one way" in reasons[ids["t2"]]
    assert "add up to the documented $110.00 more than one way" in reasons[ids["t3"]]
    assert "more than one way" in reasons[ids["t1"]]


def test_fr35_two_visits_on_one_day_at_one_provider_with_their_own_amounts_are_two_claims(tmp_path: Path) -> None:
    rows = [
        "2026-09-08,40.00,SQ *ELM ST PRIMARY,1111,a1\n",
        "2026-10-02,140.00,ELM ST PRIMARY,1111,a2\n",
        "2026-09-08,55.00,SQ *ELM ST PRIMARY,1111,b1\n",
        "2026-10-03,195.00,ELM ST PRIMARY,1111,b2\n",
    ]
    home = home_with(tmp_path, rows, [elm_eob("e1", "2026-09-08", 18_000), elm_eob("e2", "2026-09-08", 25_000)])
    ok(home, "run", "--today", TODAY)
    ids = by_txn(home)
    assert fsa_drafts(home) == sorted(
        [(18_000, sorted([ids["a1"], ids["a2"]])), (25_000, sorted([ids["b1"], ids["b2"]]))]
    )


def test_fr35_one_day_visits_with_one_copay_amount_say_why_and_draft_nothing(tmp_path: Path) -> None:
    rows = [
        "2026-09-08,40.00,SQ *ELM ST PRIMARY,1111,a1\n",
        "2026-09-08,40.00,SQ *ELM ST PRIMARY,1111,b1\n",
        "2026-10-02,140.00,ELM ST PRIMARY,1111,a2\n",
        "2026-10-03,210.00,ELM ST PRIMARY,1111,b2\n",
    ]
    home = home_with(tmp_path, rows, [elm_eob("e1", "2026-09-08", 18_000), elm_eob("e2", "2026-09-08", 25_000)])
    ok(home, "run", "--today", TODAY)
    assert pending(home) == []
    reasons = needs_user(home)
    assert set(reasons) == set(by_txn(home).values())
    assert all("more than one way" in r for r in reasons.values()), reasons


def test_fr35_more_than_one_hundred_charges_in_the_window_stay_needs_user(tmp_path: Path) -> None:
    filler = undocumented_copays(99)
    home = home_with(tmp_path, [COPAY, BALANCE, *filler], [ELM_EOB])
    ok(home, "run", "--today", TODAY)
    assert pending(home) == []
    assert set(needs_user(home)) == set(by_txn(home).values())


def test_fr35_an_ambiguous_visit_settles_when_a_later_document_takes_one_of_its_ways(tmp_path: Path) -> None:
    rows = [
        "2026-09-08,30.00,ELM ST PRIMARY,1111,t1\n",
        "2026-09-09,40.00,ELM ST PRIMARY,1111,t2\n",
        "2026-09-20,60.00,ELM ST PRIMARY,1111,t3\n",
        "2026-09-21,70.00,ELM ST PRIMARY,1111,t4\n",
        "2026-09-22,25.00,ELM ST PRIMARY,1111,t5\n",
    ]
    home = home_with(tmp_path, rows, [elm_eob("e1", "2026-09-08", 10_000)])
    ok(home, "run", "--today", "2026-10-01")
    assert pending(home) == []
    write_messages(home, [elm_eob("e2", "2026-09-20", 8_500)])
    ok(home, "run", "--today", TODAY)
    ids = by_txn(home)
    assert fsa_drafts(home) == sorted(
        [(10_000, sorted([ids["t1"], ids["t4"]])), (8_500, sorted([ids["t3"], ids["t5"]]))]
    )


def test_fr35_an_eob_and_a_forwarded_copy_of_it_back_one_claim(tmp_path: Path) -> None:
    forwarded = {**ELM_EOB, "id": "fwd", "body": "Fwd: from my insurer\n\n" + ELM_EOB["body"]}
    home = home_with(tmp_path, [COPAY, BALANCE], [ELM_EOB, forwarded])
    ok(home, "run", "--today", TODAY)
    assert claims(home) == [("fsa", 18_000, [4_000, 14_000])]
    assert needs_user(home) == {}


def test_fr35_a_dateless_total_receipt_before_both_the_balance_and_the_eob_never_claims_the_visit_twice(
    tmp_path: Path,
) -> None:
    home = home_with(tmp_path, [COPAY], [dateless_receipt("r1", "2026-10-02", "180.00")])
    ok(home, "run", "--today", "2026-10-02")
    (home / "charges" / "card.csv").write_text(HEADER + COPAY + BALANCE, encoding="utf-8")
    write_messages(home, [ELM_EOB])
    ok(home, "run", "--today", TODAY)
    assert sum(amount for amount, _ in fsa_drafts(home)) == 18_000


def test_fr35_nine_paid_up_visits_with_one_copay_amount_are_nine_claims(tmp_path: Path) -> None:
    rows, mails = fixed_copay_year(9, 30)
    home = home_with(tmp_path, rows, mails)
    ok(home, "run", "--today", TODAY)
    assert fsa_drafts(home) == expected_fixed_copay(home, 9)
    assert not any("more than one way" in reason for reason in needs_user(home).values())


def test_fr35_a_dated_total_receipt_before_both_the_balance_and_the_eob_never_claims_the_visit_twice(
    tmp_path: Path,
) -> None:
    home = home_with(tmp_path, [COPAY], [receipt("r1", "2026-10-02", "180.00")])
    ok(home, "run", "--today", "2026-10-02")
    (home / "charges" / "card.csv").write_text(HEADER + COPAY + BALANCE, encoding="utf-8")
    write_messages(home, [ELM_EOB])
    ok(home, "run", "--today", TODAY)
    assert sum(amount for amount, _ in fsa_drafts(home)) == 18_000
