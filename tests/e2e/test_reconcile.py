import json
from collections import Counter
from datetime import date, timedelta
from pathlib import Path
from typing import cast

from tests.support.medhome import TODAY, build_home, last_json, ledger, ok, write_messages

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

[[provider]]
name = "Elm Street Primary Care"
category = "medical"
aliases = ["ELM ST PRIMARY"]

[[provider]]
name = "Dr Smith DDS"
category = "dental"
aliases = []
"""

ALIAS_PAIRS = [
    ("SQ *DR SMITH DDS", "Dr Smith DDS"),
    ("SQ *ELM ST PRIMARY", "Elm Street Primary Care"),
    ("TST* ELM ST PRIMARY", "Elm Street Primary Care"),
    ("DR SMITH DDS", "Dr. Smith, DDS"),
]
OFFSETS = [-3, -2, 0, 1, 3]
PAID = date(2026, 9, 15)
HEADER = "date,amount,merchant,card_last4,txn_id\n"


def home_with(tmp_path: Path, card_rows: list[str], receipts: list[dict[str, str]]) -> Path:
    home = tmp_path / "home"
    (home / "charges").mkdir(parents=True)
    (home / "mail").mkdir()
    (home / "profile.toml").write_text(PROFILE, encoding="utf-8")
    (home / "charges" / "card.csv").write_text(HEADER + "".join(card_rows), encoding="utf-8")
    write_messages(home, receipts)
    return home


def receipt(message_id: str, day: date, provider: str, amount_cents: int) -> dict[str, str]:
    return {
        "id": message_id,
        "date": day.isoformat(),
        "from": "receipts@pay.example.com",
        "subject": f"Your receipt from {provider}",
        "body": f"Provider: {provider}\nAmount paid: ${amount_cents / 100:.2f}\n",
    }


def candidates_by_amount(home: Path) -> Counter[int]:
    return Counter(int(str(row["amount_cents"])) for row in ledger(home) if row["event"] == "candidate")


def payments(pairs: list[tuple[str, str]], offsets: list[int]) -> list[tuple[str, str, int, int]]:
    cases: list[tuple[str, str, int, int]] = []
    for pair_index, (card_merchant, receipt_merchant) in enumerate(pairs):
        for offset_index, offset in enumerate(offsets):
            amount = 10_000 + pair_index * 1_000 + offset_index * 7
            cases.append((card_merchant, receipt_merchant, offset, amount))
    return cases


def test_fr23_a_card_row_and_an_email_receipt_for_one_payment_become_one_charge(tmp_path: Path) -> None:
    cases = payments(ALIAS_PAIRS, OFFSETS)
    rows = [f"{PAID},{amount / 100:.2f},{card},1111,t{i}\n" for i, (card, _, _, amount) in enumerate(cases)]
    mails = [
        receipt(f"r{i}", PAID + timedelta(days=offset), merchant, amount)
        for i, (_, merchant, offset, amount) in enumerate(cases)
    ]
    home = home_with(tmp_path, rows, mails)
    ok(home, "run", "--today", TODAY)
    counts = candidates_by_amount(home)
    assert {amount: counts[amount] for _, _, _, amount in cases} == {amount: 1 for _, _, _, amount in cases}


def test_fr23_an_email_receipt_alone_is_a_charge(tmp_path: Path) -> None:
    amounts = [12_345, 23_456]
    mails = [receipt(f"r{i}", PAID, "Dr Smith DDS", amount) for i, amount in enumerate(amounts)]
    home = home_with(tmp_path, [], mails)
    ok(home, "run", "--today", TODAY)
    assert candidates_by_amount(home) == Counter(amounts)


def test_fr23_overlapping_or_renamed_exports_yield_each_charge_once(tmp_path: Path) -> None:
    home = build_home(tmp_path / "home")
    original = (home / "charges" / "card.csv").read_text(encoding="utf-8")
    ok(home, "run", "--today", TODAY)
    (home / "charges" / "card.csv").rename(home / "charges" / "export-2026-12.csv")
    overlap = original.splitlines()[0] + "\n" + "\n".join(original.splitlines()[3:]) + "\n"
    overlap += "2026-11-25,41.00,ELM ST PRIMARY,1111,t7\n"
    (home / "charges" / "statement-nov.csv").write_text(overlap, encoding="utf-8")
    ok(home, "run", "--today", TODAY)
    counts = Counter(str(row["source_txn_id"]) for row in ledger(home) if row["event"] == "candidate")
    assert counts == Counter({"t1": 1, "t3": 1, "t4": 1, "t6": 1, "t7": 1})


def test_fr23_overlapping_exports_without_transaction_ids_yield_each_charge_once(tmp_path: Path) -> None:
    rows = [f"2026-09-{day:02d},{amount / 100:.2f},ELM ST PRIMARY,1111,\n" for day, amount in ((3, 4_000), (20, 5_500))]
    home = home_with(tmp_path, rows, [])
    (home / "charges" / "copy-of-card.csv").write_text(HEADER + "".join(rows), encoding="utf-8")
    ok(home, "run", "--today", TODAY)
    assert candidates_by_amount(home) == Counter({4_000: 1, 5_500: 1})


def test_fr23_a_rerun_over_reconciled_charges_adds_nothing_to_the_ledger(tmp_path: Path) -> None:
    cases = payments(ALIAS_PAIRS[:2], [-3, 0, 3])
    rows = [f"{PAID},{amount / 100:.2f},{card},1111,t{i}\n" for i, (card, _, _, amount) in enumerate(cases)]
    mails = [
        receipt(f"r{i}", PAID + timedelta(days=offset), merchant, amount)
        for i, (_, merchant, offset, amount) in enumerate(cases)
    ]
    home = home_with(tmp_path, rows[:3], mails)
    ok(home, "run", "--today", TODAY)
    (home / "charges" / "later.csv").write_text(HEADER + "".join(rows), encoding="utf-8")
    ok(home, "run", "--today", TODAY)
    settled = (home / "ledger.jsonl").read_text(encoding="utf-8")
    ok(home, "run", "--today", TODAY)
    assert (home / "ledger.jsonl").read_text(encoding="utf-8") == settled
    assert set(candidates_by_amount(home).values()) == {1}


def test_fr23_the_same_amount_and_merchant_more_than_three_days_apart_stay_two_charges(tmp_path: Path) -> None:
    gaps = [4, 10, 30]
    amounts = [7_000 + gap for gap in gaps]
    rows = [f"{PAID},{amount / 100:.2f},SQ *DR SMITH DDS,1111,t{i}\n" for i, amount in enumerate(amounts)]
    mails = [
        receipt(f"r{i}", PAID + timedelta(days=gap), "Dr Smith DDS", amount)
        for i, (gap, amount) in enumerate(zip(gaps, amounts, strict=True))
    ]
    home = home_with(tmp_path, rows, mails)
    ok(home, "run", "--today", TODAY)
    assert candidates_by_amount(home) == Counter({amount: 2 for amount in amounts})


def test_fr23_two_card_rows_for_the_same_amount_and_merchant_ten_days_apart_stay_two_charges(tmp_path: Path) -> None:
    rows = [f"{PAID + timedelta(days=days)},85.00,SQ *DR SMITH DDS,1111,t{days}\n" for days in (0, 10)]
    home = home_with(tmp_path, rows, [])
    ok(home, "run", "--today", TODAY)
    assert candidates_by_amount(home) == Counter({8_500: 2})


def test_fr23_the_same_row_with_and_without_a_transaction_id_is_one_charge(tmp_path: Path) -> None:
    rows = [
        f"2026-09-0{day},{amount / 100:.2f},SQ *DR SMITH DDS,1111,TX-{day}\n"
        for day, amount in ((3, 7_510), (5, 6_020))
    ]
    home = home_with(tmp_path, rows, [])
    bare = [row.rsplit(",", 1)[0] + ",\n" for row in rows]
    (home / "charges" / "reexport.csv").write_text(HEADER + "".join(bare), encoding="utf-8")
    ok(home, "run", "--today", TODAY)
    assert candidates_by_amount(home) == Counter({7_510: 1, 6_020: 1})


def test_fr23_a_dentist_or_doctor_not_in_the_profile_is_still_a_candidate(tmp_path: Path) -> None:
    merchants = ["SQ *JONES DDS", "TST* LEE DMD", "SQ *DR PATEL", "KIM MD PC", "PARK OD OPTICAL"]
    rows = [f"{PAID},{(9_000 + i) / 100:.2f},{merchant},1111,u{i}\n" for i, merchant in enumerate(merchants)]
    home = home_with(tmp_path, rows, [])
    ok(home, "run", "--today", TODAY)
    assert candidates_by_amount(home) == Counter({9_000 + i: 1 for i in range(len(merchants))})


def test_fr23_each_receipt_documents_at_most_one_charge(tmp_path: Path) -> None:
    rows = [f"2026-10-{day:02d},60.00,SQ *DR SMITH DDS,1111,B{day}\n" for day in (1, 11)]
    mails = [
        {
            **receipt("r1", date(2026, 10, 2), "Dr Smith DDS", 6_000),
            "body": "Provider: Dr Smith DDS\nAmount paid: $60.00\nDate of service: 2026-10-01\n",
        },
    ]
    home = home_with(tmp_path, rows, mails)
    ok(home, "run", "--today", TODAY)
    drafted = [row for row in ledger(home) if row["event"] == "drafted"]
    assert len(drafted) == 1


def test_fr23_a_street_named_dr_is_not_a_doctor(tmp_path: Path) -> None:
    merchants = ["MAPLE DR CAR WASH", "OAK DR LIQUORS", "SUNSET DR GAS"]
    rows = [f"{PAID},{(8_000 + i) / 100:.2f},{merchant},1111,s{i}\n" for i, merchant in enumerate(merchants)]
    home = home_with(tmp_path, rows, [])
    ok(home, "run", "--today", TODAY)
    assert candidates_by_amount(home) == Counter()


def test_fr2_a_receipt_with_no_date_of_service_documents_the_card_charge_it_merges_into(tmp_path: Path) -> None:
    paid = [
        ("SQ *DR SMITH DDS", "Dr Smith DDS", 6_010, date(2026, 10, 1), date(2026, 10, 2), True),
        ("SQ *ELM ST PRIMARY", "Elm Street Primary Care", 4_520, date(2026, 10, 9), date(2026, 10, 11), False),
    ]
    rows = [f"{day},{amount / 100:.2f},{card},1111,k{i}\n" for i, (card, _, amount, day, _, _) in enumerate(paid)]
    mails: list[dict[str, str]] = []
    for i, (_, provider, amount, day, sent, labeled) in enumerate(paid):
        mail = receipt(f"r{i}", sent, provider, amount)
        if labeled:
            mail["body"] += f"Date paid: {day}\n"
        mails.append(mail)
    home = home_with(tmp_path, rows, mails)
    ok(home, "run", "--today", TODAY)
    assert candidates_by_amount(home) == Counter({amount: 1 for _, _, amount, _, _, _ in paid})
    assert [row for row in ledger(home) if row["event"] == "needs_user"] == []
    drafted = {int(str(row["amount_cents"])): str(row["draft_id"]) for row in ledger(home) if row["event"] == "drafted"}
    assert sorted(drafted) == sorted(amount for _, _, amount, _, _, _ in paid)
    for _, provider, amount, day, sent, labeled in paid:
        draft = json.loads((home / "approvals" / f"{drafted[amount]}.json").read_text(encoding="utf-8"))
        assert draft["provider"] == provider
        assert draft["date_of_service"] == str(day if labeled else sent)
        assert [item["kind"] for item in draft["attachments"]] == ["receipt"]


UNLISTED_PAIRS = [
    ("WALGREENS #4411", "Walgreens"),
    ("QUEST DIAGNOSTICS 7781", "Quest Diagnostics Inc"),
    ("MIRACLE-EAR #2231 SEATTLE WA", "Miracle-Ear"),
    ("CVS/PHARMACY #0912", "CVS Pharmacy"),
    ("LABCORP OF AMERICA", "LabCorp"),
    ("BELTONE HEARING", "Beltone"),
    ("RITE AID PHARMACY 556", "Rite Aid Pharmacy"),
]
DIFFERENT_BUSINESSES = [
    ("WALGREENS #4411", "CVS Pharmacy"),
    ("QUEST DIAGNOSTICS 7781", "LabCorp"),
    ("CEDAR FAM DENTAL", "Cedar Family Medicine Clinic"),
    ("MIRACLE-EAR #2231", "Beltone"),
]


def test_fr23_a_card_row_and_its_receipt_from_a_merchant_not_in_the_profile_become_one_charge(tmp_path: Path) -> None:
    cases = payments(UNLISTED_PAIRS, [-2, 0, 3])
    rows = [f"{PAID},{amount / 100:.2f},{card},1111,w{i}\n" for i, (card, _, _, amount) in enumerate(cases)]
    mails = [
        receipt(f"r{i}", PAID + timedelta(days=offset), merchant, amount)
        for i, (_, merchant, offset, amount) in enumerate(cases)
    ]
    home = home_with(tmp_path, rows, mails)
    ok(home, "run", "--today", TODAY)
    assert candidates_by_amount(home) == Counter({amount: 1 for _, _, _, amount in cases})
    assert [row for row in ledger(home) if row["event"] == "needs_user"] == []
    drafted = Counter(int(str(row["amount_cents"])) for row in ledger(home) if row["event"] == "drafted")
    assert drafted == Counter({amount: 1 for _, _, _, amount in cases})
    metric = last_json(home, "metric", "--today", TODAY)
    assert metric["unclaimed_fsa_usd_gt30d"] == sum(amount for _, _, _, amount in cases) / 100
    assert len(cast(list[str], metric["charges"])) == len(cases)


def test_fr23_two_businesses_not_in_the_profile_with_the_same_amount_stay_two_charges(tmp_path: Path) -> None:
    rows = [f"{PAID},{(6_000 + i) / 100:.2f},{card},1111,d{i}\n" for i, (card, _) in enumerate(DIFFERENT_BUSINESSES)]
    mails = [receipt(f"r{i}", PAID, provider, 6_000 + i) for i, (_, provider) in enumerate(DIFFERENT_BUSINESSES)]
    home = home_with(tmp_path, rows, mails)
    ok(home, "run", "--today", TODAY)
    assert candidates_by_amount(home) == Counter({6_000 + i: 2 for i in range(len(DIFFERENT_BUSINESSES))})
