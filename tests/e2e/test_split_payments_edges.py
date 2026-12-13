import time
from datetime import date, timedelta
from pathlib import Path

from tests.e2e.test_split_payments import BALANCE, COPAY, ELM_EOB, HEADER, TODAY, home_with, needs_user, ok, pending
from tests.e2e.test_split_payments_more import by_txn, dateless_receipt, elm_eob, fsa_drafts, no_charge_twice, row
from tests.support.medhome import ledger, write_messages

ELM = "ELM ST PRIMARY"


def drafted_txns(home: Path) -> list[tuple[int, list[str]]]:
    txn = {charge: name for name, charge in by_txn(home).items()}
    return sorted((amount, sorted(txn[c] for c in ids)) for amount, ids in fsa_drafts(home))


def reasons_by_txn(home: Path) -> dict[str, str]:
    txn = {charge: name for name, charge in by_txn(home).items()}
    return {txn.get(charge, charge): reason for charge, reason in needs_user(home).items()}


def timed_run(home: Path, today: str = TODAY) -> float:
    start = time.monotonic()
    ok(home, "run", "--today", today)
    return time.monotonic() - start


def copay_and_fee_series(visits: int, every: int) -> tuple[list[str], list[dict[str, str]]]:
    rows: list[str] = []
    mails: list[dict[str, str]] = []
    for visit in range(visits):
        service = date(2026, 1, 2) + timedelta(days=every * visit)
        balance = 10_000 + 37 * visit
        rows.append(row(service, 4_000, f"SQ *{ELM}", f"c{visit}"))
        rows.append(row(service, 2_500, ELM, f"f{visit}"))
        rows.append(row(service + timedelta(days=30), balance, ELM, f"b{visit}"))
        mails.append(elm_eob(f"e{visit}", service, 6_500 + balance))
    return rows, mails


def fixed_copay_series(
    visits: int, every: int, extra_after: int | None = None
) -> tuple[list[str], list[dict[str, str]]]:
    rows: list[str] = []
    mails: list[dict[str, str]] = []
    for visit in range(visits):
        service = date(2026, 1, 2) + timedelta(days=every * visit)
        balance = 10_000 + 37 * visit
        rows.append(row(service, 4_000, f"SQ *{ELM}", f"c{visit}"))
        rows.append(row(service + timedelta(days=30), balance, ELM, f"b{visit}"))
        mails.append(elm_eob(f"e{visit}", service, 4_000 + balance))
        if visit == extra_after:
            rows.append(row(service + timedelta(days=2), 4_000, ELM, f"x{visit}"))
    return rows, mails


def test_fr35_two_visits_whose_only_way_is_the_same_charges_draft_nothing_and_say_why(tmp_path: Path) -> None:
    rows = [row("2026-09-10", 4_000, f"SQ *{ELM}", "t1"), row("2026-10-02", 14_000, ELM, "t2")]
    home = home_with(tmp_path, rows, [elm_eob("e1", "2026-09-08", 18_000), elm_eob("e2", "2026-09-10", 18_000)])
    ok(home, "run", "--today", TODAY)
    assert pending(home) == []
    reasons = reasons_by_txn(home)
    assert sorted(reasons) == ["t1", "t2"]
    assert all("more than one way" in reason for reason in reasons.values()), reasons


def test_fr35_a_visit_in_every_best_pairing_is_drafted_when_same_amount_visits_share_its_charges(
    tmp_path: Path,
) -> None:
    rows = [
        row("2026-02-10", 14_000, ELM, "t5"),
        row("2026-02-14", 14_000, ELM, "t1"),
        row("2026-02-17", 6_000, ELM, "t6"),
        row("2026-02-18", 14_000, ELM, "t4"),
        row("2026-02-18", 6_000, ELM, "t3"),
        row("2026-04-30", 6_000, ELM, "t7"),
        row("2026-06-16", 14_000, ELM, "t2"),
    ]
    mails = [
        elm_eob("e0", "2026-02-22", 28_000),
        elm_eob("e1", "2026-02-18", 20_000),
        elm_eob("e2", "2026-02-17", 20_000),
    ]
    home = home_with(tmp_path, rows, mails)
    ok(home, "run", "--today", TODAY)
    assert (28_000, ["t2", "t4"]) in drafted_txns(home)
    assert not any("$280.00" in reason for reason in needs_user(home).values())


def test_fr35_a_rerun_after_a_settled_visit_takes_one_way_of_a_competing_visit_adds_nothing(tmp_path: Path) -> None:
    rows = [
        row("2026-03-01", 4_000, f"SQ *{ELM}", "a1"),
        row("2026-03-10", 6_100, ELM, "a2"),
        row("2026-02-26", 25_000, ELM, "b"),
        row("2026-02-19", 6_100, ELM, "c"),
        row("2026-03-20", 3_500, ELM, "e"),
    ]
    mails = [
        elm_eob("eA", "2026-03-01", 10_100),
        elm_eob("eB", "2026-02-25", 31_100),
        elm_eob("eC", "2026-02-27", 28_500),
    ]
    home = home_with(tmp_path, rows, mails)
    ok(home, "run", "--today", TODAY)
    assert drafted_txns(home) == [(10_100, ["a1", "a2"])]
    before = len(ledger(home))
    ok(home, "run", "--today", TODAY)
    assert len(ledger(home)) == before


def test_fr35_a_rerun_after_a_split_takes_the_document_a_lone_charge_was_compared_to_adds_nothing(
    tmp_path: Path,
) -> None:
    rows = [
        row("2026-04-01", 10_000, ELM, "t6"),
        row("2026-04-01", 6_000, f"SQ *{ELM}", "t1"),
        row("2026-06-07", 5_650, ELM, "t2"),
    ]
    home = home_with(tmp_path, rows, [elm_eob("e0", "2026-04-01", 11_650)])
    ok(home, "run", "--today", TODAY)
    assert drafted_txns(home) == [(11_650, ["t1", "t2"])]
    before = len(ledger(home))
    ok(home, "run", "--today", TODAY)
    assert len(ledger(home)) == before


def test_fr35_a_dateless_total_receipt_before_the_balance_leaves_no_charge_of_the_visit_as_amount_differs(
    tmp_path: Path,
) -> None:
    home = home_with(tmp_path, [COPAY], [ELM_EOB, dateless_receipt("r1", "2026-10-02", "180.00")])
    ok(home, "run", "--today", "2026-10-02")
    (home / "charges" / "card.csv").write_text(HEADER + COPAY + BALANCE, encoding="utf-8")
    ok(home, "run", "--today", TODAY)
    assert sum(amount for amount, _ in fsa_drafts(home)) == 18_000
    assert needs_user(home) == {}


def test_fr35_a_dated_total_receipt_before_the_balance_and_the_eob_leaves_no_charge_of_the_visit_as_amount_differs(
    tmp_path: Path,
) -> None:
    dated = {**dateless_receipt("r1", "2026-10-02", "180.00")}
    dated["body"] = (
        "Provider: Elm Street Primary Care\nDate of service: 2026-09-08\nDate paid: 2026-10-02\nAmount paid: $180.00\n"
    )
    home = home_with(tmp_path, [COPAY], [dated])
    ok(home, "run", "--today", "2026-10-02")
    (home / "charges" / "card.csv").write_text(HEADER + COPAY + BALANCE, encoding="utf-8")
    write_messages(home, [ELM_EOB])
    ok(home, "run", "--today", TODAY)
    assert sum(amount for amount, _ in fsa_drafts(home)) == 18_000
    assert needs_user(home) == {}


def test_fr35_a_later_visit_documented_only_by_a_dateless_receipt_is_claimed_after_an_earlier_visit_of_that_amount(
    tmp_path: Path,
) -> None:
    first = [row("2026-06-01", 4_000, f"SQ *{ELM}", "a1"), row("2026-06-25", 14_000, ELM, "a2")]
    home = home_with(tmp_path, first, [elm_eob("eA", "2026-06-01", 18_000)])
    ok(home, "run", "--today", "2026-07-01")
    later = [row("2026-07-15", 6_000, f"SQ *{ELM}", "b1"), row("2026-08-10", 12_000, ELM, "b2")]
    (home / "charges" / "card.csv").write_text(HEADER + "".join(first + later), encoding="utf-8")
    write_messages(home, [dateless_receipt("rB", "2026-08-10", "180.00")])
    ok(home, "run", "--today", "2026-08-15")
    assert drafted_txns(home) == [(18_000, ["a1", "a2"]), (18_000, ["b1", "b2"])]
    assert needs_user(home) == {}


def test_fr35_the_same_two_visits_in_one_run_and_across_runs_are_claimed_the_same_way(tmp_path: Path) -> None:
    first = [row("2026-06-01", 4_000, f"SQ *{ELM}", "a1"), row("2026-06-25", 14_000, ELM, "a2")]
    later = [row("2026-07-15", 6_000, f"SQ *{ELM}", "b1"), row("2026-08-10", 12_000, ELM, "b2")]
    mails = [elm_eob("eA", "2026-06-01", 18_000), dateless_receipt("rB", "2026-08-10", "180.00")]
    once = home_with(tmp_path, first + later, mails, name="once")
    ok(once, "run", "--today", "2026-08-15")
    twice = home_with(tmp_path, first, mails[:1], name="twice")
    ok(twice, "run", "--today", "2026-07-01")
    (twice / "charges" / "card.csv").write_text(HEADER + "".join(first + later), encoding="utf-8")
    write_messages(twice, mails[1:])
    ok(twice, "run", "--today", "2026-08-15")
    assert drafted_txns(twice) == drafted_txns(once)


def test_fr35_twelve_visits_paying_a_fixed_copay_and_a_fixed_fee_are_twelve_claims_within_ten_seconds(
    tmp_path: Path,
) -> None:
    rows, mails = copay_and_fee_series(12, 20)
    home = home_with(tmp_path, rows, mails)
    took = timed_run(home, "2027-02-15")
    assert len(fsa_drafts(home)) == 12
    no_charge_twice(home)
    assert took < 10, f"run took {took:.1f}s"


def test_fr35_twenty_visits_paying_a_fixed_copay_and_a_fixed_fee_are_twenty_claims(tmp_path: Path) -> None:
    rows, mails = copay_and_fee_series(20, 12)
    home = home_with(tmp_path, rows, mails)
    ok(home, "run", "--today", "2027-02-15")
    ids = by_txn(home)
    assert fsa_drafts(home) == sorted(
        (16_500 + 37 * v, sorted([ids[f"c{v}"], ids[f"f{v}"], ids[f"b{v}"]])) for v in range(20)
    )


def test_fr35_sixty_one_visits_six_days_apart_with_one_copay_amount_say_why_within_ten_seconds(tmp_path: Path) -> None:
    rows, mails = fixed_copay_series(61, 6)
    home = home_with(tmp_path, rows, mails)
    took = timed_run(home, "2027-02-15")
    assert pending(home) == []
    assert len(needs_user(home)) == 122
    assert all("more than one way" in reason for reason in needs_user(home).values())
    assert took < 10, f"run took {took:.1f}s"


def test_fr35_forty_five_fixed_copay_visits_with_one_extra_copay_draft_the_forced_visits_within_ten_seconds(
    tmp_path: Path,
) -> None:
    rows, mails = fixed_copay_series(45, 8, extra_after=20)
    home = home_with(tmp_path, rows, mails)
    took = timed_run(home, "2027-02-15")
    ids = by_txn(home)
    assert fsa_drafts(home) == sorted((14_000 + 37 * v, sorted([ids[f"c{v}"], ids[f"b{v}"]])) for v in range(22, 45))
    assert took < 10, f"run took {took:.1f}s"


def test_fr35_a_second_copy_of_a_dateless_total_receipt_after_the_split_claim_adds_nothing(tmp_path: Path) -> None:
    home = home_with(tmp_path, [COPAY, BALANCE], [dateless_receipt("r1", "2026-10-02", "180.00")])
    ok(home, "run", "--today", "2026-10-05")
    before = len(ledger(home))
    copy = {**dateless_receipt("r2", "2026-10-02", "180.00"), "date": "2026-10-19"}
    write_messages(home, [copy])
    ok(home, "run", "--today", TODAY)
    assert len(ledger(home)) == before
    assert sorted(amount for amount, _ in drafted_txns(home)) == [18_000]


def test_fr35_a_dateless_total_receipt_and_its_eob_are_one_claim_whatever_the_payment_day(tmp_path: Path) -> None:
    rows = [row("2026-03-07", 15_300, ELM, "t1"), row("2026-05-17", 21_400, f"SQ *{ELM}", "t2")]
    mails = [elm_eob("e1", "2026-03-07", 36_700), dateless_receipt("r1", "2026-05-17", "367.00")]
    home = home_with(tmp_path, rows, mails)
    ok(home, "run", "--today", TODAY)
    assert drafted_txns(home) == [(36_700, ["t1", "t2"])]
    assert needs_user(home) == {}


def test_fr35_a_later_visit_with_a_dated_receipt_of_the_same_amount_is_its_own_claim(tmp_path: Path) -> None:
    first = [row("2026-06-01", 4_000, f"SQ *{ELM}", "a1"), row("2026-06-25", 14_000, ELM, "a2")]
    home = home_with(tmp_path, first, [elm_eob("eA", "2026-06-01", 18_000)])
    ok(home, "run", "--today", "2026-07-01")
    later = [row("2026-07-15", 6_000, f"SQ *{ELM}", "b1"), row("2026-08-10", 12_000, ELM, "b2")]
    (home / "charges" / "card.csv").write_text(HEADER + "".join(first + later), encoding="utf-8")
    dated = {**dateless_receipt("rB", "2026-08-10", "180.00")}
    dated["body"] = (
        "Provider: Elm Street Primary Care\nDate of service: 2026-07-15\nDate paid: 2026-08-10\nAmount paid: $180.00\n"
    )
    write_messages(home, [dated])
    ok(home, "run", "--today", "2026-08-15")
    assert drafted_txns(home) == [(18_000, ["a1", "a2"]), (18_000, ["b1", "b2"])]


def test_fr35_sixty_ten_dollar_charges_and_a_forty_dollar_eob_draft_nothing_and_say_why_within_ten_seconds(
    tmp_path: Path,
) -> None:
    rows = [row(date(2026, 9, 8) + timedelta(days=day), 1_000, "ELM ST PRIMARY", f"t{day}") for day in range(60)]
    home = home_with(tmp_path, rows, [elm_eob("e1", "2026-09-08", 4_000)])
    took = timed_run(home, "2027-02-15")
    assert pending(home) == []
    assert any("more than one way" in reason for reason in needs_user(home).values())
    assert took < 10, f"run took {took:.1f}s"


def test_fr35_twice_weekly_visits_for_half_a_year_never_claim_a_charge_twice_within_ten_seconds(tmp_path: Path) -> None:
    rows: list[str] = []
    mails: list[dict[str, str]] = []
    for week in range(26):
        for offset in (0, 3):
            visit = 2 * week + offset // 3
            service = date(2026, 1, 5) + timedelta(days=7 * week + offset)
            rows.append(row(service, 3_000, "SQ *ELM ST PRIMARY", f"c{visit}"))
            rows.append(row(service + timedelta(days=30), 1_500, "ELM ST PRIMARY", f"b{visit}"))
            mails.append(elm_eob(f"e{visit}", service, 4_500))
    home = home_with(tmp_path, rows, mails)
    took = timed_run(home, "2027-02-15")
    no_charge_twice(home)
    assert all(amount == 4_500 for amount, _ in fsa_drafts(home))
    assert took < 10, f"run took {took:.1f}s"


def test_fr35_twenty_five_copay_and_fee_visits_five_days_apart_never_claim_a_charge_twice_within_ten_seconds(
    tmp_path: Path,
) -> None:
    rows, mails = copay_and_fee_series(25, 5)
    home = home_with(tmp_path, rows, mails)
    took = timed_run(home, "2027-02-15")
    no_charge_twice(home)
    assert took < 10, f"run took {took:.1f}s"


DENTAL = "BRIGHT SMILE DENT"


def dental_eob(message_id: str, service: str, responsibility: str) -> dict[str, str]:
    return {
        "id": message_id,
        "date": "2026-09-25",
        "from": "eob@plan.example.com",
        "subject": "Your Explanation of Benefits",
        "body": f"Explanation of Benefits\nProvider: Bright Smile Dental\nDate of service: {service}\n"
        f"Patient responsibility: ${responsibility}\n",
    }


def competing_dental_visits() -> tuple[list[str], list[dict[str, str]]]:
    rows = [
        row("2026-08-01", 3_000, DENTAL, "a1"),
        row("2026-08-02", 4_000, DENTAL, "a2"),
        row("2026-08-20", 6_000, DENTAL, "a3"),
        row("2026-09-02", 7_000, DENTAL, "a4"),
        row("2026-09-10", 5_000, DENTAL, "a5"),
    ]
    return rows, [dental_eob("d1", "2026-08-01", "100.00"), dental_eob("d2", "2026-08-05", "120.00")]


def dental_drafts(home: Path) -> list[tuple[int, list[str]]]:
    txn = {charge: name for name, charge in by_txn(home).items()}
    return sorted(
        (int(d["amount_cents"]), sorted(txn[c] for c in d["charge_ids"]))
        for d in pending(home)
        if d["claim_kind"] == "fsa" and d["provider"] == "Bright Smile Dental"
    )


def test_fr35_a_visit_at_another_provider_is_settled_whatever_a_tangled_series_costs(tmp_path: Path) -> None:
    dental_rows, dental_mails = competing_dental_visits()
    alone = home_with(tmp_path, dental_rows, dental_mails, name="alone")
    ok(alone, "run", "--today", "2027-02-15")
    assert dental_drafts(alone) == [(10_000, ["a2", "a3"]), (12_000, ["a4", "a5"])]
    elm_rows, elm_mails = copay_and_fee_series(32, 7)
    both = home_with(tmp_path, elm_rows + dental_rows, elm_mails + dental_mails, name="both")
    ok(both, "run", "--today", "2027-02-15")
    assert dental_drafts(both) == dental_drafts(alone)


def test_fr35_a_year_of_weekday_copays_below_their_eobs_ends_within_ten_seconds(tmp_path: Path) -> None:
    rows: list[str] = []
    mails: list[dict[str, str]] = []
    day = date(2026, 1, 5)
    visit = 0
    while day < date(2026, 12, 1):
        if day.weekday() < 5:
            rows.append(row(day, 2_000, "ELM ST PRIMARY", f"c{visit}"))
            mails.append(elm_eob(f"e{visit}", day, 3_500 + visit % 50))
            visit += 1
        day += timedelta(days=1)
    home = home_with(tmp_path, rows, mails)
    took = timed_run(home, "2027-02-15")
    assert pending(home) == []
    assert len(needs_user(home)) == visit
    assert took < 10, f"run took {took:.1f}s"


def visit_with_receipt_and_two_stray_charges() -> tuple[list[str], list[dict[str, str]]]:
    rows = [
        row("2026-09-08", 4_000, ELM, "a"),
        row("2026-10-02", 14_000, ELM, "b"),
        row("2026-09-25", 6_000, ELM, "c"),
        row("2026-09-27", 12_000, ELM, "d"),
    ]
    mails = [elm_eob("e1", "2026-09-08", 18_000), dateless_receipt("r1", "2026-10-02", "180.00")]
    return rows, mails


def test_fr35_an_eob_and_its_dateless_total_receipt_never_back_two_claims_for_one_visit(tmp_path: Path) -> None:
    rows, mails = visit_with_receipt_and_two_stray_charges()
    home = home_with(tmp_path, rows, mails)
    ok(home, "run", "--today", TODAY)
    assert drafted_txns(home) == []
    reasons = reasons_by_txn(home)
    assert sorted(reasons) == ["a", "b", "c", "d"]
    assert all("more than one way" in reason for reason in reasons.values())


def test_fr35_an_eob_claimed_in_an_earlier_run_keeps_its_dateless_receipt_from_a_second_claim(tmp_path: Path) -> None:
    rows, mails = visit_with_receipt_and_two_stray_charges()
    home = home_with(tmp_path, rows[:2], mails)
    ok(home, "run", "--today", TODAY)
    (home / "charges" / "card.csv").write_text(HEADER + "".join(rows), encoding="utf-8")
    ok(home, "run", "--today", TODAY)
    assert drafted_txns(home) == [(18_000, ["a", "b"])]


def test_fr35_a_hundred_charges_that_add_up_to_many_eobs_end_within_ten_seconds(tmp_path: Path) -> None:
    rows = [
        row(date(2026, 10, 1) + timedelta(days=i % 7), 20_000 + (i * 2_654_435_761) % 4_000, ELM, f"f{i}")
        for i in range(100)
    ]
    mails = [
        elm_eob(f"e{i}", date(2026, 7, 1) + timedelta(days=i % 95), 88_000 + (i * 40_503 + 977) % 4_000)
        for i in range(160)
    ]
    home = home_with(tmp_path, rows, mails)
    took = timed_run(home)
    assert drafted_txns(home) == []
    assert len(needs_user(home)) == 100
    assert took < 10, f"run took {took:.1f}s"
